# core/single_downloader.py - 单文件模式：高速且持久
# 结构照 Surge internal/engine/concurrent：InitialConnectionCount 起步、
# chunks 按 block 切、StealWork 偷尾部、Health 看 LastActivity；
# 持久化按 aria2 control file 的 bitfield 语义（只存"哪些 16KiB 已落盘"，不存 URL）。
# 判死用 libcurl 自己的 LOW_SPEED_LIMIT/LOW_SPEED_TIME（lib/progress.c:130-169），
# 不再挂 Python watchdog。
# core/control.py - 断点续传的持久状态（aria2 control file 语义）
#
# 依据（E:/source/github.com/aria2/aria2）：
#   doc/manual-src/en/technical-notes.rst "Control File (*.aria2) Format"
#     - 字段顺序：VER(2) EXT(4) INFO HASH LENGTH(4) INFO HASH(n) PIECE LENGTH(4)
#       TOTAL LENGTH(8) UPLOAD LENGTH(8) BITFIELD LENGTH(4) BITFIELD(n)
#       然后是 NUM IN-FLIGHT PIECE(4) + 每片 INDEX/LENGTH/PIECE BITFIELD。
#     - 所以它是**两级**：整文件一级 BITFIELD（按 PIECE LENGTH 分片），
#       另有"正在飞但还没标完成的片"，每片附一条子 bitfield，
#       "The each bit represents 16KiB chunk"（同文件 line 96）。
#     - 全程不存 URL、不存 cookie、不存请求头。
#   本实现的取舍：只保留一级 16KiB bitfield —— 也就是把 aria2 的两级压成
#   最细的那一级。粗粒度 piece 边界不再需要，而"半片"这种状态在 16KiB
#   粒度下不存在；in-flight 也不用落盘，它是调度器的即时状态，不是事实。
#
#   为什么不能存 URL/凭证：B 站签名 URL、SESSDATA、cf_clearance 都有寿命，
#   存下来下次一定失效；而"哪些 16KiB 已经落盘"永远不会失效。
#   为什么不能存"段"：段是调度单位，随时被切、被偷、被合并；
#   把段当持久状态，就会出现"剩余 3KB 的畸形请求"这种由切分副作用产生的洞。
#   bit 是事实，段是意见。
#
# 本文件格式（大端，明确版本头，不与 aria2 二进制兼容，但语义一致）：
#   MAGIC  b"PCDL"    4
#   VER    u32        1
#   TOTAL  u64        文件总长
#   BLOCK  u32        16384
#   BITS   u32        ceil(TOTAL / BLOCK)
#   FIELD  bytes      BITS/8 向上取整
import os
import struct

MAGIC = b'PCDL'
# v2：旧版 mark() 会把"部分写入"的 16KiB block 标成完成（连接在 block 中间断开
# 就会留下永远不补的零字节）。版本号加一，让盘上已有的旧 .pcdl 一律作废重下。
VERSION = 2
BLOCK = 16384            # 16KiB，与 aria2 的 piece bitfield 一致
_HDR = struct.Struct('>4sIQII')
_ALIGN = 4096            # Range 端点对齐，与 Surge types.AlignSize 一致


