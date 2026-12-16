# media_downloader.py - 视频/流媒体智能下载
# 能力：识别直链视频（含 302 跳转到 S3 预签名）与 HLS(m3u8)；直链支持续传，HLS 分片合并后用 ffmpeg 转 mp4
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse

import pycurl

import config
from transport import curl_session
from utils.fmt import format_eta, format_size, format_speed
from utils.file_handler import FileHandler

VIDEO_EXTS = {'.mp4', '.m4v', '.webm', '.mov', '.mkv', '.ts', '.m3u8', '.flv'}
MEDIA_PATH_HINTS = ('/download', '/play', '/stream', '/watch')
_SNIFF_LIMIT = 64 * 1024


def looks_like_media(url: str) -> bool:
    """粗判：扩展名或路径特征命中即走媒体模式，避免把普通网页误判"""
    path = urlparse(url).path.lower().rstrip('/')
    if path.endswith(tuple(VIDEO_EXTS)):
        return True
    if any(path.endswith(h) for h in MEDIA_PATH_HINTS):
        return True
    return '/api/videos/' in path and path.endswith('/download')


def _parse_filename(disposition: str):
    """解析 Content-Disposition，优先 RFC 5987 的 filename*"""
    if not disposition:
        return None
    match = re.search(r"filename\*\s*=\s*([^;]+)", disposition, re.I)
    if match:
        raw = match.group(1).strip().strip('"')
        if "''" in raw:
            raw = raw.split("''", 1)[1]
        return unquote(raw)
    match = re.search(r'filename\s*=\s*"([^"]+)"', disposition, re.I)
    if match:
        return match.group(1)
    match = re.search(r"filename\s*=\s*([^;]+)", disposition, re.I)
    if match:
        return match.group(1).strip()
    return None


def sniff(url: str) -> dict:
    """
    用 1 字节 Range 嗅探真实类型（跟随 302）。
    返回 {kind, final_url, content_type, total, filename}
    kind: video / hls / html / other
    """
    info = {'kind': 'other', 'final_url': url, 'content_type': '', 'total': 0, 'filename': None}
    headers = {}
    head = []

    def header_cb(line):
        text = line.decode('iso-8859-1', errors='ignore').strip()
        if ':' in text:
            key, value = text.split(':', 1)
            headers[key.strip().lower()] = value.strip()
        return len(line)

    def write_cb(data):
        if sum(len(x) for x in head) < _SNIFF_LIMIT:
            head.append(data[:1024])
            return len(data)
        return 0  # 超过上限就中断，拿到响应头即可

    curl = curl_session.reuse_curl()
    try:
        # prepare 会安装 Cookie 头回调，必须先调它，否则后面的响应头收集会被覆盖
        curl.setopt(pycurl.URL, url)
        curl_session.prepare(curl, url)
        curl.setopt(pycurl.RANGE, "0-0")
        curl.setopt(pycurl.HEADERFUNCTION, header_cb)
        curl.setopt(pycurl.WRITEFUNCTION, write_cb)
        try:
            curl.perform()
        except pycurl.error:
            pass  # 主动中断/超时都不影响已收到的响应头

        code = curl.getinfo(pycurl.RESPONSE_CODE)
        ctype = (curl.getinfo(pycurl.CONTENT_TYPE) or '').lower()
        info['final_url'] = curl.getinfo(pycurl.EFFECTIVE_URL) or url
        info['content_type'] = ctype
        info['filename'] = _parse_filename(headers.get('content-disposition', ''))

        content_range = headers.get('content-range', '')
        match = re.search(r'/(\d+)\s*$', content_range)
        if match:
            info['total'] = int(match.group(1))
        elif headers.get('content-length', '').isdigit():
            info['total'] = int(headers['content-length'])

        body_start = b''.join(head)
        if 'mpegurl' in ctype or info['final_url'].lower().split('?')[0].endswith('.m3u8') \
                or body_start.lstrip().startswith(b'#EXTM3U'):
            info['kind'] = 'hls'
        elif ctype.startswith('video/') or ctype == 'application/octet-stream':
            info['kind'] = 'video'
        elif 'text/html' in ctype or body_start.lstrip().lower().startswith(b'<!doctype html'):
            info['kind'] = 'html'
        elif code >= 400:
            info['kind'] = 'other'
        info['challenge'] = str(headers.get('cf-mitigated', '')).lower() == 'challenge'
    finally:
        try:
            curl.setopt(pycurl.RANGE, None)
            curl.setopt(pycurl.WRITEFUNCTION, None)
            curl.setopt(pycurl.HEADERFUNCTION, None)
        except Exception:
            pass
    return info


