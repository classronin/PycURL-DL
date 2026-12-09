# core/multi.py - 单线程 CurlMulti 事件驱动批量下载
#
# 依据（不凭记忆）：
#   E:\source\github.com\curl\curl\docs\libcurl\libcurl-multi.md
#     - multi = 同一线程内多个并发传输；select-oriented 写法 = perform + select + info_read
#     - "Enable event-based handling and scaling transfers up to and beyond thousands of
#       parallel connections" —— 这才是批量场景下 libcurl 的特色接口，而不是一线程一 handle。
#     - BLOCKING：没有 c-ares / threaded-resolver 时 DNS 解析会阻塞事件循环。本构建
#       version_info 实测 AsynchDNS=False、ThreadedResolver=False（同步解析器），
#       所以先预解析域名，再用 CURLOPT_RESOLVE 把 IP 填进 DNS 缓存，连接阶段零阻塞。
#   E:\source\github.com\curl\curl\docs\libcurl\opts\CURLOPT_RESOLVE.md
#     - "This option effectively populates the DNS cache"：填入后不再阻塞解析。
#   E:\source\github.com\curl\curl\docs\libcurl\curl_multi_info_read.md
#     - 完成消息用 info_read 循环取；easy handle 仍留在 multi 栈，须 remove 后再复用/关闭。
#
# 一个 URL、一个 easy handle、一个 目标文件；判定与落名复用 core/download.py 的 judge / _finish，
# 批量与单文件共用同一条规则，不另起一套。
import sys
import threading
import time
from collections import deque
from pathlib import Path
from urllib.parse import urlparse

import pycurl

import config
from core import curl_session, cf_clearance
from core.download import (Transfer, judge, resolve_paths, _already_have,
                           _filename_from_disposition, _finish, _unlink, Result)
from utils.file_handler import FileHandler

