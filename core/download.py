# core/download.py - 唯一的下载引擎（单文件 / 批量共用同一条路径）
#
# 依据（E:\source\github.com\curl\curl）：
#   docs/libcurl/opts/CURLOPT_RESUME_FROM.md  续传只发 Range，服务器若忽略 Range 回 200
#       （docs 里写明 "If the server does not support a resume, ... CURLE_RANGE_ERROR"），
#       所以在追加模式下收到 200 必须把 目标文件 作废，否则全量数据会接在旧字节后面。
#   RFC 9110 §15.5.16  416 Range Not Satisfiable：请求起点超出资源长度，本地已不小于远端。
#   docs/libcurl/opts/CURLOPT_LOW_SPEED_LIMIT.md / _TIME.md  平均速率低于门槛持续 N 秒才中止，
#       lib/progress.c:130-169 的实现是"连续低于"（回升即清零重计）。
#   docs/libcurl/opts/CURLOPT_HEADERFUNCTION.md  逐行交付响应头，用它取 Content-Disposition /
#       Content-Range / cf-mitigated。
#
# 一个 URL、一个 easy handle、一个 目标文件；原子改名只在验完之后发生。
import base64
import binascii
import hashlib
import os
import re
import sys
import time
from collections import namedtuple
from pathlib import Path
from urllib.parse import urlparse

import pycurl

import config
from core import curl_session
from utils import manifest
from utils.file_handler import FileHandler
from utils.url_utils import named_path, to_ascii


class LazyWriter:
    """写第一个字节时才建文件。

    为什么要延迟：真名（`Content-Disposition`）与类型（`Content-Type`）都在响应头里，
    而响应头一定早于正文。延迟到正文那一刻建文件，名字就已经是对的 ——
    中断的下载也不会留下一个叫 `download` 的无后缀半成品。
    """

    __slots__ = ('base', 'owner', 'offset', 'fp')

    def __init__(self, base, owner, offset=0):
        self.base = base
        self.owner = owner          # 带 disposition / ctype / path / final 的那个 Transfer
        self.offset = offset
        self.fp = None

    def _open(self):
        target = named_path(self.base, getattr(self.owner, 'disposition', None),
                            getattr(self.owner, 'ctype', None))
        if target != self.base:
            FileHandler.ensure_directory(target)
            self.owner.path = target
            self.owner.final = target
        mode = 'ab' if self.offset else 'wb'
        self.fp = open(target, mode, buffering=1024 * 1024)
        return self.fp

    def write(self, data):
        fp = self.fp or self._open()
        return fp.write(data)

    def close(self):
        if self.fp is not None:
            self.fp.close()
            self.fp = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

from utils.url_utils import to_ascii

Result = namedtuple('Result', 'ok reason skipped')

_HTML_OK_SUFFIX = ('.html', '.htm', '.txt', '.xml', '.json')
_CHALLENGE_MARK = ('cf-mitigated', 'challenge')


# ---------------- 路径 ----------------

def resolve_paths(url: str, output_dir: str, filename: str = None):
    """只返回一个路径：内容直接写目标文件，不再有 目标文件。
    进度标记是同目录的 `<name>.pcdl`（16KiB bitfield），下完即删。
    filename 没写扩展名时沿用 URL 的。"""
    final = FileHandler.build_local_path(url, output_dir)
    if filename:
        named = Path(FileHandler.sanitize_filename(filename))
        if not named.suffix:
            named = named.with_suffix(final.suffix)
        final = Path(output_dir) / named.name
    FileHandler.ensure_directory(final)
    return final, final


def state_path(final: Path) -> Path:
    """进度标记：<name>.pcdl。存在 = 没下完。"""
    return Path(str(final) + '.pcdl')


# ---------------- 远端长度探测 ----------------

