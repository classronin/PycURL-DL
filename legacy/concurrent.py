# core/concurrent.py - 单文件多连接分段下载（参考 Surge 的并发引擎，不是照抄界面）
#
# 依据（E:/GitHub/我的仓库/Surge，只读）——真实路径是 internal/engine/concurrent/，
# 以前文档里写的 internal/strategy/concurrent/ 和 docs/OPTIMIZATIONS.md 都不存在，已订正：
#   - Large chunks：单文件按连接数切成大段，每连接只下 fileSize/numWorkers 字节。
#   - HealthCheck：先算所有 worker 的平均速度，某 worker 速度 < 0.3 x 均值就重启它；
#     另有绝对停滞检测（无数据达 StallTimeout 就掐）。
#   - StealWork：空闲 worker 偷慢 worker 的剩余工作。
#   internal/engine/concurrent/downloader.go  calculateChunkSize / createTasks
#   internal/engine/concurrent/health.go      checkWorkerHealth（stall + slow 两段式）
#   internal/engine/concurrent/worker.go      StealWork 拆分
#   internal/config/settings.go                 默认值：min_chunk_size=2MiB、
#       slow_worker_threshold=0.3、slow_worker_grace_period=5s、stall_timeout=3s
#
# 依据（E:/source/github.com/curl/curl）：
#   docs/libcurl/opts/CURLOPT_RANGE.md  "X-Y" 是闭区间，bytes=X-Y 含 X、Y 两端
#
# 边界：本模块只做“干净的 206 分段下载”。probe 到 Range 支持且文件够大才走；
# 任何非 206、提前断流、慢速重启超限，一律作废 目标文件 并返回 None，调用方回落到
# 单连接 fetch（复用 core/download.py 的判定/续传/落名，不另起一套规则）。
import os
import time

import pycurl

import config
from result import Result
from transport import curl_session
from transport.probe import total_from_headers as _total_from_headers
from utils.url_utils import to_ascii
from delivery import (finish as _finish, unlink as _unlink,
                      filename_from_disposition as _filename_from_disposition)


class _Seg:
    """一段 [start, end) 字节；offset 是这段已写到的绝对位置"""
    __slots__ = ('start', 'end', 'offset', 'restarts', 'last_offset', 'last_t', 'active_since')

    def __init__(self, start, end):
        self.start = start
        self.end = end
        self.offset = start
        self.restarts = 0
        self.last_offset = start
        self.last_t = 0.0
        self.active_since = 0.0

    @property
    def remaining(self):
        return self.end - self.offset

    @property
    def done(self):
        return self.offset >= self.end