class _Batch:
    def __init__(self, urls, output_dir, concurrent, stop):
        self.multi = pycurl.CurlMulti()
        self.concurrent = max(1, int(concurrent or config.CONCURRENT))
        self.stop = stop
        self.output_dir = output_dir
        self.max_attempts = max(1, int(config.MAX_RETRIES))
        self.retry_delay = getattr(config, 'RETRY_DELAY', 1)

        self.pending = deque()
        self.handles = {}          # easy handle -> (Transfer, file object)
        self.ok = self.failed = self.skipped = 0
        self.total = len(urls)
        self.start = time.time()
        self._last_draw = 0.0

        # 完成消息用通知回调告知，不再每轮 info_read 轮询。
        # 依据 docs/libcurl/opts/CURLMOPT_NOTIFYFUNCTION.md（Added-in 8.17.0）：
        #   "This can eliminate the need to constantly interrogate the multi handle
        #    to observe such changes"；
        #   CURLMNOTIFY_INFO_READ = 消息栈由空变非空时通知，应用应把消息取空；
        # pycurl 侧：M_NOTIFYFUNCTION 的 Python 回调签名 (notification, easy)，
        # src/multi.c:561-620 multi_notify_callback 用 Py_BuildValue("(IO)") 构造参数。
        # notify_enable 必须在 handle 未运行时调用（multi.c:878 PYCURL_REQUIRE_NOT_RUNNING），
        # 所以放在构造里、add_handle 之前。
        self._msg_ready = False
        self.notify = bool(getattr(config, 'BATCH_NOTIFY', True)) and hasattr(pycurl, 'M_NOTIFY_INFO_READ')
        if self.notify:
            try:
                self.multi.setopt(pycurl.M_NOTIFYFUNCTION, self._on_notify)
                self.multi.notify_enable(pycurl.M_NOTIFY_INFO_READ)
            except pycurl.error:
                self.notify = False

        for url in urls:
            self._enqueue(url)

    def _enqueue(self, url):
        final, path = resolve_paths(url, self.output_dir)
        if getattr(config, 'OVERWRITE', False):
            _unlink(final)
            _unlink(path)
        if _already_have(final, path, url):
            self.skipped += 1
            return
        offset = FileHandler.get_file_size(path) if path.exists() else 0
        t = Transfer(url, final, path, offset, self.max_attempts)
        t.retry_after = 0.0
        self.pending.append(t)

    def _start(self, t):
        curl = pycurl.Curl()
        curl_session.configure(curl)

        curl.setopt(pycurl.URL, t.url)
        curl.setopt(pycurl.RESUME_FROM, t.offset)

        # 停滞心跳：dlnow 停涨超过 STALL_TIMEOUT 秒 → 返回 1 让 libcurl 中止本 handle
        guard = curl_session.stall_guard(config.STALL_TIMEOUT)
        t.guard = guard
        curl.setopt(pycurl.XFERINFOFUNCTION, guard)

        def on_header(line, _t=t):
            text = line.decode('iso-8859-1', errors='ignore').strip()
            if text[:5] == 'HTTP/':
                parts = text.split()
                _t.headers.clear()
                if len(parts) >= 2 and parts[1].isdigit():
                    _t.headers[':status'] = parts[1]
            elif ':' in text:
                key, value = text.split(':', 1)
                key = key.strip().lower()
                _t.headers[key] = value.strip()
                if key == 'content-disposition':
                    _t.disposition = _filename_from_disposition(value)
            return len(line)

        curl_session.prepare(curl, t.url, on_header=on_header)
        fp = open(t.path, 'ab' if t.offset else 'wb', buffering=1024 * 1024)
        curl.setopt(pycurl.WRITEDATA, fp)
        self.multi.add_handle(curl)
        self.handles[curl] = (t, fp)

    def _finalize(self, t, result):
        if result.skipped:
            self.skipped += 1
        elif result.ok:
            self.ok += 1
        else:
            self.failed += 1

    def _requeue(self, t, backoff=True):
        if t.attempts_left > 0:
            if backoff:
                used = self.max_attempts - t.attempts_left
                t.retry_after = time.time() + self.retry_delay * (2 ** (used - 1))
            else:
                t.retry_after = 0.0
            self.pending.append(t)
        else:
            self._finalize(t, Result(False, t.last_reason, False))

    def _on_notify(self, notification, easy):
        # 回调里只置标志：回调在 libcurl 内部触发，别在这里做关文件/校验/哈希。
        self._msg_ready = True

    def _reap(self):
        while True:
            queued, ok, bad = self.multi.info_read()
            for c in ok:
                t, fp = self.handles.pop(c)
                self.multi.remove_handle(c)
                fp.close()
                t.status = c.getinfo(pycurl.RESPONSE_CODE)
                t.ctype = (c.getinfo(pycurl.CONTENT_TYPE) or '').lower()
                t.written = FileHandler.get_file_size(t.path) if t.path.exists() else 0
                self._decide(t)
            for c, code, msg in bad:
                t, fp = self.handles.pop(c)
                self.multi.remove_handle(c)
                fp.close()
                t.last_reason = 'curl %s %s' % (code, msg)
                t.offset = FileHandler.get_file_size(t.path) if t.path.exists() else 0
                if code == 1:
                    self._finalize(t, Result(False, 'aborted', False))
                else:
                    t.attempts_left -= 1
                    self._requeue(t)
            if queued == 0:
                break

    def _decide(self, t):
        action = judge(t)
        if action == 'done':
            self._finalize(t, _finish(t.path, t.final, t.disposition, t.url))
        elif action == 'retry_clearance':
            if cf_clearance.ensure_clearance(t.url, quiet=True):
                _unlink(t.path)
                t.offset = 0
                self._requeue(t, backoff=False)
            else:
                t.last_reason = 'Cloudflare challenge on %s, no clearance in Firefox' % t.host
                self._finalize(t, Result(False, t.last_reason, False))
        elif action == 'retry':
            self._requeue(t)
        else:
            self._finalize(t, Result(False, t.last_reason, False))

    def _draw(self):
        now = time.time()
        if now - self._last_draw < 0.2:
            return
        self._last_draw = now
        done = self.ok + self.failed + self.skipped
        sys.stderr.write('\r%d/%d  OK:%d Fail:%d Skip:%d' %
                         (done, self.total, self.ok, self.failed, self.skipped))
        sys.stderr.flush()

    def run(self):
        # 驱动用 perform()，依据 pycurl/src/multi.c:1111-1135 do_multi_perform：
        # 它就是 curl_multi_perform()，C 侧 PYCURL_BEGIN_ALLOW_THREADS(1120-1122)，
        # 一次调用把整批 handle 推进，不经过 Python 回调。
        #
        # 为什么不用 socket_action：
        #   1. libcurl 的 socket 事件模型要求 multi 的 CURLMOPT_SOCKETFUNCTION 回调
        #      自己重新注册 poll（multi.c:757 只在用户传 C 函数时才 setopt）。
        #   2. pycurl 的 Python 侧没有 C 回调，只能 fdset() 取 fd 再 socket_action(fd, ev)。
        #      两者混用在 libcurl 里是未定义的：实测 fdset 只会反复给出同一个可写 fd，
        #      socket_action 之后 fd 集合不变，连接一直挂到 CONNECTTIMEOUT（curl 28）。
        #   3. pycurl 有 Python 版 socket 回调(M_SOCKETFUNCTION, multi.c:440-480)，
        #      但每个 socket 事件都要过一次 Python/GIL，比 perform() 一次 C 调用更贵。
        # 所以：驱动 = perform()，等 = select(1.0)（内部就是 fdset+select，1445-1472）。
        try:
            while True:
                if self.stop is not None and self.stop.is_set():
                    break

                now = time.time()
                while len(self.handles) < self.concurrent and self.pending:
                    t = self.pending[0]
                    if t.retry_after > now:
                        break
                    self.pending.popleft()
                    self._start(t)

                if not self.handles:
                    if not self.pending:
                        break
                    earliest = min(t.retry_after for t in self.pending)
                    time.sleep(max(0.0, earliest - time.time()))
                    continue

                _res, running = self.multi.perform()
                self._draw()
                # 只在“有通知”或“运行数与本机 handle 数不符”时收尸。
                # 后者是兜底：perform() 返回的 running_handles 是 multi 内真正在跑的数量
                # （curl_multi_perform.md: “number of still running transfers”），
                # 一旦与 self.handles 对不上，说明有完成消息没被我们取走。
                if not self.notify or self._msg_ready or running != len(self.handles):
                    self._msg_ready = False
                    self._reap()
                if self.handles:
                    self.multi.select(1.0)
            self._last_draw = 0.0
            self._draw()          # 收尾强制刷一次，别让最后几个完成数停在旧的一行
        finally:
            for c, (t, fp) in list(self.handles.items()):
                self.multi.remove_handle(c)
                try:
                    fp.close()
                except OSError:
                    pass
                c.close()
            self.multi.close()
            sys.stderr.write('\n')
            sys.stderr.flush()

        return self.ok, self.failed, self.skipped, time.time() - self.start

def download_many(urls, output_dir, concurrent=None, stop=None):
    """批量下载。默认走 3.15t 的每文件一线程；BATCH_ENGINE='multi' 可退回单线程 multi"""
    if not urls:
        return 0, 0, 0, 0.0
    output_dir = str(Path(output_dir).resolve())
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    if str(getattr(config, 'BATCH_ENGINE', 'thread')).lower() == 'multi':
        return _Batch(urls, output_dir, concurrent, stop).run()
    return _ThreadBatch(urls, output_dir, concurrent, stop).run()