def remote_probe(url: str, start: int = 0):
    """1 字节 Range 探远端总长度：(状态码, 总字节, 跳转后的真实地址)。这些图站 HEAD 不给 Content-Length，只能这样问

    顺带把 EFFECTIVE_URL 带出去：hf-mirror.com 这类镜像会 302 到 CDN（如 cas-bridge.xethub.hf.co），
    分段连接直接用真实地址就能省掉每条各一次 302（一次跳转=一条 TCP+TLS）。
    签名地址有寿命，所以只在本轮下载内复用，续传时重探。
    """
    curl = curl_session.new_curl()
    headers = {}

    def on_header(line):
        text = line.decode('iso-8859-1', errors='ignore').strip()
        if text[:5] == 'HTTP/':
            parts = text.split()
            headers.clear()                   # 只看最后一段响应头
            if len(parts) >= 2 and parts[1].isdigit():
                headers[':status'] = parts[1]
        elif ':' in text:
            key, value = text.split(':', 1)
            headers[key.strip().lower()] = value.strip()
        return len(line)

    def on_body(data):
        # 头到手就能判了，正文不必收：服务器可以不理会 `Range: 0-0` 回 200 + 整个文件，
        # 慢链路上这一问能拖上百秒。写回调返回的字节数与收到的不符，libcurl 就地掐断
        # （`docs/libcurl/opts/CURLOPT_WRITEFUNCTION.md`）。3xx 那一跳的正文让它读完。
        if 300 <= int(headers.get(':status') or 0) < 400:
            return len(data)
        return 0

    final_url = url
    try:
        curl.setopt(pycurl.URL, to_ascii(url))
        curl.setopt(pycurl.RANGE, '%d-%d' % (start, start))
        curl.setopt(pycurl.NOPROGRESS, 1)     # 探测不要 libcurl 自带的进度表，它会往 stderr 画
        curl.setopt(pycurl.WRITEFUNCTION, on_body)
        curl_session.prepare(curl, url, on_header=on_header)
        try:
            curl.perform()
        except pycurl.error:
            pass                              # 掐断是我们自己干的，头和状态码都已经收齐
        status = curl.getinfo(pycurl.RESPONSE_CODE)
        total = _total_from_headers(headers, status, start)
        final_url = curl.getinfo(pycurl.EFFECTIVE_URL) or url
        if status in (200, 206, 416):
            return status, total, final_url
        return status, -1, final_url
    except Exception:
        return -1, -1, final_url
    finally:
        curl.close()


def remote_size(url: str, start: int = 0):
    status, total, _ = remote_probe(url, start)
    return status, total


def _total_from_headers(headers: dict, status: int, offset: int = 0) -> int:
    """206/416 的 Content-Range 里是总量；200 的 Content-Length 就是总量"""
    content_range = headers.get('content-range', '')
    if '/' in content_range:
        tail = content_range.rsplit('/', 1)[-1].strip()
        if tail.isdigit():
            return int(tail)
    length = headers.get('content-length', '')
    if length.isdigit():
        total = int(length)
        # 206 的 Content-Length 是本段长度，要加上起点；416 的 Content-Length 不可信
        if status == 206:
            return offset + total if offset else total
        return total
    return 0


# ---------------- 服务器给的校验和 ----------------

def _expected_digest(headers: dict):
    """Content-MD5（RFC 1864）或 Digest（RFC 9530），返回 (算法, 摘要字节) 或 None"""
    raw = headers.get('content-md5', '').strip()
    if raw:
        try:
            return ('md5', base64.b64decode(raw))
        except (ValueError, binascii.Error):
            pass
    for item in headers.get('digest', '').split(','):
        algo, _, value = item.partition('=')
        algo = algo.strip().lower().replace('-', '')
        value = value.strip().strip(':')
        if algo in ('md5', 'sha256', 'sha512') and value:
            try:
                return (algo, base64.b64decode(value))
            except (ValueError, binascii.Error):
                continue
    return None


def _digest_matches(path: Path, headers: dict) -> bool:
    expected = _expected_digest(headers)
    if expected is None:
        return True
    algo, want = expected
    digest = hashlib.new(algo)
    try:
        with open(path, 'rb') as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b''):
                digest.update(chunk)
    except OSError:
        return False
    return digest.digest() == want


# ---------------- 跳过判断（零请求优先） ----------------

def _already_have(final: Path, path: Path, url: str) -> bool:
    """成品在本地且可信就返回 True；没下完（有 .pcdl）就返回 False 让上层续传"""
    if not final.exists():
        return False
    if state_path(final).exists():
        # 有进度标记 = 明确没下完，不管大小像不像完整件，都不能当成品
        return False
    size = FileHandler.get_file_size(final)
    parent = final.parent

    if manifest.matches(parent, final.name, size):
        return True
    if manifest.has_entry(parent, final.name):
        # 账本里有记录但对不上：内容被动过
        _unlink(final)
        manifest.forget(parent, final.name)
        return False

    state = FileHandler.is_complete(final)
    if state is True:
        manifest.record(parent, final.name, size, verified=False)
        return True
    if state is False:
        _unlink(final)
        return False

    # 未知容器：问服务器要长度再比（416 表示本地已不小于远端，也算完整）
    status, total = remote_size(url, size)
    if status == 416 and total and size >= total:
        if size > total:
            try:
                os.truncate(final, total)
            except OSError:
                pass
        manifest.record(parent, final.name, FileHandler.get_file_size(final), verified=False)
        return True
    if status in (200, 206) and total and size == total:
        manifest.record(parent, final.name, size, verified=False)
        return True

    # 对不上或探不到：不能当完整，退成 目标文件 续传
    try:
        os.replace(final, path)
    except OSError:
        pass
    return False


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