class Control:
    """一个下载任务的"哪些字节已经落盘"。只记事实，不记策略。"""

    def __init__(self, path, total, block=BLOCK):
        self.path = str(path)
        self.total = int(total)
        self.block = int(block)
        self.bits = (self.total + self.block - 1) // self.block if self.total > 0 else 0
        self.field = bytearray((self.bits + 7) // 8)
        self._dirty = False
        self._dirty_since = 0.0
        self._load()

    # ---------- 生命周期 ----------

    def _load(self):
        try:
            with open(self.path, 'rb') as f:
                raw = f.read()
        except (OSError, FileNotFoundError):
            return
        if len(raw) < _HDR.size:
            return
        magic, ver, total, block, bits = _HDR.unpack_from(raw, 0)
        if magic != MAGIC or ver != VERSION:
            return
        # 总长不一致说明远端换了文件：旧 bitfield 一个字节都不能信。
        if total != self.total or block != self.block or bits != self.bits:
            return
        body = raw[_HDR.size:_HDR.size + len(self.field)]
        if len(body) != len(self.field):
            return
        self.field[:] = body

    def flush(self, force=False):
        import time
        now = time.monotonic()
        if not self._dirty:
            return
        # aria2 --auto-save-interval 默认 60 秒：控制文件不是每次写盘都刷，
        # 刷它本身是一次 fsync 级别的 IO，刷太勤就是在跟下载抢磁盘。
        if not force and now - self._dirty_since < 60.0:
            return
        head = _HDR.pack(MAGIC, VERSION, self.total, self.block, self.bits)
        tmp = self.path + '.tmp'
        try:
            with open(tmp, 'wb') as f:
                f.write(head)
                f.write(bytes(self.field))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            self._dirty = False
        except OSError:
            pass

    def close(self):
        self.flush(force=True)

    def unlink(self):
        try:
            os.unlink(self.path)
        except OSError:
            pass

    # ---------- 事实读写 ----------

    def set_block(self, index):
        """把一个 16KiB block 标为已完整落盘"""
        if index < 0 or index >= self.bits:
            return
        self.field[index >> 3] |= (1 << (index & 7))
        self._dirty = True
        import time
        if not self._dirty_since:
            self._dirty_since = time.monotonic()

    def mark(self, offset, length):
        """把 [offset, offset+length) 内**完整覆盖**的 block 标为已落盘。

        不能把部分写入的 block 标成完成：block 是 bitfield 的最小事实单位，
        标了就被当作"这 16KiB 已经落盘"，下次续传/调度不会再碰它 ——
        中间尚未写入的字节就永远是稀疏文件里的零（zip 里表现为某个文件 CRC 错）。
        """
        if length <= 0 or self.bits == 0:
            return
        begin = max(0, int(offset))
        end = int(offset) + int(length)
        # 第一个起点 >= begin 的 block
        i = (begin + self.block - 1) // self.block
        while i < self.bits:
            b_start = i * self.block
            b_end = min(self.total, b_start + self.block)
            if b_start >= begin and b_end <= end:
                self.set_block(i)
                i += 1
            else:
                break

    def has(self, offset):
        i = int(offset) // self.block
        if i >= self.bits:
            return True
        return bool(self.field[i >> 3] & (1 << (i & 7)))

    @property
    def done(self):
        if self.bits == 0:
            return self.total == 0
        for i in range(self.bits):
            if not (self.field[i >> 3] & (1 << (i & 7))):
                return False
        return True

    def done_bytes(self):
        # 最后一个 block 可能不足 16KiB：按 bit 数乘 block 会多算，必须封顶到 total
        if self.total <= 0:
            return 0
        done_bits = int.from_bytes(self.field, 'big').bit_count()
        return min(self.total, done_bits * self.block)

    @staticmethod
    def _popcount(b):
        return bin(b).count('1')

    # ---------- 洞：唯一的请求来源 ----------

    def holes(self, min_span=0, expand=True):
        """返回 [(start, end), ...]，全部是"尚未落盘"的连续区间。

        min_span > 0 且 expand=True 时，把短于 min_span 的洞向前（向已完成的
        方向）扩展到 min_span。这不是为了"多下"，而是为了不产生畸形请求：
        源站对几 KB 的 Range 几乎不流式下发（实测 gh-proxy 每次只吐约 8KB 就停住，
        95 秒才挪 80KB），而重复写已落盘的字节是同样的内容，覆盖无害。
        """
        if self.bits == 0:
            return []
        out = []
        i = 0
        while i < self.bits:
            if self.field[i >> 3] & (1 << (i & 7)):
                i += 1
                continue
            start_i = i
            while i < self.bits and not (self.field[i >> 3] & (1 << (i & 7))):
                i += 1
            end_i = i
            start = start_i * self.block
            end = min(end_i * self.block, self.total)
            out.append([start, end])

        if min_span > 0 and expand:
            span = min_span
            for h in out:
                if h[1] - h[0] >= span:
                    continue
                pad = span - (h[1] - h[0])
                h[0] = max(0, h[0] - pad)
                if h[1] - h[0] < span:
                    h[1] = min(self.total, h[0] + span)
                # 扩展后的洞必须仍落在 block 边界上：调度器按 block 粒度记账，
                # 非对齐起点会让"这个 block 是否写完整"无法由 bitfield 判断。
                h[0] = (h[0] // self.block) * self.block
                h[1] = min(self.total, ((h[1] + self.block - 1) // self.block) * self.block)
        return [(s, e) for s, e in out if e > s]


def control_path(part_path):
    """控制文件与 目标文件 同目录同名，后缀 .pcdl（aria2 是 .aria2）"""
    return str(part_path) + '.pcdl'


# =========================== 下载器 ===========================

# core/engine.py - 统一下载引擎（项内轴：一个文件怎么被多条连接吃干净）
#
# 两个模式的分工（aria2 doc/manual-src/en/aria2c.rst:60-64 就是把这两个轴分开写的）：
#   - 项内轴（本文件）：一个文件开几条连接、每条吃哪一段      对应 aria2 -s/-k、Surge -c
#   - 项间轴（multi.py）：同时在跑几个文件                    对应 aria2 -j
#   两轴绝不共享一套阈值：单文件是秒级判死，批量是亚秒级判死。
#
# 本文件只用四份源码里已经定义好的机制，不自造判据：
#
# 1) 并发数 —— Surge internal/engine/concurrent/downloader.go:63-106
#    InitialConnectionCount = round(sqrt(sizeMB))，上限由配置卡住。
#    126.71MB → 11 条。硬写 16/24 会让镜像站排队（实测 6~8 条 25 秒拿不到一个字节）。
#
# 2) 判死 —— curl lib/progress.c:130-169 pgrs_speedcheck
#    判据是"连续 low_speed_time 秒平均速率低于 low_speed_limit"，速率一回升
#    立刻把 keeps_speed 清零重计（CURLOPT_LOW_SPEED_LIMIT / _TIME 的官方语义）。
#    它判的是"这次传输还值不值得继续"，超时后给 CURLE_OPERATION_TIMEDOUT(28)，
#    不判"连接死没死"。所以判死代价极低：丢掉这一段，洞还在 bitfield 里，
#    等下一次调度重新认领即可 —— 不需要任何 Python 侧 watchdog。
#    paused 传输 curl 自己豁免（Curl_xfer_recv_is_paused），排队等窗口不会被误杀。
#
# 3) 谁在等、等多久 —— pycurl src/multi.c
#    方法表里没有 curl_multi_poll / curl_multi_wait（multi.c:1548-1570），只有
#    perform + select + timeout。而 do_multi_select 在 max_fd<0 时令 n=0 立刻返回
#    （multi.c:1466-1467），所以"没有 fd 可等"时必须自己让出 CPU，否则就是
#    busy-spin（插桩那次 8 秒 1284 圈就是这么来的）。
#
# 4) 续传凭什么合法 —— CURLOPT_RANGE + RFC 9110 §14.4 Content-Range
#    每条连接都发 Range，响应必须是 206 且 content-range 起点对得上；
#    回 200 说明服务器忽略了 Range，立刻在写正文之前中止，一个字节都不落盘。
#
# 进度只有一条通路：bitfield。没有任何 Python 回调参与进度统计
# （CURLOPT_XFERINFOFUNCTION 的官方说明是"传输期间顺带调用"，它属于传输，
#  不属于渲染；渲染在主循环里按 PROGRESS_INTERVAL 节流，且只读计数器）。
import math
import os
import time

import pycurl

import config
from transport import curl_session
from utils.url_utils import to_ascii

# 进度显示由 utils.console.ProgressObserver 旁路线程读 bitfield 完成，
# 不挂在 _loop / XFERINFO 回调上（见 D62）。


class _Slot:
    """一条常驻连接 + 自己的文件句柄。句柄复用时只换 Range，连接池与 TLS 会话留着"""

    __slots__ = ('index', 'curl', 'fh', 'active', 'start', 'end', 'pos', 'stop_at',
                 'buffer', 'marked', 'url_idx', 'hedged', 'hedge_target', 'task_start',
                 'window_start', 'window_bytes', 'speed', 'last_activity', 'cancelled',
                 'force_fresh')

    def __init__(self, index):
        self.index = index
        self.curl = None
        self.fh = None
        self.active = False
        self.start = 0
        self.end = 0
        self.pos = 0
        self.stop_at = 0
        self.buffer = bytearray()
        self.marked = 0
        self.url_idx = 0
        self.hedged = False
        self.hedge_target = None
        self.task_start = 0.0
        self.window_start = 0.0
        self.window_bytes = 0
        self.speed = 0.0
        self.last_activity = 0.0
        self.cancelled = False
        self.force_fresh = False      # 健康检查/失败后下一次必须换一条新 TCP（不复用被限速的连接）


class _Abort(Exception):
    pass


class Engine:
    def __init__(self, url, final, path, total, workers, progress=None, stop=None,
                 low_speed_limit=None, low_speed_time=None, urls=None):
        self.url = url
        # 故障转移列表（原始地址/镜像的跳转后真实地址，按探测确认的优先级）：
        # Surge downloader.go:482-495 workerMirrors = primary + activeMirrors，
        # 失败/被 HealthCheck 取消的 worker 轮转到下一个（worker.go:117-119, worker.go:55）。
        self.urls = list(dict.fromkeys(u for u in (urls or [url]) if u))
        self.final = final
        self.path = path
        self.total = int(total)
        self.workers = max(1, int(workers))
        self.progress = progress
        self.stop = stop
        # HealthCheck 参数（Surge internal/config/settings.go:218-227 的默认值；
        # config.py 已有同名项 SLOW_WORKER_THRESHOLD=0.3 / SLOW_WORKER_GRACE=5 /
        # SPEED_SMOOTHING=0.3）。
        self.slow_threshold = float(getattr(config, 'SLOW_WORKER_THRESHOLD', 0.3))
        self.slow_grace = float(getattr(config, 'SLOW_WORKER_GRACE', 5))
        self.speed_alpha = float(getattr(config, 'SPEED_SMOOTHING', 0.3))
        self.stall_timeout = float(low_speed_time if low_speed_time is not None
                                   else getattr(config, 'SEGMENT_LOW_SPEED_TIME', 3))
        # 判死对齐 Surge 的 StallTimeout（internal/config/settings.go:226 = 3s）："无数据 3 秒"。
        # curl 侧对应 LOW_SPEED_LIMIT/LOW_SPEED_TIME，语义是"连续 low_speed_time 秒内
        # **平均速率**低于 low_speed_limit 就 abort"（docs/libcurl/opts/CURLOPT_LOW_SPEED_LIMIT.md；
        # 实现 lib/progress.c:130-169 pgrs_speedcheck，速率一回升就清零重计）。
        # 所以 limit 取 1KB/s（≈"这 3 秒几乎没有字节"），time 取 3s（Surge 的 StallTimeout）。
        # 不取 32KB/s/15s：长距离源站单连接常态只有 8~46KB/s，32KB/s 会把"慢但活着"的
        # 连接全部误杀，杀完重连，进度停在原地 —— 那就是"轮流中砍死"的一个来源。
        self.low_speed_limit = int(low_speed_limit if low_speed_limit is not None
                                   else getattr(config, 'SEGMENT_LOW_SPEED_LIMIT', 1024))
        self.low_speed_time = int(low_speed_time if low_speed_time is not None
                                  else getattr(config, 'SEGMENT_LOW_SPEED_TIME', 3))
        self.min_chunk = int(getattr(config, 'MIN_CHUNK_SIZE', 2 * 1024 * 1024))
        self.ctrl = Control(control_path(path), self.total)
        self.slots = []
        self.multi = None
        self.failures = 0
        self.max_failures = max(4, int(getattr(config, 'MAX_RETRIES', 3)) * self.workers * 2)
        self.reason = ''
        self._last_health = 0.0
        self._session_start = time.monotonic()
        self._session_start_done = 0
        self._spin = 0
        self._ignored_range = 0

    # ---------- 对外 ----------

    def run(self):
        if self.total <= 0:
            return None
        self._open_part()
        self.multi = pycurl.CurlMulti()
        # 关掉多路复用：curl 8 的 multi 默认 multiplexing = TRUE（lib/multi.c:266），
        # 于是同一 host 的 11 条 easy 会被塞进同一条 HTTP/2 连接，
        # 整单带宽退化成"一条 TCP"再加队头阻塞 —— 分段下载要的正好是相反的东西：
        # 11 条互相独立的 TCP。docs/libcurl/opts/CURLMOPT_PIPELINING.md 的
        # CURLPIPE_MULTIPLEX 说明："attempts to multiplex multiple requests over a single connection"。
        try:
            self.multi.setopt(pycurl.M_PIPELINING, pycurl.PIPE_NOTHING)
        except (AttributeError, pycurl.error):
            pass
        self._session_start = time.monotonic()
        self._session_start_done = self.ctrl.done_bytes()
        observer = None
        if self.progress is not None:
            from utils.console import ProgressObserver
            tick = lambda: self.progress.update(self.ctrl.done_bytes(), self.total)
            final = None
            if hasattr(self.progress, 'final'):
                final = lambda: self.progress.final(self.ctrl.done_bytes(), self.total)
            observer = ProgressObserver(tick, final=final).start()
        try:
            self._prefetch_tail()
            self._build_slots()
            self._loop()
        finally:
            # 进度观察线程先停：它在主线程之外只读 bitfield，不影响下载热路径
            if observer is not None:
                observer.stop()
            # Ctrl+C 是 KeyboardInterrupt（BaseException，不是 Exception），会从
            # _loop 直接抛上来，跳过 run() 末尾的收尾语句。所以"把 bitfield 落盘"
            # 必须放在 finally：否则 Ctrl+C 时 .pcdl 没写盘，下次重跑当"新下载"
            # 从头再来 —— 这正是"断续没了"的根因。
            # 先保数据、再关连接：teardown 任何一步再抛都不影响已落盘的 bitfield。
            if not self.ctrl.done:
                self.ctrl.close()
            self._teardown()
        if self.ctrl.done:
            self.ctrl.unlink()
            return True
        return False

    def holes(self, min_span=None):
        return self.ctrl.holes(self.min_chunk if min_span is None else min_span)

    # ---------- 准备 ----------

    def _open_part(self):
        # 目标文件 先按总长建好（稀疏）：每条连接都按绝对偏移写，
        # 顺序下载根本不成立，所以"边下边长"的追加模式在这里没有意义。
        if not self.path.exists():
            with open(self.path, 'wb') as f:
                f.truncate(self.total)
        else:
            try:
                if self.path.stat().st_size != self.total:
                    with open(self.path, 'r+b') as f:
                        f.truncate(self.total)
            except OSError:
                pass

    def _prefetch_tail(self):
        """先取文件尾部一块（默认 2MiB），再让分段连接从头部开始。

        非 faststart 的 MP4 把 moov atom 放在文件末尾；分段下载先预分配稀疏文件时，
        如果用户中途 Ctrl+C，头里有 ftyp 但尾部全是零，播放器会直接报
        unrecognized file format。尾部块先落盘并标进 bitfield，中断后文件至少带
        完整 moov 容器，可以作为不完整视频被播放器识别/浏览；这些字节本来也要下，
        不增加总下载量。
        """
        tail = int(getattr(config, 'SEGMENT_TAIL_PREFETCH', 2 * 1024 * 1024))
        if tail <= 0 or self.total <= tail:
            return
        start = max(0, self.total - tail)
        start = (start // BLOCK) * BLOCK
        if start >= self.total:
            return
        # 尾部 block 已全部在 bitfield 里就不用重复请求（续传第二次进来）
        first_block = start // BLOCK
        if all(self.ctrl.has(i * BLOCK) for i in range(first_block, self.ctrl.bits)):
            return
        end = self.total
        state = {'code': 0}
        buf = bytearray()

        def on_header(line):
            text = line.decode('iso-8859-1', errors='ignore').strip()
            if text[:5] == 'HTTP/':
                parts = text.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    state['code'] = int(parts[1])
            elif text == '' and state['code'] == 200:
                return 0        # 服务器忽略 Range，不能把整文件收进来
            return len(line)

        def on_body(data):
            if state['code'] != 206:
                return 0
            if len(buf) + len(data) > end - start:
                return 0
            buf.extend(data)
            return len(data)

        curl = curl_session.new_curl(with_progress=False, compress=False)
        try:
            curl.setopt(pycurl.URL, to_ascii(self.urls[0]))
            curl.setopt(pycurl.RANGE, '%d-%d' % (start, end - 1))
            curl.setopt(pycurl.WRITEFUNCTION, on_body)
            curl_session.prepare(curl, self.urls[0], on_header=on_header)
            curl.perform()
        except pycurl.error:
            return
        finally:
            try:
                curl.close()
            except Exception:
                pass
        if state['code'] != 206 or len(buf) != end - start:
            return
        try:
            with open(self.path, 'r+b') as f:
                f.seek(start)
                f.write(buf)
        except OSError:
            return
        self.ctrl.mark(start, end - start)

    def _build_slots(self):
        for i in range(self.workers):
            slot = _Slot(i)
            # Surge worker.go:26-27：initial mirror assignment round-robin by worker ID
            slot.url_idx = i % len(self.urls)
            slot.curl = self._new_handle(slot)
            self.slots.append(slot)

    def _new_handle(self, slot):
        # compress=False：Range 请求不发 Accept-Encoding，照 Surge 的 DisableCompression: true
        # （internal/engine/concurrent/downloader.go:221）。字节偏移必须按原始字节流算。
        curl = curl_session.new_curl(compress=False)
        curl.setopt(pycurl.NOPROGRESS, 1)        # 进度不走回调，走 bitfield
        # 强制 HTTP/1.1：Surge newConcurrentClient 的 ForceAttemptHTTP2:false +
        # 空 TLSNextProto（downloader.go:222-223，注释 "FORCE HTTP/1.1 for multiple TCP
        # connections"）。每条分段连接一条独立 TCP，不吃 HTTP/2 的流窗口/单连接队头阻塞。
        curl.setopt(pycurl.HTTP_VERSION, pycurl.CURL_HTTP_VERSION_1_1)
        curl.setopt(pycurl.LOW_SPEED_LIMIT, self.low_speed_limit)
        curl.setopt(pycurl.LOW_SPEED_TIME, self.low_speed_time)
        curl.setopt(pycurl.URL, to_ascii(self.urls[slot.url_idx % len(self.urls)]))
        curl.setopt(pycurl.WRITEFUNCTION, lambda data, s=slot: self._on_body(s, data))
        # 响应头必须自己看：Range 请求回了 200 就不能写正文（见 _on_header）
        curl_session.prepare(curl, self.urls[slot.url_idx % len(self.urls)],
                             on_header=lambda line, s=slot: self._on_header(s, line))
        return curl

    def _on_header(self, slot, line):
        text = line.decode('iso-8859-1', errors='ignore').strip()
        if text[:5] == 'HTTP/':
            parts = text.split()
            if len(parts) >= 2 and parts[1].isdigit():
                code = int(parts[1])
                slot.buffer = bytearray(str(code), 'ascii')
                if code == 200 and slot.end > slot.start:
                    # 服务器忽略了 Range：此刻正文一个字节都还没进来，
                    # 返回 0 让 libcurl 就地中止（docs/libcurl/opts/CURLOPT_HEADERFUNCTION.md）。
                    # 不拦的后果是整个文件从 slot.start 开始重写，bitfield 会把
                    # 从没落盘的块标成完成 —— 那才是真损坏。
                    self._ignored_range += 1
                    if self._ignored_range >= 2:
                        self.reason = 'server ignored Range'
                        self.failures = self.max_failures
                    return 0
        return len(line)

    # ---------- 主循环 ----------

    def _loop(self):
        while True:
            if self.stop is not None and self.stop.is_set():
                self.reason = 'aborted'
                return
            if self.ctrl.done:
                return
            self._dispatch()
            busy = any(s.active for s in self.slots)
            if not busy:
                if self.ctrl.done:
                    return
                if self.failures >= self.max_failures:
                    self.reason = 'too many failed ranges'
                    return
                # 没有可派的活也没有在跑的连接：只剩失败预算在等，退避一下再派
                time.sleep(0.2)
                continue

            try:
                self.multi.perform()
            except pycurl.error:
                pass
            self._reap()
            self._health_check()

            if self.ctrl.done:
                return
            if not any(s.active for s in self.slots):
                continue

            wait_ms = self.multi.timeout()
            if wait_ms < 0:
                wait_ms = 1000
            if wait_ms == 0:
                # max_fd<0 → pycurl 的 select 立即返回、不睡（multi.c:1466-1467）。
                # 连续空转就说明此刻谁都不在等 fd，必须自己让出 CPU。
                self._spin += 1
                if self._spin > 8:
                    time.sleep(0.005)
                    self._spin = 0
                self.multi.select(0)
            else:
                self._spin = 0
                # 上限 200ms：只为让 stop 能在 0.2 秒内生效，不是轮询周期
                self.multi.select(min(wait_ms, 200) / 1000.0)

    def _dispatch(self):
        free = [s for s in self.slots if not s.active]
        if not free:
            return
        # 关键：已在飞行的区间必须从候选里扣掉。
        # holes() 只读 bitfield，而"刚派出去、还没写进一个字节"的区间在 bitfield 里
        # 仍然是洞 —— 不扣掉，11 条连接会全部被派到同一段，11 份重复下载同一段数据。
        for slot in free:
            claimed = [(s.start, s.stop_at) for s in self.slots if s.active]
            spans = _subtract(self.holes(), claimed)
            if not spans:
                # 没有自由的洞了：空闲连接去偷一条仍在跑的连接的剩余部分。
                # 依据 Surge internal/engine/concurrent/worker.go StealWork：
                # 否则最后几条大体量区间只有 2~3 条连接在搬，其余 8 条空转。
                # 偷不动（剩余不足 2×min_chunk）就按 Surge worker.go:472-536 HedgeWork：
                # 拷一份剩余区间让空闲连接换一条新 TCP 和原连接赛跑，谁先写完算谁。
                if not self._steal(slot):
                    self._hedge(slot)
                continue
            spans.sort(key=lambda h: h[1] - h[0], reverse=True)
            start, end = spans[0]
            span = end - start
            if span > 2 * self.min_chunk:
                budget = sum(e - s for s, e in spans)
                chunk = max(self.min_chunk, budget // max(1, len(free)))
                cut = start + (chunk // BLOCK) * BLOCK
                cut = max(cut, start + BLOCK)
                end = min(cut, end)
            self._start(slot, start, end)

    def _steal(self, slot):
        victims = [s for s in self.slots
                   if s.active and (s.stop_at - s.pos) > 2 * self.min_chunk]
        if not victims:
            return False
        victim = max(victims, key=lambda s: s.stop_at - s.pos)
        # 半分点必须落在 block 边界上：victim 写到 mid、stealer 从 mid 接，
        # 两边写进同一个未对齐的 16KiB block 时，bitfield 无法判断这个 block
        # 是否完整（block 是落盘事实的最小单位），所以把切点对齐到 BLOCK。
        mid = ((victim.pos + (victim.stop_at - victim.pos) // 2) // BLOCK) * BLOCK
        if mid - victim.pos < self.min_chunk:
            mid += BLOCK        # 向下取整把 victim 的余量吃掉时，进一个 block
        if mid <= victim.pos or mid - victim.pos < self.min_chunk \
                or victim.stop_at - mid < self.min_chunk:
            return False
        tail_end = victim.stop_at
        victim.stop_at = mid          # 它会在 mid 处自行收笔
        self._start(slot, mid, tail_end)
        return True

    def _hedge(self, slot):
        """空闲连接拷一条在跑任务的剩余区间，换新连接赛跑（Surge worker.go:472-536）。

        与 _steal 不同：剩余区间太小、切一半不够 min_chunk 时 _steal 返 False，
        没有这一手，先跑完的连接只能空转，尾巴停在单连接速度（"99.3% 93KB/s"）。
        两边写同一份字节，重复写是无害的（Surge 注释：WriteAt is idempotent），
        落盘事实仍由 bitfield 判。"""
        victims = [s for s in self.slots
                   if s.active and not s.hedged and (s.stop_at - s.pos) > 0]
        if not victims:
            return False
        victim = max(victims, key=lambda s: s.stop_at - s.pos)
        # 起点必须落在 BLOCK 边界：否则这个复制连接按 marked 推进时无法判定
        # 第一个半块是否完整（与 _steal / holes 同一条对齐规则）。
        start = (victim.pos // BLOCK) * BLOCK
        end = victim.stop_at
        if end <= start:
            return False
        victim.hedged = True
        slot.force_fresh = True      # 对冲赛跑必须换新 TCP（Surge: "race on a fresh connection"）
        self._start(slot, start, end)
        if slot.active:
            slot.hedged = True     # 复制出来的任务不再被二次 Hedge（Surge SharedMaxOffset 同理）
            slot.hedge_target = victim.index
            return True
        victim.hedged = False
        return False

    # ---------- 一条连接的生死 ----------

    def _start(self, slot, start, end):
        try:
            if slot.fh is None:
                slot.fh = open(self.path, 'r+b')
        except OSError as exc:
            self.reason = 'open path failed: %s' % exc
            self.failures = self.max_failures
            return
        slot.active = True
        slot.start = start
        slot.end = end
        slot.stop_at = end      # 可以被 StealWork 调小，见 _steal / _on_body
        slot.pos = start
        slot.marked = start // BLOCK   # 所有起点都是 block 对齐的（holes / cut / steal）
        now = time.monotonic()
        slot.task_start = now
        slot.window_start = now
        slot.window_bytes = 0
        slot.speed = 0.0
        slot.last_activity = now
        slot.hedged = False
        slot.cancelled = False
        slot.hedge_target = None
        url = self.urls[slot.url_idx % len(self.urls)]
        curl = slot.curl
        fresh = bool(slot.force_fresh)
        try:
            curl.setopt(pycurl.RANGE, '%d-%d' % (start, end - 1))
            curl.setopt(pycurl.URL, to_ascii(url))
            # docs/libcurl/curl_multi_remove_handle.md：从 multi 移除 easy 时不完整的连接
            # 可能被留在 multi 的连接池里继续复用；被限速的旧连接不换掉，HealthCheck 重试
            # 只会拿回同一条慢连接。CURLOPT_FRESH_CONNECT 强制新连接；FORBID_REUSE 让它
            # 这一轮用完即关，不把坏连接塞回池子。
            if hasattr(pycurl, 'FRESH_CONNECT'):
                curl.setopt(pycurl.FRESH_CONNECT, 1 if fresh else 0)
            if hasattr(pycurl, 'FORBID_REUSE'):
                curl.setopt(pycurl.FORBID_REUSE, 1 if fresh else 0)
            curl_session.prepare(curl, url)
            self.multi.add_handle(curl)
            slot.force_fresh = False
        except pycurl.error as exc:
            slot.active = False
            self.failures += 1
            self.reason = 'add handle failed: %s' % exc

    def _stop_slot(self, slot):
        if slot.curl is not None:
            try:
                self.multi.remove_handle(slot.curl)
            except Exception:
                pass
        slot.active = False

    def _on_body(self, slot, data):
        if not data:
            return 0
        # 被偷走的尾部：只写到 stop_at 为止，然后返回 0 主动中止这次传输。
        # 依据 Surge internal/engine/concurrent/worker.go 的 clampWriteToStopAt：
        # 正在跑的 Range 已经发出去了，收不回来，能改的只有"写到哪里为止"。
        if slot.pos >= slot.stop_at:
            return 0
        room = slot.stop_at - slot.pos
        if len(data) > room:
            data = data[:room]
        slot.fh.seek(slot.pos)
        slot.fh.write(data)
        written = len(data)
        slot.pos += written
        slot.window_bytes += written
        slot.last_activity = time.monotonic()
        # 只把**完整写满**的 block 标为落盘。按本轮已写入的 [start, pos) 推进；
        # 连接中途断掉/被偷时当前未写满的 block 不标，下次调度从该 block 起点重来。
        ctrl = self.ctrl
        end_block = slot.pos // BLOCK
        if slot.pos >= self.total:
            end_block = ctrl.bits
        while slot.marked < end_block:
            ctrl.set_block(slot.marked)
            slot.marked += 1
        return len(data) if slot.pos < slot.stop_at else 0

    def _reap(self):
        while True:
            try:
                _n, ok, bad = self.multi.info_read()
            except pycurl.error:
                return
            for curl in ok:
                for slot in self.slots:
                    if slot.curl is curl and slot.active:
                        self._stop_slot(slot)
                        break
            for item in bad:
                curl, errno = item[0], item[1]
                for slot in self.slots:
                    if slot.curl is curl and slot.active:
                        planned = errno == 23 and slot.pos >= slot.stop_at
                        slot.force_fresh = True
                        self._stop_slot(slot)
                        if planned:
                            break        # 偷走的尾部写满就停，不是失败
                        self._release_hedge(slot)
                        # Surge worker.go:117-119：失败重试时轮转到下一个镜像
                        slot.url_idx = (slot.url_idx + 1) % len(self.urls)
                        self.failures += 1
                        self.reason = _why(errno, item[2] if len(item) > 2 else '')
                        if errno in (33, 34):    # CURLE_RANGE_ERROR / CURLE_HTTP2
                            self.failures = self.max_failures
                        break
            if not ok and not bad:
                return

    def _release_hedge(self, slot):
        """复制连接失败/被取消时，允许空闲连接再次 Hedge 原任务"""
        tgt = slot.hedge_target
        slot.hedge_target = None
        if tgt is not None and 0 <= tgt < len(self.slots):
            self.slots[tgt].hedged = False

    def _cancel_slow(self, slot, why):
        """HealthCheck 取消慢/停滞的 worker：停止这次传输、换下一个镜像。
        
        已落盘的完整 block 留在 bitfield 里，未完成的部分仍是洞，下一轮 _dispatch
        会重新认领（Surge health.go:71-97 cancel 后 worker.go:112-140 只重排
        剩余区间，不消耗 MaxTaskRetries）。"""
        self._stop_slot(slot)
        self._release_hedge(slot)
        slot.cancelled = True
        slot.force_fresh = True      # 下一轮必须换新连接，不能复用被限速的旧连接
        slot.url_idx = (slot.url_idx + 1) % len(self.urls)

    def _health_check(self):
        """每秒一次的 HealthCheck（Surge health.go:11-99 + worker.go:369-386）。

        判据全部来自 Surge：
        - 每 2 秒滑窗算一次 recentSpeed，EMA 平滑 α=0.3（config.SPEED_SMOOTHING）
        - 2 秒没收到字节按 GetSpeed 衰减（task.go:54-77）
        - 任务启动 SLOW_WORKER_GRACE(5s) 内不判慢（health.go:63-66）
        - 无活动 ≥ StallTimeout(3s) 取消（health.go:68-81）
        - 速度 >0 且 < mean × SLOW_WORKER_THRESHOLD(0.3) 取消（health.go:83-97）
        """
        now = time.monotonic()
        if now - self._last_health < 1.0:
            return
        self._last_health = now
        active = [s for s in self.slots if s.active]
        if not active:
            return

        speeds = {}
        for s in active:
            elapsed = now - s.window_start
            if elapsed >= 2.0:
                recent = s.window_bytes / elapsed
                if s.speed == 0:
                    s.speed = recent
                else:
                    s.speed = (1 - self.speed_alpha) * s.speed + self.speed_alpha * recent
                s.window_bytes = 0
                s.window_start = now
            spd = s.speed
            idle = now - (s.last_activity or s.task_start)
            if s.last_activity and idle > 2.0:
                spd *= 2.0 / idle          # Surge GetSpeed 的衰减
            speeds[s.index] = spd

        vals = [v for v in speeds.values() if v > 0]
        mean = sum(vals) / len(vals) if vals else 0.0
        # Surge health.go:33-52：活跃速度样本不足 2 个时（尾巴只剩一条连接），
        # 均值就是它自己，相对慢速永远不触发；改用整单累计速度作基准。
        if len(vals) < 2:
            elapsed = now - self._session_start
            if elapsed > 5.0:
                gained = max(0, self.ctrl.done_bytes() - self._session_start_done)
                global_speed = gained / elapsed
                if global_speed > 0:
                    mean = global_speed

        for s in active:
            if not s.active:
                continue
            if now - s.task_start < self.slow_grace:
                continue
            if s.last_activity and now - s.last_activity >= self.stall_timeout:
                self._cancel_slow(s, 'stall')
                continue
            if mean > 0:
                spd = speeds.get(s.index, 0.0)
                if spd > 0 and spd < self.slow_threshold * mean:
                    self._cancel_slow(s, 'slow')

    def _teardown(self):
        for slot in self.slots:
            if slot.active:
                self._stop_slot(slot)
            if slot.curl is not None:
                try:
                    slot.curl.close()
                except Exception:
                    pass
                slot.curl = None
            if slot.fh is not None:
                try:
                    slot.fh.close()
                except Exception:
                    pass
                slot.fh = None
        if self.multi is not None:
            try:
                self.multi.close()
            except Exception:
                pass
            self.multi = None


def _subtract(spans, cuts):
    """区间集合差：从 spans 里扣掉 cuts 已占用的部分，返回剩余片段"""
    out = []
    for s, e in spans:
        pieces = [(s, e)]
        for cs, ce in cuts:
            if not pieces:
                break
            nxt = []
            for ps, pe in pieces:
                if ce <= ps or cs >= pe:
                    nxt.append((ps, pe))
                    continue
                if ps < cs:
                    nxt.append((ps, cs))
                if ce < pe:
                    nxt.append((ce, pe))
            pieces = nxt
        out.extend(pieces)
    return out


def _why(errno, msg):
    # docs/libcurl/libcurl-errors.md：28 = 操作超时（含 LOW_SPEED 触发）
    table = {28: 'low speed / timeout', 33: 'server refused range', 23: 'write error',
             56: 'connection reset', 18: 'short transfer'}
    return '%d %s' % (errno, table.get(errno, msg or ''))


# ---------------- 入口：与 fetch() 的契约 ----------------

def try_segment(url, final, path, progress=None, stop=None, candidates=None, probed=None):
    """返回 Result 表示"这件事我负责到底了"；返回 None 表示"这活不该走分段"，
    调用方回落到单连接。回 None 时保证磁盘上一个字节都没动过。"""
    from delivery import claim_target, filename_from_disposition, release_claim, target_for
    from result import Result
    from transport.probe import probe_candidates
    from utils.file_handler import FileHandler

    cands = list(dict.fromkeys(u for u in (candidates or [url]) if u))
    # 单候选保持原来的探测预算（CONNECT_TIMEOUT，无总超时）；多候选才用
    # Surge ProbeMirrorsWithProxy 的 5 秒并发预算（fetch 已探测过则直接复用）。
    probe_timeout = 5.0 if len(cands) > 1 else None
    disposition = None
    ctype = ''
    ctrl_path = control_path(path)
    resume = False
    total = 0
    if path.exists() and os.path.exists(ctrl_path):
        try:
            total = path.stat().st_size
        except OSError:
            total = 0
        if total > 0:
            st = Control(ctrl_path, total)
            if st.done:
                return _promote(path, final, url, total, disposition, ctype)
            resume = True

    if path.exists() and not resume:
        # 旧的单连接残片（没有 .pcdl 控制文件）：既不能拿来分段，也绝不能删。
        # 交给 download.py 的单连接续传，从它的 st_size 接着走。
        return None

    if not resume:
        # 并发探测全部候选，每个 5 秒预算（Surge ProbeMirrorsWithProxy）。
        # 旧路径是顺序 fetch：一个挂死的镜像要烧掉 CONNECT_TIMEOUT=20s，
        # 三个镜像轮下来光等就 1 分钟，才轮到能用的那个。
        if probed is None:
            probed = probe_candidates(cands, timeout=probe_timeout)
        range_ok = [p for p in probed if p[1] == 206 and p[2] > 0]
        if not range_ok:
            return None
        total = range_ok[0][2]
        meta = range_ok[0][4] if len(range_ok[0]) > 4 else {}
        disposition = meta.get('content-disposition')
        ctype = meta.get('content-type', '')
        if total < int(getattr(config, 'SEGMENT_MIN_SIZE', 4 * 1024 * 1024)):
            return None
        dl_urls = [p[3] or p[0] for p in range_ok]
    else:
        # 续传：控制文件只记"哪些字节已落盘"，签名地址/凭证有寿命，
        # 所以地址每轮重走一次探测（顺便拿跳转后的真实地址），总长仍以本地控制文件为准
        if probed is None:
            probed = probe_candidates(cands, timeout=probe_timeout)
        alive = [p for p in (probed or []) if p[1] in (200, 206)]
        if alive:
            meta = alive[0][4] if len(alive[0]) > 4 else {}
            disposition = meta.get('content-disposition')
            ctype = meta.get('content-type', '')
        dl_urls = [p[3] or p[0] for p in alive] or cands

    workers = conn_count(total)
    if workers <= 1:
        return None

    claim_lock = None
    if not resume:
        # 探测头已到：写第一个字节 / 建 .pcdl 前先定最终名字并原子占位
        disp = filename_from_disposition(disposition) if disposition else None
        desired = target_for(final, disp, ctype)
        final, claim_lock = claim_target(desired)
        path = final
        ctrl_path = control_path(path)
        FileHandler.ensure_directory(final)
        for stale in (path, ctrl_path):
            try:
                os.unlink(stale)
            except OSError:
                pass
        disposition = None      # target 已经含真名/避让编号，finish 不再改名

    try:
        engine = Engine(dl_urls[0], final, path, total, workers, progress=progress, stop=stop,
                        urls=dl_urls)
        ok = engine.run()
        if ok:
            size = FileHandler.get_file_size(path)
            if size != total:
                return Result(False, 'size mismatch %d != %d' % (size, total), False)
            return _promote(path, final, url, total, disposition, ctype)
        return Result(False, engine.reason or 'segment failed', False)
    finally:
        release_claim(claim_lock)


def conn_count(total):
    """Surge downloader.go:82-137：round(sqrt(sizeMB))，配置值只作上限"""
    size_mb = total / (1024.0 * 1024.0)
    n = int(round(math.sqrt(max(1.0, size_mb))))
    cap = int(getattr(config, 'SEGMENT_CONNECTIONS', 16))
    floor = int(getattr(config, 'SEGMENT_MIN_CONNECTIONS', 2))
    min_chunk = int(getattr(config, 'MIN_CHUNK_SIZE', 2 * 1024 * 1024))
    # 洞的总量不够分时，多开连接只会互相排队
    by_size = max(1, total // max(1, min_chunk))
    return max(1, min(n, cap, by_size, max(floor, by_size)))


def _promote(path, final, url, total=0, disposition=None, ctype=None):
    from result import Result
    from delivery import filename_from_disposition, finish
    from utils.file_handler import FileHandler
    size = FileHandler.get_file_size(path)
    if total and size != total:
        return Result(False, 'size mismatch %d != %d' % (size, total), False)
    ctrl = control_path(path)
    try:
        os.unlink(ctrl)
    except OSError:
        pass
    name = filename_from_disposition(disposition) if disposition else None
    return finish(path, final, name, url, ctype=ctype)