def _target_path(info: dict, output_dir: str, filename: str = None) -> Path:
    name = filename or info.get('filename')
    if not name:
        name = os.path.basename(urlparse(info['final_url']).path) or 'video.mp4'
    name = FileHandler.sanitize_filename(name)
    path = Path(name)
    if not path.suffix:
        ext = {'video/webm': '.webm', 'video/quicktime': '.mov',
               'video/x-matroska': '.mkv', 'video/mp2t': '.ts'}.get(info.get('content_type', ''), '.mp4')
        path = path.with_suffix(ext)
    return Path(output_dir) / path.name


class _Progress:
    """媒体直链进度文本：只由旁路观察线程调用，不挂下载回调"""

    def __init__(self, total: int, start: int = 0):
        self.total = total
        self.start = start
        self.t0 = time.time()
        self.last = self.t0
        self.last_bytes = start
        self.speed = 0.0

    def render(self, done: int, final: bool = False):
        if done <= 0:
            return None
        now = time.time()
        if final and now > self.t0:
            self.speed = (done - self.start) / (now - self.t0)
        else:
            dt = now - self.last
            if dt >= 0.1:
                instant = (done - self.last_bytes) / dt
                self.speed = instant if self.speed == 0 else 0.3 * instant + 0.7 * self.speed
                self.last, self.last_bytes = now, done
            if self.speed == 0 and now > self.t0:
                self.speed = (done - self.start) / (now - self.t0)
        if self.total > 0:
            percent = min(100.0, done * 100.0 / self.total)
            eta = (self.total - done) / self.speed if self.speed >= 1 else -1
            return "%s/%s %.1f%% %s %s" % (
                format_size(done).replace(' ', ''), format_size(self.total).replace(' ', ''),
                percent, format_speed(self.speed), format_eta(eta))
        return "%s %s" % (format_size(done).replace(' ', ''), format_speed(self.speed))


def _download_http(info: dict, target: Path, stop_event, resume: bool = True) -> bool:
    """直链下载：内容直接写目标文件，没有中间名；中断后按已有字节数续传"""
    target.parent.mkdir(parents=True, exist_ok=True)
    if not resume and target.exists():
        target.unlink()
    resume_from = target.stat().st_size if target.exists() else 0
    total = info.get('total') or 0
    if total and resume_from >= total:
        return True

    for attempt in range(config.MAX_RETRIES):
        if stop_event and stop_event.is_set():
            return False
        mode = 'ab' if resume_from else 'wb'
        curl = curl_session.reuse_curl(with_progress=False)
        observer = None
        try:
            curl.setopt(pycurl.URL, info['final_url'])
            curl.setopt(pycurl.NOPROGRESS, 1)   # 显示走旁路线程，传输路径不挂回调
            if resume_from:
                curl.setopt(pycurl.RESUME_FROM, resume_from)
            curl_session.prepare(curl, info['final_url'])
            prog = _Progress(total, resume_from)

            def _sample_progress(final=False):
                try:
                    done_now = target.stat().st_size if target.exists() else resume_from
                except OSError:
                    return None
                return prog.render(done_now, final)

            from utils.console import LineObserver
            observer = LineObserver(_sample_progress, interval=0.1).start()
            with open(target, mode, buffering=1024 * 1024) as f:
                curl.setopt(pycurl.WRITEDATA, f)
                curl.perform()
            code = curl.getinfo(pycurl.RESPONSE_CODE)

            # 服务器忽略 Range 时回 200，全量会追加到旧数据后面，只能截断重来
            if resume_from and code == 200:
                with open(target, 'wb'):
                    pass
                resume_from = 0
                continue

            size = target.stat().st_size if target.exists() else 0
            if 200 <= code < 300 and size > 0 and (not total or size >= total):
                return True
            resume_from = size
        except pycurl.error:
            resume_from = target.stat().st_size if target.exists() else 0
        finally:
            if observer is not None:
                observer.stop()
        if attempt < config.MAX_RETRIES - 1:
            time.sleep(getattr(config, 'RETRY_DELAY', 1) * (2 ** attempt))
    return False