# ---------------- 单次传输判定（fetch 与 multi 共用同一条规则） ----------------

class Transfer:
    """一次传输（一个 URL、一个 easy handle、一个 目标文件）的状态，供 judge 判定下一步"""

    __slots__ = ('url', 'final', 'path', 'offset', 'disposition', 'headers',
                 'status', 'ctype', 'written', 'total', 'clearance_tried',
                 'attempts_left', 'last_reason', 'host', 'retry_after', 'guard')

    def __init__(self, url, final, path, offset, attempts_left):
        self.url = url
        self.final = final
        self.path = path
        self.offset = offset
        self.disposition = None
        self.headers = {}
        self.status = 0
        self.ctype = ''
        self.written = 0
        self.total = 0
        self.clearance_tried = False
        self.attempts_left = attempts_left
        self.last_reason = 'unknown'
        self.host = (urlparse(url).hostname or url)


def judge(t: Transfer) -> str:
    """一次传输完成后判定下一步。返回 'done' / 'retry' / 'retry_clearance' / 'fail'。

    会把判定产生的副作用（删 目标文件、改 offset、扣重试次数、填 last_reason）写回 t。
    与 fetch() 旧循环体的规则一一对应，multi 引擎与 fetch 共用，避免两套漂移。
    """
    status = t.status
    headers = t.headers
    offset = t.offset
    written = t.written
    total = _total_from_headers(headers, status, offset)
    t.total = total

    # 403 + cf-mitigated: challenge → 注入 Firefox 通行 cookie 后立刻重试（只触发一次）
    if status == 403 and str(headers.get('cf-mitigated', '')).lower() == _CHALLENGE_MARK[1] \
            and not t.clearance_tried:
        t.clearance_tried = True
        t.attempts_left -= 1
        t.offset = 0
        return 'retry_clearance' if t.attempts_left >= 0 else 'fail'

    if status in (401, 403, 404, 410):
        if not offset:
            _unlink(t.path)
        t.last_reason = 'HTTP %d' % status
        return 'fail'

    if 200 <= status < 300:
        # 服务器忽略了 Range：回 200 并把全量追加进已有文件 → 已损坏，作废重下
        if offset and status == 200:
            _unlink(t.path)
            t.offset = 0
            t.attempts_left -= 1
            t.last_reason = 'server ignored Range'
            return 'retry' if t.attempts_left >= 0 else 'fail'

        suffix = t.final.suffix.lower()
        if 'text/html' in t.ctype and suffix not in _HTML_OK_SUFFIX:
            _unlink(t.path)
            t.last_reason = 'looks like a web page, not a file (add -p to scrape it)'
            return 'fail'
        if 'mpegurl' in t.ctype or '/m3u' in t.ctype:
            _unlink(t.path)
            t.last_reason = 'looks like an HLS playlist (add -m for the stream)'
            return 'fail'

        if written > 0 and (total <= 0 or written >= total):
            if written > total > 0:
                try:
                    os.truncate(t.path, total)
                except OSError:
                    pass
                written = total
            if not _digest_matches(t.path, headers):
                _unlink(t.path)
                t.offset = 0
                t.attempts_left -= 1
                t.last_reason = 'checksum mismatch'
                return 'retry' if t.attempts_left >= 0 else 'fail'
            return 'done'
        t.last_reason = 'incomplete %d/%d bytes' % (written, total) if total else 'empty response'
        t.offset = written
        t.attempts_left -= 1
        return 'retry' if t.attempts_left >= 0 else 'fail'

    if status == 416:
        # 起点越界：本地已不小于远端，截回总量即可（RFC 9110 §15.5.16）
        if written:
            if total and written > total:
                try:
                    os.truncate(t.path, total)
                except OSError:
                    pass
            return 'done'
        _unlink(t.path)
        t.offset = 0
        t.attempts_left -= 1
        t.last_reason = 'HTTP 416'
        return 'retry' if t.attempts_left >= 0 else 'fail'

    t.offset = written
    t.last_reason = 'HTTP %d' % status
    t.attempts_left -= 1
    return 'retry' if t.attempts_left >= 0 else 'fail'