def _align(size, block=4096):
    return (size // block) * block


def _plan(size, conn):
    """Surge calculateChunkSize：chunk = size/conn，clamp 到 min_chunk，4KB 对齐"""
    conn = max(1, int(conn))
    min_chunk = int(getattr(config, 'MIN_CHUNK_SIZE', 2 * 1024 * 1024))
    chunk = size // conn
    if chunk < min_chunk:
        chunk = min_chunk
    chunk = _align(chunk)
    if chunk < 4096:
        chunk = 4096
    segs = []
    s = 0
    while s < size:
        segs.append(_Seg(s, min(s + chunk, size)))
        s += chunk
    return segs


def _probe(url):
    """Range 0-0 探测：(是否支持 Range, 总字节, 跳转后的真实地址)。不支持或失败返回 (False, -1, url)

    带出 EFFECTIVE_URL：hf-mirror 这类镜像会 302 到 CDN，分段各连一次就能省掉每条一次 302。
    签名地址有寿命，所以只在本轮复用。
    """
    curl = curl_session.new_curl()
    headers = {}
    final_url = url

    def on_header(line):
        text = line.decode('iso-8859-1', errors='ignore').strip()
        if text[:5] == 'HTTP/':
            parts = text.split()
            headers.clear()                   # 只看最后一段响应头
            if len(parts) >= 2 and parts[1].isdigit():
                headers[':status'] = parts[1]
        elif ':' in text:
            k, v = text.split(':', 1)
            headers[k.strip().lower()] = v.strip()
        return len(line)

    def on_body(data):
        # 头到手就能判，正文不必收：服务器可以不理会 `Range: 0-0` 回 200 + 整个文件，
        # 慢链路上这一问能拖上百秒。返回的字节数与收到的不符，libcurl 就地掐断
        # （`docs/libcurl/opts/CURLOPT_WRITEFUNCTION.md`）。3xx 那一跳的正文让它读完，
        # 否则 libcurl 还没读到 `Location` 就被中止，探针会永远只看到 302。
        if 300 <= int(headers.get(':status') or 0) < 400:
            return len(data)
        return 0

    try:
        curl.setopt(pycurl.URL, to_ascii(url))
        curl.setopt(pycurl.RANGE, '0-0')
        curl.setopt(pycurl.WRITEFUNCTION, on_body)
        curl.setopt(pycurl.NOPROGRESS, 1)     # 探测不要进度条，configure 里是 0
        curl_session.prepare(curl, url, on_header=on_header)
        try:
            curl.perform()
        except pycurl.error:
            pass                              # 掐断是我们自己干的，头和状态码都已收齐
        final_url = curl.getinfo(pycurl.EFFECTIVE_URL) or url
        if curl.getinfo(pycurl.RESPONSE_CODE) == 206:
            total = _total_from_headers(headers, 206, 0)
            if total > 0:
                return True, total, final_url
        return False, -1, final_url
    except Exception:
        return False, -1, final_url
    finally:
        curl.close()


class _Segmented:
    def __init__(self, url, final, path, size, progress, stop):
        self.url = url
        self.final = final
        self.path = path
        self.size = size
        self.progress = progress
        self.stop = stop
        self.multi = pycurl.CurlMulti()
        self.segments = _plan(size, getattr(config, 'SEGMENT_CONNECTIONS', 8))
        self.handles = {}          # handle -> _Seg
        self.pending = list(self.segments)
        self.disposition = None
        self.ctype = None
        self.max_restarts = max(0, int(config.MAX_RETRIES))
        self.threshold = float(getattr(config, 'SLOW_WORKER_THRESHOLD', 0.3))
        self.grace = float(getattr(config, 'SLOW_WORKER_GRACE', 5))
        self.fd = None
        self.fallback = False
        self._last_health = 0.0
        self._last_draw = 0.0

    def _start(self, seg):
        curl = pycurl.Curl()
        curl_session.configure(curl)
        curl.setopt(pycurl.URL, to_ascii(self.url))
        curl.setopt(pycurl.RANGE, '%d-%d' % (seg.offset, seg.end - 1))
        curl.setopt(pycurl.XFERINFOFUNCTION, curl_session.stall_guard(config.STALL_TIMEOUT))

        fd = self.fd

        def writer(data, seg=seg):
            # Windows 没有 os.pwrite；单线程 multi 里回调顺序执行，lseek+write 之间
            # 不会有其它回调插入，所以这样随机写是安全的。
            # 文件在"第一个字节"那一刻才建：那时响应头已经到手，名字（Content-Disposition
            # 或按 Content-Type 补的后缀）已经能定下来。
            fd = self._ensure_fd()
            if fd is None:
                return -1
            try:
                os.lseek(fd, seg.offset, os.SEEK_SET)
                n = os.write(fd, data)
            except OSError:
                return -1
            if n != len(data):
                return -1
            seg.offset += n
            return n

        def on_header(line):
            text = line.decode('iso-8859-1', errors='ignore').strip()
            if ':' in text:
                k, v = text.split(':', 1)
                k = k.strip().lower()
                if k == 'content-disposition' and self.disposition is None:
                    self.disposition = _filename_from_disposition(v)
                elif k == 'content-type' and self.ctype is None:
                    self.ctype = v.strip().lower()
            return len(line)

        curl_session.prepare(curl, self.url, on_header=on_header)
        curl.setopt(pycurl.WRITEFUNCTION, writer)
        now = time.monotonic()
        seg.active_since = now
        seg.last_t = now
        seg.last_offset = seg.offset
        self.multi.add_handle(curl)
        self.handles[curl] = seg

    def _requeue(self, seg, reason):
        """撤下某段并重排；重启超限则整单作废，回落单连接"""
        for c, s in list(self.handles.items()):
            if s is seg:
                self.multi.remove_handle(c)
                try:
                    c.close()
                except Exception:
                    pass
                del self.handles[c]
                break
        if seg.restarts < self.max_restarts:
            seg.restarts += 1
            self.pending.append(seg)
        else:
            self.fallback = True

    def _reap(self):
        while True:
            queued, ok, bad = self.multi.info_read()
            for c in ok:
                seg = self.handles.pop(c)
                self.multi.remove_handle(c)
                try:
                    status = c.getinfo(pycurl.RESPONSE_CODE)
                except Exception:
                    status = 0
                c.close()
                if status != 206:
                    self.fallback = True       # 服务器突然忽略 Range，回 200 会把全量写进某段
                    continue
                if seg.done:
                    continue
                self._requeue(seg, 'short segment')   # 206 提前断开，从 offset 续
            for c, code, msg in bad:
                seg = self.handles.pop(c)
                self.multi.remove_handle(c)
                c.close()
                self._requeue(seg, 'stalled' if code == 42 else 'curl %s %s' % (code, msg))
            if queued == 0:
                break

    def _health_check(self):
        now = time.monotonic()
        if now - self._last_health < 1.0:
            return
        self._last_health = now

        active = [s for s in self.handles.values() if not s.done]
        if len(active) < 2:
            return                     # 只剩一段时均值=自己，永不触发（Surge 同理）

        speeds = []
        for seg in active:
            dt = now - seg.last_t
            if dt > 0:
                speed = (seg.offset - seg.last_offset) / dt
                if speed > 0:
                    speeds.append((seg, speed))
            seg.last_t = now
            seg.last_offset = seg.offset
        if not speeds:
            return
        mean = sum(s for _, s in speeds) / len(speeds)
        if mean <= 0:
            return
        for seg, speed in speeds:
            if speed < self.threshold * mean and now - seg.active_since > self.grace:
                self._requeue(seg, 'slow segment')

    def _draw(self):
        now = time.monotonic()
        if now - self._last_draw < 0.2:
            return
        self._last_draw = now
        if self.progress is not None:
            done = sum(s.offset - s.start for s in self.segments)
            self.progress.update(done, self.size)

    def _cleanup(self):
        for c in list(self.handles):
            try:
                self.multi.remove_handle(c)
            except Exception:
                pass
            try:
                c.close()
            except Exception:
                pass
        self.handles.clear()
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None

    def _ensure_fd(self):
        """第一个字节到来时才建文件：名字用响应头定（真名优先，没后缀按 Content-Type 补）"""
        if self.fd is None:
            from utils.url_utils import named_path
            from utils.file_handler import FileHandler
            target = named_path(self.final, self.disposition, self.ctype)
            FileHandler.ensure_directory(target)
            if target != self.final:
                self.final = target
                self.path = target
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
            if hasattr(os, 'O_BINARY'):
                flags |= os.O_BINARY
            self.fd = os.open(str(self.path), flags, 0o644)
        return self.fd

    def run(self):
        result = None
        try:
            while True:
                if self.stop is not None and self.stop.is_set():
                    result = Result(False, 'aborted', False)
                    break
                if self.fallback:
                    break
                while self.pending and len(self.handles) < len(self.segments):
                    self._start(self.pending.pop())
                if not self.handles:
                    break
                self.multi.perform()
                self._reap()
                if self.fallback:
                    break
                self._health_check()
                self._draw()
                if self.handles:
                    self.multi.select(1.0)

            if result is None and not self.fallback and all(s.done for s in self.segments):
                try:
                    fsize = os.fstat(self.fd).st_size if self.fd is not None else -1
                except OSError:
                    fsize = -1
                if fsize == self.size:
                    os.close(self.fd)
                    self.fd = None
                    result = _finish(self.path, self.final, self.disposition, self.url)
        finally:
            self._cleanup()
            try:
                self.multi.close()
            except Exception:
                pass
            if result is None or not result.ok:
                _unlink(self.path)     # 未完成/回落：作废稀疏 目标文件，单连接从头再来
        return result


def try_segment(url, final, path, progress=None, stop=None):
    """可分段就分段下载并返回 Result；不可分段返回 None（调用方走单连接 fetch）"""
    try:
        supported, size, dl_url = _probe(url)
    except Exception:
        return None
    if not supported or size < int(getattr(config, 'SEGMENT_MIN_SIZE', 4 * 1024 * 1024)):
        return None
    return _Segmented(dl_url or url, final, path, size, progress, stop).run()