class _AnyStop:
    """把 stop_event 与内部 abort 事件合成 drive()/回调可用的单对象"""

    def __init__(self, *events):
        self.events = events

    def is_set(self):
        return any(e is not None and e.is_set() for e in self.events)


def _hls_guard(stop):
    stall = curl_session.stall_guard(getattr(config, 'STALL_TIMEOUT', 2))

    def cb(total, done, utotal, uploaded):
        if stop is not None and stop.is_set():
            return 1
        return stall(total, done, utotal, uploaded)

    return cb


def _fetch_text(url: str, stop=None) -> str:
    import io
    curl = curl_session.new_curl(with_progress=True)
    buf = io.BytesIO()
    try:
        curl.setopt(pycurl.URL, url)
        curl.setopt(pycurl.WRITEDATA, buf)
        curl.setopt(pycurl.XFERINFOFUNCTION, _hls_guard(stop))
        curl_session.prepare(curl, url)
        curl_session.drive(curl, stop)
        if stop is not None and stop.is_set():
            return ''
        return buf.getvalue().decode('utf-8', 'ignore')
    except pycurl.error:
        return ''
    finally:
        curl.close()


def _attr_map(text: str) -> dict:
    attrs = {}
    for m in re.finditer(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)', text):
        attrs[m.group(1)] = m.group(2).strip().strip('"')
    return attrs


def _parse_byterange(value: str, prev_end: int = 0):
    """EXT-X-BYTERANGE: length[@offset] -> ((offset, length), next_end)"""
    m = re.match(r'\s*(\d+)(?:@(\d+))?\s*$', value or '')
    if not m:
        return None, prev_end
    length = int(m.group(1))
    start = int(m.group(2)) if m.group(2) is not None else prev_end
    return (start, length), start + length


def _select_variant(master_text: str, base_url: str, stop=None):
    """主播放列表选 BANDWIDTH 最高的视频子列表，返回 (media_text, media_url)"""
    lines = [ln.strip() for ln in master_text.splitlines() if ln.strip()]
    if not any(ln.startswith('#EXT-X-STREAM-INF') for ln in lines):
        return master_text, base_url
    best_url, best_bw = None, -1
    for i, ln in enumerate(lines):
        if ln.startswith('#EXT-X-STREAM-INF:'):
            attrs = _attr_map(ln.split(':', 1)[1])
            try:
                bandwidth = int(attrs.get('BANDWIDTH', '0'))
            except ValueError:
                bandwidth = 0
            for nxt in lines[i + 1:]:
                if not nxt.startswith('#'):
                    if bandwidth > best_bw:
                        best_bw, best_url = bandwidth, urljoin(base_url, nxt)
                    break
    if not best_url:
        return None, base_url
    return _fetch_text(best_url, stop), best_url


def _parse_media_playlist(text: str, base_url: str):
    """解析媒体播放列表：支持 EXT-X-MAP 初始化段与 EXT-X-BYTERANGE。

    返回 (init, segments)；segment/init 是 {'url', 'range': (offset, length)|None}
    """
    init = None
    segments = []
    pending_range = None
    prev_end = 0
    for raw in text.splitlines():
        ln = raw.strip()
        if not ln:
            continue
        if ln.startswith('#EXT-X-MAP:'):
            attrs = _attr_map(ln.split(':', 1)[1])
            uri = attrs.get('URI')
            if uri:
                brange = None
                if 'BYTERANGE' in attrs:
                    brange, _ = _parse_byterange(attrs['BYTERANGE'], 0)
                init = {'url': urljoin(base_url, uri), 'range': brange}
        elif ln.startswith('#EXT-X-BYTERANGE:'):
            pending_range, prev_end = _parse_byterange(ln.split(':', 1)[1], prev_end)
        elif ln.startswith('#'):
            continue
        else:
            segments.append({'url': urljoin(base_url, ln), 'range': pending_range})
            pending_range = None
    return init, segments