# ---------------- 主流程 ----------------

def fetch(url: str, output_dir: str, filename: str = None, resume: bool = True,
          progress=None, stop=None, attempts: int = None) -> Result:
    """下载一个 URL 到 output_dir。progress 需要 .update(done, total) 与 .finish()"""
    final, path = resolve_paths(url, output_dir, filename)

    if getattr(config, 'OVERWRITE', False):
        _unlink(final)
        _unlink(path)

    if _already_have(final, path, url):
        return Result(True, '', True)

    # 换一身浏览器握手先试一趟；不成立就原路继续，盘上字节不动
    if getattr(config, 'IMPERSONATE', ''):
        from core import impersonate_fetch
        outcome = impersonate_fetch.try_download(url, path, progress=progress, stop=stop)
        if outcome is not None:
            kind, disposition = outcome[0], outcome[1]
            written = outcome[2] if len(outcome) > 2 else path
            if kind == 'aborted':
                return Result(False, 'aborted', False)
            # written 已经是按响应头定好的名字；_finish 只做进度标记清理与记账
            return _finish(written, written,
                           _filename_from_disposition(disposition) if disposition else None, url)

    # 从零开始的新下载：先试 Surge 式多连接分段（Range 支持且文件够大才走，否则回落单连接）
    if getattr(config, 'ENABLE_SEGMENT_DOWNLOAD', True):
        if state_path(final).exists():
            # 有 .pcdl = 上次分段没跑完，必须按 bitfield 补洞。
            # 走单连接会把稀疏文件的 st_size 当 offset 发 416，然后被 judge 判成 done。
            from core import single_downloader
            seg_result = single_downloader.try_segment(url, final, path, progress=progress, stop=stop)
            if seg_result is not None:
                return seg_result
        elif not path.exists():
            from core import concurrent
            seg_result = concurrent.try_segment(url, final, path, progress=progress, stop=stop)
            if seg_result is not None:
                return seg_result

    offset = FileHandler.get_file_size(path) if path.exists() else 0
    if not resume and path.exists():
        _unlink(path)
        offset = 0

    host = (urlparse(url).hostname or url)
    max_attempts = attempts if attempts and attempts > 0 else max(1, int(config.MAX_RETRIES))
    retry_delay = getattr(config, 'RETRY_DELAY', 1)

    curl = curl_session.new_curl(with_progress=progress is not None)
    t = Transfer(url, final, path, offset, max_attempts)

    def on_header(line):
        text = line.decode('iso-8859-1', errors='ignore').strip()
        if text[:5] == 'HTTP/':
            parts = text.split()
            t.headers.clear()          # 重定向链只看最后一段响应头
            if len(parts) >= 2 and parts[1].isdigit():
                t.headers[':status'] = parts[1]
        elif ':' in text:
            key, value = text.split(':', 1)
            key = key.strip().lower()
            t.headers[key] = value.strip()
            if key == 'content-disposition':
                t.disposition = _filename_from_disposition(value)
            elif key == 'content-type':
                t.ctype = value.lower()
        return len(line)

    guard_holder = {}

    def on_progress(total, done, utotal, uploaded):
        if progress is not None:
            progress.update(t.offset + done, (total or 0) + t.offset if t.offset else (total or 0))
        if stop is not None and stop.is_set():
            return 1
        guard = guard_holder.get('guard')
        return guard(total, done, utotal, uploaded) if guard else 0

    try:
        while t.attempts_left > 0:
            if stop is not None and stop.is_set():
                return Result(False, 'aborted', False)

            t.headers.clear()
            # 每次尝试重置心跳：dlnow 从本次传输重新计数，不能沿用上一次 attempt 的字节
            guard_holder['guard'] = curl_session.stall_guard(config.STALL_TIMEOUT)
            try:
                curl.setopt(pycurl.URL, to_ascii(url))
                curl.setopt(pycurl.RESUME_FROM, t.offset)
                curl.setopt(pycurl.XFERINFOFUNCTION, on_progress)
                curl_session.prepare(curl, url, on_header=on_header)
                writer = LazyWriter(path, t, t.offset)
                def on_body(data, w=writer):
                    # 3xx 的正文不是文件内容。libcurl 跟随时本应丢掉（`lib/http.c:2589-2600`
                    # 的 `ignorebody`），但只有 `conn->bits.close` 那条是"读完头就断"，
                    # 其余情况正文仍会喂到写回调：实测 302 的 892 字节 HTML 落在文件头，
                    # 1GB 的成品整体错位。这里按当前跳的状态码决定写不写。
                    if 300 <= int(t.headers.get(':status') or 0) < 400:
                        return len(data)
                    w.write(data)
                    return len(data)
                curl.setopt(pycurl.WRITEFUNCTION, on_body)
                try:
                    curl_session.drive(curl, stop)   # 不用 perform()：Ctrl+C 要能落地
                finally:
                    writer.close()
            except pycurl.error as exc:
                code = exc.args[0] if exc.args else 0
                t.last_reason = 'curl %s %s' % (code, exc.args[1] if len(exc.args) > 1 else '')
                if stop is not None and stop.is_set():
                    return Result(False, 'aborted', False)
                before = t.offset
                t.offset = FileHandler.get_file_size(path) if path.exists() else 0
                if t.offset > before:
                    # 这一趟真的往前搬了字节：单文件轴是"持久"，续传的一段不该消耗重试梯子。
                    # 写 max(attempts_left, 1) 就只剩一次机会，撞上超时便整单判 Failed
                    # （111,708/134,775 那次的来源）。
                    t.attempts_left = max_attempts
                else:
                    t.attempts_left -= 1
                if t.attempts_left > 0:
                    time.sleep(retry_delay * (2 ** (max_attempts - t.attempts_left - 1)))
                continue

            t.status = curl.getinfo(pycurl.RESPONSE_CODE)
            t.ctype = (curl.getinfo(pycurl.CONTENT_TYPE) or '').lower()
            t.written = FileHandler.get_file_size(path) if path.exists() else 0

            action = judge(t)
            if action == 'done':
                if progress is not None and hasattr(progress, 'final'):
                    progress.final(t.written)     # 末帧：不加这一下，屏幕停在最后一个回调的百分比
                return _finish(t.path, t.final, t.disposition, url)
            if action == 'retry_clearance':
                from core import cf_clearance
                if cf_clearance.ensure_clearance(url, quiet=True):
                    _unlink(t.path)
                    t.offset = 0
                    continue                      # 立刻重试，不退避
                t.last_reason = 'Cloudflare challenge on %s, no clearance in Firefox' % host
                return Result(False, _fail_reason(t), False)
            if action == 'retry':
                if t.attempts_left > 0:
                    time.sleep(retry_delay * (2 ** (max_attempts - t.attempts_left - 1)))
                continue
            return Result(False, _fail_reason(t), False)
    finally:
        curl.close()

    return Result(False, _fail_reason(t), False)


