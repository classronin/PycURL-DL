# fetch/download.py - 单文件下载协调层：探测 → 分段引擎 → 单连接回落 → 收尾
import sys
import time
from urllib.parse import urlparse

import pycurl

import config
from delivery import (already_have, claim_target, filename_from_disposition, finish,
                      release_claim, resolve_paths, target_for, unlink)
from fetch.transfer import LazyWriter, Transfer, fail_reason, judge
from result import Result
from sources import apply as apply_source_rules
from transport import curl_session
from transport.probe import probe_candidates, remote_probe_info
from utils.file_handler import FileHandler
from utils.url_utils import to_ascii


def fetch(url: str, output_dir: str, filename: str = None, resume: bool = True,
          progress=None, stop=None, attempts: int = None, candidates=None) -> Result:
    """下载一个 URL 到 output_dir。progress 需要 .update(done, total) 与 .finish()

    candidates: 同一资源的候选地址（镜像/直连），按优先级排列。
    """
    apply_source_rules(url)
    final, path = resolve_paths(url, output_dir, filename)

    # URL 最后一段无后缀（如 /download）：先探一次响应头定真名/类型，再决定目标路径
    pre_probed = None
    if not final.suffix:
        status, total, eff, headers = remote_probe_info(url)
        if status in (200, 206, 416) and headers:
            disp = filename_from_disposition(headers.get('content-disposition', ''))
            final = target_for(final, disp, headers.get('content-type', ''))
            path = final
            if status in (200, 206):
                pre_probed = [(url, status, total, eff, headers)]

    if getattr(config, 'OVERWRITE', False):
        unlink(final)
        unlink(path)

    if already_have(final, path, url):
        return Result(True, '', True, str(final))

    # 换一身浏览器握手先试一趟；不成立就原路继续，盘上字节不动
    if getattr(config, 'IMPERSONATE', ''):
        from transport import impersonate_fetch
        outcome = impersonate_fetch.try_download(url, path, progress=progress, stop=stop)
        if outcome is not None:
            kind, disposition = outcome[0], outcome[1]
            written = outcome[2] if len(outcome) > 2 else path
            if kind == 'aborted':
                return Result(False, 'aborted', False)
            return finish(written, written,
                          filename_from_disposition(disposition) if disposition else None, url)

    # 候选地址>1（GitHub/HF/Blender 镜像队列）先并发探测，每个 5 秒预算。
    # 全灭不能直接判死：交给下面单连接顺序路径按原 CONNECT_TIMEOUT/重试继续试。
    cands = list(dict.fromkeys(u for u in (candidates or [url]) if u))
    probed = pre_probed if (pre_probed and len(cands) == 1) else None
    if len(cands) > 1:
        scanned = probe_candidates(cands, timeout=5.0)
        alive = [p for p in scanned if p[1] in (200, 206)]
        if alive:
            probed = scanned
            cands = [p[0] for p in alive]
        else:
            probed = []      # 哨兵：已探测但全灭，try_segment 不再空等一轮 5 秒

    # 单文件轴只有一套引擎：engine.segmented（常驻 slot + StealWork + Hedge + HealthCheck
    # + 16KiB bitfield）。有 .pcdl 续传 / 从零且支持 Range 才接，否则返回 None 回落单连接。
    if getattr(config, 'ENABLE_SEGMENT_DOWNLOAD', True):
        from engine import segmented
        seg_result = segmented.try_segment(url, final, path, progress=progress, stop=stop,
                                           candidates=cands, probed=probed)
        if seg_result is not None:
            return seg_result

    last = Result(False, 'all candidates failed', False)
    for cand in cands:
        last = _fetch_single(cand, final, path, resume, progress, stop, attempts)
        if last.ok:
            return last
        if stop is not None and stop.is_set():
            return last
    return last


