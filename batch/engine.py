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
import os
import sys
import threading
import time
from collections import deque
from pathlib import Path
from urllib.parse import urlparse

import pycurl

import config
from result import Result
from sources import apply as apply_source_rules
from transport import curl_session, cf_clearance
from delivery import (already_have as _already_have,
                      filename_from_disposition as _filename_from_disposition,
                      finish as _finish,
                      resolve_paths, target_for as _target_for, unlink as _unlink)
from batch.blocks import BLOCK, BlockMap, BatchWriter
from fetch.transfer import Transfer, judge
from transport.probe import total_from_headers
from utils.file_handler import FileHandler
from utils.url_utils import to_ascii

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
        self.reserved = set()      # 本批次内存占名（normcase 绝对路径），不落盘、不跨进程
        self.assigned = set()      # 已分配过文件名的 Transfer（重试不再改名）
        self.blocks = {}           # Transfer -> BlockMap（仅内存缺块表，不落盘）
        self.ok = self.failed = self.skipped = 0
        self.total = len(urls)
        self.start = time.time()
        # 整批空闲判据：连续这么多秒"没有任何文件完成"，就收尾（批量=无情：不陪一个出口干等）。
        # 为什么不落在单条连接上：libcurl 只给"已下载字节数"和"时间"两个量，
        # "连接活着但服务端不回"与"连接已死"在 API 层没有区别（docs/libcurl/opts/CURLOPT_LOW_SPEED_*.md）。
        # 但整批只有一个可观测事实：完成数还在不在涨。落在批级，就不会误杀某一条慢连接。
        self.quiet_seconds = float(getattr(config, 'BATCH_QUIET_SECONDS', 0) or 0)
        self._last_progress = time.time()
        # 一条命令跑到底：一整轮走完时，如果这一轮比开始那轮多完成了文件，说明这个出口还在给，
        # 就把这一轮失败的重新排队再来一轮；**一整轮零新增**才收尾。
        # 这样不需要用户手工"再跑一次"，也不是靠猜一个巨大的窗口 —— 判据来自这一批自己的推进量。
        self._parked = []          # 本轮判失败的传输，等下一轮复活
        self._stalled = set()      # 被"无字节判死"掐掉的传输（收尸时据此判可重试）
        self._pass_ok = 0          # 上一轮的完成数基线
        self.passes = 0            # 实际跑了几轮（进日志/交底用）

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
        if _already_have(final, path, url, fast=True):
            self.skipped += 1
            return
        offset = FileHandler.get_file_size(path) if path.exists() else 0
        if offset:
            aligned = (offset // BLOCK) * BLOCK
            if aligned != offset:
                try:
                    os.truncate(path, aligned)
                except OSError:
                    aligned = 0
            offset = aligned
        t = Transfer(url, final, path, offset, self.max_attempts)
        t.retry_after = 0.0
        self.pending.append(t)

    def _start(self, t):
        bm = self.blocks.get(t)
        if bm is None:
            bm = BlockMap(initial_prefix=t.offset)
            self.blocks[t] = bm
        curl = pycurl.Curl()
        curl_session.configure(curl)

        curl.setopt(pycurl.URL, to_ascii(t.url))
        # 用 CURLOPT_RANGE 而不是 CURLOPT_RESUME_FROM：后者在服务器忽略 Range 回 200 时
        # 会报 CURLE_RANGE_ERROR 不收正文；CURLOPT_RANGE 文档明确允许服务器回整份 200，
        # 由 BatchWriter 看到 200 后从 0 覆盖，已收到但不可对齐的残片不写坏文件。
        if t.offset > 0:
            curl.setopt(pycurl.RANGE, '%d-' % t.offset)

        # 停滞心跳：dlnow 停涨超过 STALL_TIMEOUT 秒 → 返回 1 让 libcurl 中止本 handle
        # 批量轴从"发出去那一刻"就开表（from_start=True）：每个文件都小，一个文件只值这几秒。
        # 速率是死的、并且已经超过 STALL_TIMEOUT，就判死让位给下一个，不陪它干等。
        # 单文件轴不走这里（download.py 用的是 from_start=False，握手阶段不算停滞）。
        guard = curl_session.stall_guard(config.STALL_TIMEOUT, from_start=True)

        def _guard(dltotal, dlnow, ultotal, ulnow):
            # 判死是"这一趟没成"，不是"这个文件没救"：标记下来，收尸时按可重试处理。
            # Transfer 有 __slots__，不能挂自定义属性，所以标记放批次自己的集合里。
            if guard(dltotal, dlnow, ultotal, ulnow) == 1:
                self._stalled.add(t)
                return 1
            return 0
        t.guard = _guard
        curl.setopt(pycurl.XFERINFOFUNCTION, _guard)

        fp_box = [None]

        def on_header(line, _t=t):
            text = line.decode('iso-8859-1', errors='ignore').strip()
            if text[:5] == 'HTTP/':
                parts = text.split()
                _t.headers.clear()
                _t.disposition = None
                _t.ctype = ''
                if len(parts) >= 2 and parts[1].isdigit():
                    _t.headers[':status'] = parts[1]
            elif ':' in text:
                key, value = text.split(':', 1)
                key = key.strip().lower()
                _t.headers[key] = value.strip()
                if key == 'content-disposition':
                    _t.disposition = _filename_from_disposition(value)
                elif key == 'content-type':
                    _t.ctype = value.lower()
            elif text == '':
                status = int(_t.headers.get(':status') or 0)
                if 200 <= status < 300:
                    if _t in self.assigned:
                        _t.disposition = None
                    else:
                        desired = _target_for(_t.final, _t.disposition, _t.ctype)
                        target = self._reserve_target(desired, _t.path)
                        self.assigned.add(_t)
                        _t.final = target
                        _t.path = target
                        _t.disposition = None
                    bm = self.blocks.get(_t)
                    total = total_from_headers(_t.headers, status, _t.offset)
                    if bm is not None and total > 0:
                        if bm.set_total(total):
                            _t.offset = 0
                    if fp_box[0] is not None:
                        fp_box[0].base = _t.path
                        fp_box[0].owner = _t
                        fp_box[0].offset = _t.offset
            return len(line)

        curl_session.prepare(curl, t.url, on_header=on_header)
        # 文件延迟到"第一个字节"才建：真名与类型都在响应头里，而响应头早于正文。
        # 每写一段推进内存缺块表：超时被掐掉的已收完整块保留，重排队只补缺块。
        fp = BatchWriter(t.path, t, t.offset, bm)
        fp_box[0] = fp
        curl.setopt(pycurl.WRITEDATA, fp)
        self.multi.add_handle(curl)
        self.handles[curl] = (t, fp)

    def _reserve_target(self, desired, own_path):
        """批内并行同名避让：只在内存 set 里占名，不建 `.claim`、不做磁盘锁。

        批量是单线程 multi 事件循环，所有响应头回调都在主循环里，内存 set 足够原子；
        与单文件轴独立，单文件轴另有 delivery 的进程内内存占名（同样不落盘）。
        """
        desired = Path(desired)
        FileHandler.ensure_directory(desired)
        index = 1
        while True:
            if index == 1:
                candidate = desired
            else:
                suffix = desired.suffix
                stem = desired.stem if suffix else desired.name
                candidate = desired.with_name('%s-%d%s' % (stem, index, suffix))
            key = os.path.normcase(os.path.abspath(str(candidate)))
            if key not in self.reserved and (not candidate.exists() or candidate == own_path):
                self.reserved.add(key)
                return candidate
            index += 1

    def _finalize(self, t, result):
        self._last_progress = time.time()
        if result.skipped:
            self.skipped += 1
        elif result.ok:
            self.ok += 1
        else:
            self.failed += 1
            self._parked.append(t)
        if result.ok or result.skipped:
            self.blocks.pop(t, None)

    def _sync_retry_offset(self, t):
        """重排队前把续传点对齐到第一个缺块，并截掉不完整的尾巴块。"""
        bm = self.blocks.get(t)
        if bm is None or not bm.total:
            t.offset = FileHandler.get_file_size(t.path) if t.path.exists() else 0
            return
        if not t.path.exists():
            bm.restart()
            t.offset = 0
            return
        off = bm.first_missing()
        if off is None:
            off = 0
        try:
            size = t.path.stat().st_size
            if off > size:
                bm.restart()
                off = 0
            if size != off:
                os.truncate(t.path, off)
        except OSError:
            bm.restart()
            off = 0
        t.offset = off

    def _requeue(self, t, backoff=True):
        if t.attempts_left > 0:
            if backoff:
                used = self.max_attempts - t.attempts_left
                t.retry_after = time.time() + self.retry_delay * (2 ** (used - 1))
            else:
                t.retry_after = 0.0
            self._sync_retry_offset(t)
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
                if code == pycurl.E_ABORTED_BY_CALLBACK:
                    # 停滞判死（guard 返回 1）不是终局：这一趟没拿到字节而已，扣一次尝试再排队。
                    # 依据 pycurl/src/multi.c:1407 错误项是 (handle, code, msg)；
                    # 守卫返回 1 时 libcurl 给 CURLE_ABORTED_BY_CALLBACK(42)，不是 1
                    # （1 是 E_UNSUPPORTED_PROTOCOL）。该错误分不清"我们自己的停滞判死"与
                    # "外部停止"，所以要在 guard 里打标记（self._stalled）。
                    if t in self._stalled:
                        self._stalled.discard(t)
                        t.attempts_left -= 1
                        t.last_reason = 'no data in %gs' % config.STALL_TIMEOUT
                        self._requeue(t)
                    else:
                        self._finalize(t, Result(False, 'aborted', False))
                else:
                    self._stalled.discard(t)
                    t.attempts_left -= 1
                    self._requeue(t)
            if queued == 0:
                break

    def _decide(self, t):
        action = judge(t)
        if action == 'done':
            self._finalize(t, _finish(t.path, t.final, t.disposition, t.url, ctype=t.ctype,
                                     record_manifest=False))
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

    def _progress_text(self):
        done = self.ok + self.failed + self.skipped
        return '%d/%d  OK:%d Fail:%d Skip:%d' % (
            done, self.total, self.ok, self.failed, self.skipped)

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
        from utils.console import LineObserver
        observer = LineObserver(lambda final=False: self._progress_text(), interval=0.2).start()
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
                        # 一整轮走完。这一轮要是还在长（ok 比上一轮基线多），就把失败的放回去再来一轮；
                        # 一整轮零新增，说明这个出口这一批已经给完了，收尾。
                        if self._parked and self.ok > self._pass_ok:
                            self._pass_ok = self.ok
                            self.passes += 1
                            for t in self._parked:
                                t.attempts_left = self.max_attempts
                                t.retry_after = 0.0
                                self._sync_retry_offset(t)
                                t.last_reason = ''
                                self.failed -= 1
                                self.pending.append(t)
                            self._parked = []
                            continue
                        break
                    earliest = min(t.retry_after for t in self.pending)
                    time.sleep(max(0.0, earliest - time.time()))
                    continue

                _res, running = self.multi.perform()
                # 整批空闲收尾：完成数已经 quiet_seconds 秒不动了，就不再陪它等。
                # 已经落盘的字节留着，下次同一条命令会把它们 Skip 掉。
                if self.quiet_seconds and time.time() - self._last_progress > self.quiet_seconds:
                    break
                # 只在“有通知”或“运行数与本机 handle 数不符”时收尸。
                # 后者是兜底：perform() 返回的 running_handles 是 multi 内真正在跑的数量
                # （curl_multi_perform.md: “number of still running transfers”），
                # 一旦与 self.handles 对不上，说明有完成消息没被我们取走。
                if not self.notify or self._msg_ready or running != len(self.handles):
                    self._msg_ready = False
                    self._reap()
                if self.handles:
                    self.multi.select(1.0)
        finally:
            observer.stop()
            for c, (t, fp) in list(self.handles.items()):
                self.multi.remove_handle(c)
                try:
                    fp.close()
                except OSError:
                    pass
                c.close()
            self.multi.close()
            self.reserved.clear()
            self.assigned.clear()
            self.blocks.clear()

        return self.ok, self.failed, self.skipped, time.time() - self.start

def download_many(urls, output_dir, concurrent=None, stop=None):
    """批量下载。默认走 3.15t 的每文件一线程；BATCH_ENGINE='multi' 可退回单线程 multi"""
    if not urls:
        return 0, 0, 0, 0.0
    for url in urls:
        apply_source_rules(url)
    output_dir = str(Path(output_dir).resolve())
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    if str(getattr(config, 'BATCH_ENGINE', 'thread')).lower() == 'multi':
        return _Batch(urls, output_dir, concurrent, stop).run()
    return _ThreadBatch(urls, output_dir, concurrent, stop).run()