def _fail_reason(t: Transfer) -> str:
    """失败时要说清盘上还剩多少：只报 curl 28，看着像一字节没下到"""
    kept = FileHandler.get_file_size(t.path) if t.path.exists() else 0
    if kept <= 0:
        return t.last_reason
    total = t.total or 0
    if total:
        return '%s (kept %d/%d bytes, rerun to resume)' % (t.last_reason, kept, total)
    return '%s (kept %d bytes, rerun to resume)' % (t.last_reason, kept)


def _finish(path: Path, final: Path, disposition: str, url: str) -> Result:
    """收尾：内容已经在目标文件里了，只剩删进度标记 + 改名（若服务器给了真名）"""
    # 内容直接写在目标名下，这里不再 os.replace 自己到自己：
    # Windows 上 MoveFileEx 同路径会报错，而这一步在无 目标文件 的设计里本来就不需要。
    if os.path.abspath(str(path)) != os.path.abspath(str(final)):
        try:
            os.replace(path, final)
        except OSError as exc:
            return Result(False, 'rename failed: %s' % exc, False)
    _unlink(state_path(final))
    if disposition and disposition != final.name:
        target = final.with_name(disposition)
        try:
            os.replace(final, target)
            final = target
        except OSError:
            pass
    manifest.record(final.parent, final.name, FileHandler.get_file_size(final))
    return Result(True, '', False)


def _filename_from_disposition(value: str):
    """Content-Disposition 里的真名：RFC 6266 / 5987 的 filename* 优先"""
    match = re.search(r"filename\*\s*=\s*(?:UTF-8'')?([^;]+)", value, re.I)
    if match:
        name = match.group(1).strip().strip('"')
        try:
            from urllib.parse import unquote
            name = unquote(name)
        except Exception:
            pass
        return FileHandler.sanitize_filename(name)
    match = re.search(r'filename\s*=\s*"([^"]+)"', value, re.I)
    if match:
        return FileHandler.sanitize_filename(match.group(1))
    match = re.search(r"filename\s*=\s*([^;]+)", value, re.I)
    if match:
        return FileHandler.sanitize_filename(match.group(1).strip())
    return None