def _fetch_single(url: str, final, path, resume: bool, progress, stop, attempts: int = None) -> Result:
    """单连接顺序下载（同一 easy handle 续传重试），fetch() 的回落路径"""
    offset = FileHandler.get_file_size(path) if path.exists() else 0
    if not resume and path.exists():
        unlink(path)
        offset = 0

    host = (urlparse(url).hostname or url)
    max_attempts = attempts if attempts and attempts > 0 else max(1, int(config.MAX_RETRIES))
    retry_delay = getattr(config, 'RETRY_DELAY', 1)

    from transport.probe import total_from_headers

    curl = curl_session.new_curl(with_progress=False)
    t = Transfer(url, final, path, offset, max_attempts)

    claim = {'path': None}
    writer = [None]
    observer = None

    def _sample_progress(final=False):
        try:
            p = t.path
            done = p.stat().st_size if p.exists() else 0
            status = int(t.headers.get(':status') or 0)
            total = total_from_headers(dict(t.headers), status, t.offset)
        except Exception:
            return
        if progress is None:
            return
        if final and hasattr(progress, 'final'):
            progress.final(done, total)
        else:
            progress.update(done, total)

    if progress is not None:
        from utils.console import ProgressObserver
        observer = ProgressObserver(_sample_progress, final=lambda: _sample_progress(True)).start()

    def _stop_observer():
        nonlocal observer
        if observer is not None:
            observer.stop()
            observer = None

    def on_header(line):
        nonlocal path
        text = line.decode('iso-8859-1', errors='ignore').strip()
        if text[:5] == 'HTTP/':
            parts = text.split()
            t.headers.clear()
            t.disposition = None
            t.ctype = ''
            if len(parts) >= 2 and parts[1].isdigit():
                t.headers[':status'] = parts[1]
        elif ':' in text:
            key, value = text.split(':', 1)
            key = key.strip().lower()
            t.headers[key] = value.strip()
            if key == 'content-disposition':
                t.disposition = filename_from_disposition(value)
            elif key == 'content-type':
                t.ctype = value.lower()
        elif text == '':
            status = int(t.headers.get(':status') or 0)
            if claim['path'] is None and 200 <= status < 300:
                # 头已到、正文还没写：此刻先把最终文件名原子占住
                desired = target_for(t.final, t.disposition, t.ctype)
                target, lock = claim_target(desired)
                claim['path'] = lock
                t.final = target
                t.path = target
                path = target
                t.disposition = None    # 已经落到 target，不再让 LazyWriter/finish 改回未避让的名字
                w = writer[0]
                if w is not None:
                    w.base = target
                    w.owner = t
                    w.offset = t.offset
        return len(line)

    guard_holder = {}

    def on_progress(total, done, utotal, uploaded):
        # 只做控制（stop / 停滞判死）；显示由旁路观察线程读盘大小，不在这里算
        if stop is not None and stop.is_set():
            return 1
        guard = guard_holder.get('guard')
        return guard(total, done, utotal, uploaded) if guard else 0

    try:
        while t.attempts_left > 0:
            if stop is not None and stop.is_set():
                return Result(False, 'aborted', False)

            t.headers.clear()
            guard_holder['guard'] = curl_session.stall_guard(config.STALL_TIMEOUT)
            try:
                curl.setopt(pycurl.URL, to_ascii(url))
                curl.setopt(pycurl.RESUME_FROM, t.offset)
                curl.setopt(pycurl.XFERINFOFUNCTION, on_progress)
                curl_session.prepare(curl, url, on_header=on_header)
                w = LazyWriter(path, t, t.offset)
                writer[0] = w

                def on_body(data, w=w):
                    # 3xx 的正文不是文件内容；只按当前跳的状态码决定写不写
                    if 300 <= int(t.headers.get(':status') or 0) < 400:
                        return len(data)
                    w.write(data)
                    return len(data)

                curl.setopt(pycurl.WRITEFUNCTION, on_body)
                try:
                    curl_session.drive(curl, stop)
                finally:
                    w.close()
                    writer[0] = None
            except pycurl.error as exc:
                code = exc.args[0] if exc.args else 0
                t.last_reason = 'curl %s %s' % (code, exc.args[1] if len(exc.args) > 1 else '')
                if stop is not None and stop.is_set():
                    return Result(False, 'aborted', False)
                before = t.offset
                t.offset = FileHandler.get_file_size(path) if path.exists() else 0
                if t.offset > before:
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
                _stop_observer()
                return finish(t.path, t.final, t.disposition, url, ctype=t.ctype)
            if action == 'retry_clearance':
                from transport import cf_clearance
                if cf_clearance.ensure_clearance(url, quiet=True):
                    unlink(t.path)
                    t.offset = 0
                    continue
                t.last_reason = 'Cloudflare challenge on %s, no clearance in Firefox' % host
                return Result(False, fail_reason(t), False)
            if action == 'retry':
                if t.attempts_left > 0:
                    time.sleep(retry_delay * (2 ** (max_attempts - t.attempts_left - 1)))
                continue
            return Result(False, fail_reason(t), False)
    finally:
        _stop_observer()
        release_claim(claim['path'])
        curl.close()

    return Result(False, fail_reason(t), False)


def download_file(url: str, output_dir: str, filename: str = None, resume: bool = True,
                  stop=None) -> Result:
    """CLI 的无模式单文件入口：镜像候选 + 进度行 + fetch"""
    from mirror import candidates as mirror_candidates
    from utils.console import ProgressLine

    cands = mirror_candidates(url)
    bar = ProgressLine()
    result = Result(False, '', False)
    try:
        result = fetch(url, output_dir, filename=filename, resume=resume,
                       progress=bar, stop=stop, candidates=cands)
    finally:
        bar.finish()
    if not result.ok and result.reason:
        print('Failed: %s' % result.reason, file=sys.stderr)
    return result