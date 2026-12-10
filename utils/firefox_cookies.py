# utils/firefox_cookies.py - 直接读本机 Firefox 的 cookies.sqlite
# Firefox 的 cookie 是明文存的（见 netwerk/cookie/CookiePersistentStorage.cpp：
#   BindUTF8StringByName("value", aCookie->Value())，value 原样入库，不做加密），
# 所以不需要 DPAPI/AES 解密，也不需要启动浏览器。
import os
import shutil
import sqlite3
import tempfile
from pathlib import Path

_SHARE_READ_WRITE_DELETE = 0x1 | 0x2 | 0x4


def _read_shared(path: str):
    """浏览器正开着时也能读：CreateFileW 带 FILE_SHARE_READ|WRITE|DELETE"""
    import ctypes
    import ctypes.wintypes as wt

    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.CreateFileW.restype = wt.HANDLE
    k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID,
                                wt.DWORD, wt.DWORD, wt.HANDLE]
    k32.ReadFile.argtypes = [wt.HANDLE, wt.LPVOID, wt.DWORD,
                             ctypes.POINTER(wt.DWORD), wt.LPVOID]
    k32.CloseHandle.argtypes = [wt.HANDLE]

    handle = k32.CreateFileW(path, 0x80000000, _SHARE_READ_WRITE_DELETE,
                             None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        return None
    try:
        chunks, buf, read = [], ctypes.create_string_buffer(1 << 20), wt.DWORD(0)
        while k32.ReadFile(handle, buf, len(buf), ctypes.byref(read), None) and read.value:
            chunks.append(buf.raw[:read.value])
        return b''.join(chunks)
    finally:
        k32.CloseHandle(handle)


def profile_dirs():
    """profiles.ini 里的 Path + 常见目录 + Scoop 便携配置"""
    candidates = []
    appdata = os.environ.get('APPDATA', '')
    ini = os.path.join(appdata, r'Mozilla\Firefox\profiles.ini')
    if os.path.exists(ini):
        section = {}
        for line in Path(ini).read_text(encoding='utf-8', errors='ignore').splitlines():
            line = line.strip()
            if line.startswith('['):
                section = {}
                continue
            if '=' in line:
                key, _, value = line.partition('=')
                section[key.strip()] = value.strip()
                if key.strip() == 'Path' and 'Path' in section:
                    path = section['Path']
                    base = os.path.dirname(ini)
                    candidates.append(path if os.path.isabs(path) else os.path.join(base, path))

    for root in (os.path.join(appdata, r'Mozilla\Firefox\Profiles'),
                 os.path.join(appdata, r'Mozilla\Firefox')):
        if os.path.isdir(root):
            candidates.extend(str(p) for p in Path(root).iterdir() if p.is_dir())

    candidates.append(r'E:\Scoop\persist\firefox\profile')

    seen, result = set(), []
    for path in candidates:
        key = os.path.normcase(os.path.normpath(path))
        if key in seen or not os.path.exists(os.path.join(path, 'cookies.sqlite')):
            continue
        seen.add(key)
        result.append(path)
    return result


def _snapshot_db(profile: str) -> str:
    """把 cookies.sqlite 和 -wal 复制到临时目录，避免直接锁住浏览器正在写的库"""
    src = os.path.join(profile, 'cookies.sqlite')
    tmpdir = tempfile.mkdtemp(prefix='ffck_')
    dst = os.path.join(tmpdir, 'cookies.sqlite')
    for suffix in ('', '-wal', '-shm'):
        path = src + suffix
        if not os.path.exists(path):
            continue
        data = _read_shared(path)
        if data is None:
            try:
                shutil.copy2(path, tmpdir + '\\x')  # 极少数情况下退回普通复制
                os.replace(tmpdir + '\\x', dst + suffix)
                continue
            except Exception:
                continue
        with open(dst + suffix, 'wb') as fh:
            fh.write(data)
    return dst


def _domain_matches(url_host: str, cookie_host: str) -> bool:
    base = (cookie_host or '').lstrip('.').lower()
    url_host = url_host.lower()
    return url_host == base or url_host.endswith('.' + base)


def cookies_for_host(url_host: str):
    """返回 {name: value}（含 HttpOnly 的 cf_clearance），取不到返回空字典"""
    import time
    now_ms = int(time.time() * 1000)
    for profile in profile_dirs():
        try:
            db = _snapshot_db(profile)
            con = sqlite3.connect(db)
            rows = con.execute(
                'select host, name, value, expiry from moz_cookies').fetchall()
            con.close()
        except Exception:
            continue
        picked = {}
        for host, name, value, expiry in rows:
            if not _domain_matches(url_host, host):
                continue
            if expiry and expiry < now_ms:
                continue
            picked[name] = value
        if picked:
            return picked, profile
    return {}, None


def user_agent(profile: str = None) -> str:
    """从 profile 的 compatibility.ini 取 Firefox 版本，拼出与它一致的 UA"""
    version = ''
    profiles = [profile] if profile else profile_dirs()
    for path in profiles:
        ini = os.path.join(path, 'compatibility.ini')
        if not os.path.exists(ini):
            continue
        for line in Path(ini).read_text(encoding='utf-8', errors='ignore').splitlines():
            if line.startswith('LastVersion='):
                # LastVersion 的形状是 "162.0_20261202184225/20261202184225"
                # （版本_构建号/构建号），UA 里只能出现 162.0。
                # 带着下划线和构建号去拼 UA，cf_clearance 就不再配对（实测 booru 403 -> 206）。
                version = line.split('=', 1)[1].strip().split('_')[0].split('/')[0]
                break
        if version:
            break
    if not version:
        return ''
    parts = version.split('.')
    rv = '.'.join(parts[:2]) if len(parts) >= 2 else parts[0]
    return ('Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:%s) '
            'Gecko/20100101 Firefox/%s' % (rv, rv))
