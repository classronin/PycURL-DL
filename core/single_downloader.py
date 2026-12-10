# core/single_downloader.py - 单文件模式：高速且持久
# 结构照 Surge internal/strategy/concurrent：InitialConnectionCount 起步、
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
VERSION = 1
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

    def mark(self, offset, length):
        """把 [offset, offset+length) 标为已落盘。首尾按 block 取整覆盖。"""
        if length <= 0 or self.bits == 0:
            return
        start = max(0, int(offset) // self.block)
        end = min(self.bits, (int(offset) + int(length) + self.block - 1) // self.block)
        for i in range(start, end):
            self.field[i >> 3] |= (1 << (i & 7))
        self._dirty = True
        import time
        if not self._dirty_since:
            self._dirty_since = time.monotonic()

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
        return sum(self._popcount(b) for b in self.field) * self.block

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
# 1) 并发数 —— Surge internal/strategy/concurrent/downloader.go:82-137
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
from core import curl_session
from utils.url_utils import to_ascii

_TICK = 1.0          # 渲染节流：libcurl 自己的进度节流也是 1 秒（progress.c:531-534）


class _Slot:
    """一条常驻连接 + 自己的文件句柄。句柄复用时只换 Range，连接池与 TLS 会话留着"""

    __slots__ = ('index', 'curl', 'fh', 'active', 'start', 'end', 'pos', 'stop_at', 'buffer')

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


class _Abort(Exception):
    pass


class Engine:
    def __init__(self, url, final, path, total, workers, progress=None, stop=None,
                 low_speed_limit=None, low_speed_time=None):
        self.url = url
        self.final = final
        self.path = path
        self.total = int(total)
        self.workers = max(1, int(workers))
        self.progress = progress
        self.stop = stop
        # 单连接在 100Mbps / 11 路下的期望约 1MB/s，取 1/32 作为"停滞"门限；
        # 15 秒只够挪 480KB，短于最小块 2MB，所以它只在"真的不动"时成立。
        self.low_speed_limit = int(low_speed_limit if low_speed_limit is not None
                                   else getattr(config, 'SEGMENT_LOW_SPEED_LIMIT', 32 * 1024))
        self.low_speed_time = int(low_speed_time if low_speed_time is not None
                                  else getattr(config, 'SEGMENT_LOW_SPEED_TIME', 15))
        self.min_chunk = int(getattr(config, 'MIN_CHUNK_SIZE', 2 * 1024 * 1024))
        self.ctrl = Control(control_path(path), self.total)
        self.slots = []
        self.multi = None
        self.failures = 0
        self.max_failures = max(4, int(getattr(config, 'MAX_RETRIES', 3)) * self.workers * 2)
        self.reason = ''
        self._last_render = 0.0
        self._last_done = 0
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
        try:
            self._build_slots()
            self._loop()
        finally:
            self._teardown()
        if self.ctrl.done:
            self.ctrl.close()
            self.ctrl.unlink()
            return True
        self.ctrl.close()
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

    def _build_slots(self):
        for i in range(self.workers):
            slot = _Slot(i)
            slot.curl = self._new_handle(slot)
            self.slots.append(slot)

    def _new_handle(self, slot):
        curl = curl_session.new_curl()
        curl.setopt(pycurl.NOPROGRESS, 1)        # 进度不走回调，走 bitfield
        # 保留 configure() 给的 HTTP/2（TLS 上协商）。实测同 URL 同 11 路：
        #   h2 = 98s，强制 1.1 = 148s（1.5 倍差），所以 1.1 不是答案，撤掉。
        # 真正让 11 条连接变成 1 条的是 multi 的多路复用默认值，已在 run() 里关掉。
        curl.setopt(pycurl.LOW_SPEED_LIMIT, self.low_speed_limit)
        curl.setopt(pycurl.LOW_SPEED_TIME, self.low_speed_time)
        curl.setopt(pycurl.URL, to_ascii(self.url))
        curl.setopt(pycurl.WRITEFUNCTION, lambda data, s=slot: self._on_body(s, data))
        # 响应头必须自己看：Range 请求回了 200 就不能写正文（见 _on_header）
        curl_session.prepare(curl, self.url,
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
            self._render()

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
                # 依据 Surge internal/strategy/concurrent/worker.go StealWork：
                # 否则最后几条大体量区间只有 2~3 条连接在搬，其余 8 条空转。
                self._steal(slot)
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
        mid = victim.pos + (((victim.stop_at - victim.pos) // 2) // BLOCK) * BLOCK
        if mid - victim.pos < self.min_chunk or victim.stop_at - mid < self.min_chunk:
            return False
        tail_end = victim.stop_at
        victim.stop_at = mid          # 它会在 mid 处自行收笔
        self._start(slot, mid, tail_end)
        return True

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
        curl = slot.curl
        try:
            curl.setopt(pycurl.RANGE, '%d-%d' % (start, end - 1))
            curl.setopt(pycurl.URL, to_ascii(self.url))
            curl_session.prepare(curl, self.url)
            self.multi.add_handle(curl)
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
        # 依据 Surge internal/strategy/concurrent/worker.go 的 clampWriteToStopAt：
        # 正在跑的 Range 已经发出去了，收不回来，能改的只有"写到哪里为止"。
        if slot.pos >= slot.stop_at:
            return 0
        room = slot.stop_at - slot.pos
        if len(data) > room:
            data = data[:room]
        slot.fh.seek(slot.pos)
        slot.fh.write(data)
        slot.pos += len(data)
        self.ctrl.mark(slot.pos - len(data), len(data))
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
                        self._stop_slot(slot)
                        if planned:
                            break        # 偷走的尾部写满就停，不是失败
                        self.failures += 1
                        self.reason = _why(errno, item[2] if len(item) > 2 else '')
                        if errno in (33, 34):    # CURLE_RANGE_ERROR / CURLE_HTTP2
                            self.failures = self.max_failures
                        break
            if not ok and not bad:
                return

    def _render(self):
        if self.progress is None:
            return
        now = time.monotonic()
        if now - self._last_render < _TICK:
            return
        self._last_render = now
        done = self.ctrl.done_bytes()
        if done == self._last_done and done < self.total:
            return
        self._last_done = done
        try:
            self.progress.update(done, self.total)
        except Exception:
            pass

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

def try_segment(url, final, path, progress=None, stop=None):
    """返回 Result 表示"这件事我负责到底了"；返回 None 表示"这活不该走分段"，
    调用方回落到单连接。回 None 时保证磁盘上一个字节都没动过。"""
    from core.download import Result, remote_probe
    from utils.file_handler import FileHandler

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
                return _promote(path, final, url, total)
            resume = True

    if path.exists() and not resume:
        # 旧的单连接残片（没有 .pcdl 控制文件）：既不能拿来分段，也绝不能删。
        # 交给 download.py 的单连接续传，从它的 st_size 接着走。
        return None

    dl_url = url
    if not resume:
        status, total, dl_url = remote_probe(url, 0)
        if status != 206 or total <= 0:
            return None
        if total < int(getattr(config, 'SEGMENT_MIN_SIZE', 4 * 1024 * 1024)):
            return None
        FileHandler.ensure_directory(final)
        for stale in (path, ctrl_path):
            try:
                os.unlink(stale)
            except OSError:
                pass
    else:
        # 续传：控制文件只记"哪些字节已落盘"，签名地址/凭证有寿命，
        # 所以地址每轮重走一次探测（顺便拿跳转后的真实地址），总长仍以本地控制文件为准
        _status, _total, probed = remote_probe(url, 0)
        if probed:
            dl_url = probed

    workers = conn_count(total)
    if workers <= 1:
        return None

    engine = Engine(dl_url, final, path, total, workers, progress=progress, stop=stop)
    ok = engine.run()
    if ok:
        size = FileHandler.get_file_size(path)
        if size != total:
            return Result(False, 'size mismatch %d != %d' % (size, total), False)
        return _promote(path, final, url, total)
    return Result(False, engine.reason or 'segment failed', False)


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


def _promote(path, final, url, total=0):
    from core.download import _finish, Result
    from utils.file_handler import FileHandler
    size = FileHandler.get_file_size(path)
    if total and size != total:
        return Result(False, 'size mismatch %d != %d' % (size, total), False)
    ctrl = control_path(path)
    try:
        os.unlink(ctrl)
    except OSError:
        pass
    return _finish(path, final, None, url)

