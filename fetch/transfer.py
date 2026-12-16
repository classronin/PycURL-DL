# fetch/transfer.py - 一次传输的状态与判定（fetch 与 batch 共用同一条规则）
import base64
import binascii
import hashlib
import os
import re
from pathlib import Path
from urllib.parse import urlparse

import config
from delivery import unlink
from transport.probe import total_from_headers
from utils.file_handler import FileHandler
from utils.url_utils import named_path

_HTML_OK_SUFFIX = ('.html', '.htm', '.txt', '.xml', '.json')
_CHALLENGE_MARK = ('cf-mitigated', 'challenge')


class LazyWriter:
    """写第一个字节时才建文件（响应头里的真名先到手）"""
    __slots__ = ('base', 'owner', 'offset', 'fp')

    def __init__(self, base, owner, offset=0):
        self.base = base
        self.owner = owner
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


def expected_digest(headers: dict):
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


def digest_matches(path: Path, headers: dict) -> bool:
    expected = expected_digest(headers)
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


class Transfer:
    """一次传输（一个 URL、一个 easy handle、一个目标文件）的状态"""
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
    """一次传输完成后判定下一步。返回 'done' / 'retry' / 'retry_clearance' / 'fail'"""
    status = t.status
    headers = t.headers
    offset = t.offset
    written = t.written
    total = total_from_headers(headers, status, offset)
    t.total = total

    if status == 403 and str(headers.get('cf-mitigated', '')).lower() == _CHALLENGE_MARK[1] \
            and not t.clearance_tried:
        t.clearance_tried = True
        t.attempts_left -= 1
        t.offset = 0
        return 'retry_clearance' if t.attempts_left >= 0 else 'fail'

    if status in (401, 403, 404, 410):
        if not offset:
            unlink(t.path)
        t.last_reason = 'HTTP %d' % status
        return 'fail'

    if 200 <= status < 300:
        if offset and status == 200:
            unlink(t.path)
            t.offset = 0
            t.attempts_left -= 1
            t.last_reason = 'server ignored Range'
            return 'retry' if t.attempts_left >= 0 else 'fail'

        suffix = t.final.suffix.lower()
        if 'text/html' in t.ctype and suffix not in _HTML_OK_SUFFIX:
            unlink(t.path)
            t.last_reason = 'looks like a web page, not a file (add -p to scrape it)'
            return 'fail'
        if 'mpegurl' in t.ctype or '/m3u' in t.ctype:
            unlink(t.path)
            t.last_reason = 'looks like an HLS playlist (add -m for the stream)'
            return 'fail'

        if written > 0 and (total <= 0 or written >= total):
            if written > total > 0:
                try:
                    os.truncate(t.path, total)
                except OSError:
                    pass
                written = total
            if not digest_matches(t.path, headers):
                unlink(t.path)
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
        if written:
            if total and written > total:
                try:
                    os.truncate(t.path, total)
                except OSError:
                    pass
            return 'done'
        unlink(t.path)
        t.offset = 0
        t.attempts_left -= 1
        t.last_reason = 'HTTP 416'
        return 'retry' if t.attempts_left >= 0 else 'fail'

    t.offset = written
    t.last_reason = 'HTTP %d' % status
    t.attempts_left -= 1
    return 'retry' if t.attempts_left >= 0 else 'fail'


def fail_reason(t: Transfer) -> str:
    """失败时要说清盘上还剩多少"""
    kept = FileHandler.get_file_size(t.path) if t.path.exists() else 0
    if kept <= 0:
        return t.last_reason
    total = t.total or 0
    if total:
        return '%s (kept %d/%d bytes, rerun to resume)' % (t.last_reason, kept, total)
    return '%s (kept %d bytes, rerun to resume)' % (t.last_reason, kept)


_fail_reason = fail_reason
_total_from_headers = total_from_headers