def _download_hls(url: str, target: Path, stop_event) -> bool:
    """HLS：选最高码率，分片并发下载后合并；支持 BYTERANGE/EXT-X-MAP；有 ffmpeg 就转 mp4"""
    abort = threading.Event()
    stop = _AnyStop(stop_event, abort)
    text = _fetch_text(url, stop)
    if not text:
        return False

    text, media_url = _select_variant(text, url, stop)
    if not text:
        return False
    init, segments = _parse_media_playlist(text, media_url)
    if not segments:
        return False

    tmpdir = tempfile.mkdtemp(prefix='pcdl_hls_')
    ts_path = os.path.join(tmpdir, 'all.ts')

    all_parts = ([init] if init else []) + segments
    total_size = 0
    if all(p.get('range') for p in all_parts):
        total_size = sum(p['range'][1] for p in all_parts)

    t0 = time.monotonic()
    state = {'last_t': t0, 'last_b': 0, 'speed': 0.0}

    def _current_bytes():
        # 只读各分片已落盘大小，不碰 worker 写回调
        got = 0
        try:
            with os.scandir(tmpdir) as entries:
                for entry in entries:
                    if entry.name.endswith('.part'):
                        try:
                            got += entry.stat().st_size
                        except OSError:
                            pass
        except OSError:
            pass
        return got

    def _sample_progress(final=False):
        now = time.monotonic()
        got = _current_bytes()
        dt = now - state['last_t']
        if final and now > t0:
            state['speed'] = got / (now - t0)
        elif dt >= 0.2:
            if got < state['last_b']:
                inst = 0.0          # 重试截断临时分片时不要显示负速率
            else:
                inst = (got - state['last_b']) / dt if dt > 0 else 0
            state['speed'] = inst if state['speed'] == 0 else 0.3 * inst + 0.7 * state['speed']
            state['last_t'], state['last_b'] = now, got
        if state['speed'] == 0 and got > 0 and now > t0:
            state['speed'] = got / (now - t0)
        if total_size > 0:
            size_txt = '%s/%s' % (format_size(got).replace(' ', ''),
                                  format_size(total_size).replace(' ', ''))
        elif final:
            size_txt = '%s/%s' % (format_size(got).replace(' ', ''),
                                  format_size(got).replace(' ', ''))
        else:
            size_txt = format_size(got).replace(' ', '')
        return 'HLS %d/%d  %s %s' % (done_box[0], len(segments), size_txt,
                                     format_speed(state['speed']))

    def fetch_part(args):
        index, part = args
        if stop.is_set():
            return None
        path = os.path.join(tmpdir, '%06d.part' % index)
        attempts = max(1, int(getattr(config, 'MAX_RETRIES', 3)))
        for attempt in range(attempts):
            if stop.is_set():
                return None
            curl = curl_session.new_curl(with_progress=True)
            try:
                curl.setopt(pycurl.URL, part['url'])
                curl.setopt(pycurl.XFERINFOFUNCTION, _hls_guard(stop))
                rng = part.get('range')
                if rng:
                    start, length = rng
                    curl.setopt(pycurl.RANGE, '%d-%d' % (start, start + length - 1))
                curl_session.prepare(curl, part['url'])
                with open(path, 'wb') as f:
                    curl.setopt(pycurl.WRITEDATA, f)
                    curl_session.drive(curl, stop)
                if stop.is_set():
                    return None
                code = curl.getinfo(pycurl.RESPONSE_CODE)
                try:
                    cl_opt = getattr(pycurl, 'CONTENT_LENGTH_DOWNLOAD_T', pycurl.CONTENT_LENGTH_DOWNLOAD)
                    response_len = int(curl.getinfo(cl_opt) or 0)
                except Exception:
                    response_len = 0
                size = os.path.getsize(path) if os.path.exists(path) else 0
                if rng and code != 206:
                    # 服务器忽略 Range 会回 200 整文件，不能当作分片
                    pass
                elif 200 <= code < 300 and size > 0:
                    expected = length if rng else response_len
                    if expected <= 0 or size == expected:
                        return path
                    # 被 stall_guard 中止/连接断开时 drive() 不抛错：短片段必须重试，不能当成功
            except pycurl.error:
                pass
            finally:
                curl.close()
            if stop.is_set():
                return None
            if attempt < attempts - 1:
                delay = getattr(config, 'RETRY_DELAY', 1) * (2 ** attempt)
                for _ in range(max(1, int(delay * 10))):
                    if stop.is_set():
                        return None
                    time.sleep(0.1)
        return None

    tasks = []
    if init:
        tasks.append((-1, init))
    for i, seg in enumerate(segments):
        tasks.append((i, seg))

    workers = max(1, min(8, getattr(config, 'CONCURRENT', 8)))
    pool = ThreadPoolExecutor(max_workers=workers)
    futures = {pool.submit(fetch_part, task): task[0] for task in tasks}
    results = {}
    done_box = [0]
    from utils.console import LineObserver
    observer = LineObserver(_sample_progress, interval=0.2).start()
    try:
        try:
            pending = set(futures)
            while pending:
                finished, pending = wait(pending, timeout=0.2,
                                         return_when=FIRST_COMPLETED)
                for fut in finished:
                    idx = futures[fut]
                    results[idx] = fut.result()
                    if idx >= 0 and results[idx]:
                        done_box[0] += 1
        except KeyboardInterrupt:
            abort.set()
            pool.shutdown(wait=False, cancel_futures=True)
            raise
        pool.shutdown(wait=True)
        # 首轮有分片失败时串行补一轮（每个分片在 fetch_part 内已有 MAX_RETRIES 次重试）；
        # 大文件/长连接上偶发停顿或短包不应该让整单 564MB 白下。
        failed_tasks = [task for task in tasks if not results.get(task[0])]
        for task in failed_tasks:
            if abort.is_set():
                break
            res = fetch_part(task)
            if res:
                results[task[0]] = res
                if task[0] >= 0:
                    done_box[0] += 1
    finally:
        observer.stop()

    ok_count = sum(1 for v in results.values() if v)
    if ok_count != len(tasks):
        shutil.rmtree(tmpdir, ignore_errors=True)
        return False

    ordered = []
    if init:
        ordered.append(results[-1])
    ordered.extend(results[i] for i in range(len(segments)))

    with open(ts_path, 'wb') as out:
        for path in ordered:
            with open(path, 'rb') as f:
                shutil.copyfileobj(f, out, 1024 * 1024)

    ffmpeg = shutil.which('ffmpeg')
    target.parent.mkdir(parents=True, exist_ok=True)
    if ffmpeg:
        result = subprocess.run(
            [ffmpeg, '-y', '-loglevel', 'error', '-i', ts_path, '-c', 'copy', str(target)],
            capture_output=True)
        if result.returncode == 0 and target.exists():
            shutil.rmtree(tmpdir, ignore_errors=True)
            return True
    # 没有 ffmpeg 或转封装失败：fMP4 直接留 .mp4；普通 TS 留 .ts
    if init:
        shutil.move(ts_path, target)
    else:
        shutil.move(ts_path, target.with_suffix('.ts'))
    shutil.rmtree(tmpdir, ignore_errors=True)
    return True


def download_media(url: str, output_dir: str, filename: str = None, stop_event=None,
                   info: dict = None, resume: bool = True) -> bool:
    """智能下载：自动识别直链视频 / HLS，返回是否成功"""
    if stop_event is None:
        stop_event = threading.Event()
    if info is None:
        info = sniff(url)
    if info.get('challenge'):
        from transport import cf_clearance
        if cf_clearance.ensure_clearance(url):
            info = sniff(url)
    if info['kind'] == 'hls':
        target = _target_path(info, output_dir, filename)
        if target.suffix.lower() != '.mp4':
            target = target.with_suffix('.mp4')
        return _download_hls(info['final_url'], target, stop_event)
    if info['kind'] != 'video':
        return False
    target = _target_path(info, output_dir, filename)
    if _download_http(info, target, stop_event, resume=resume):
        return True
    return False
