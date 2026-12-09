# utils/manifest.py - 校验和账本
# 格式就是 coreutils 的 SHA256SUMS（`<64位小写hex><空格><空格或*><文件名>`），
# 依据 coreutils src/cksum.c 的行输出顺序与 doc/coreutils.texi 的 --check 语义。
# 文件存在 %LOCALAPPDATA%\PycURL-DL\ledger\<路径哈希>\ 下，不放进下载目录，避免污染视觉。
#
# 作用只有一个：判断本地成品有没有被动过（剪走中间一段、同长度改写字节都能抓出来）。
# 没有记录的历史文件才退回容器标记 + 远端长度，那是粗判。
import hashlib
import os
import threading
from pathlib import Path

SUMS_NAME = 'SHA256SUMS'
_locks = {}
_locks_guard = threading.Lock()


def _lock_for(directory: Path) -> threading.Lock:
    key = str(directory).lower()
    with _locks_guard:
        lock = _locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _locks[key] = lock
        return lock


def _ledger_dir(directory: Path) -> Path:
    root = Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'PycURL-DL' / 'ledger'
    key = hashlib.sha1(str(Path(directory).resolve()).lower().encode('utf-8')).hexdigest()[:16]
    return root / key


def _sums_path(directory: Path) -> Path:
    return _ledger_dir(directory) / SUMS_NAME


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _escape(name: str) -> str:
    """coreutils 的转义：反斜杠写 \\\\、换行写 \\n，否则 --check 会串行"""
    return name.replace('\\', '\\\\').replace('\n', '\\n')


def _unescape(name: str) -> str:
    out = []
    i = 0
    while i < len(name):
        if name[i] == '\\' and i + 1 < len(name):
            out.append('\n' if name[i + 1] == 'n' else name[i + 1])
            i += 2
        else:
            out.append(name[i])
            i += 1
    return ''.join(out)


def load(directory: Path) -> dict:
    """{文件名: sha256}；文本标记（两个空格）与二进制标记（*）都认"""
    result = {}
    try:
        with open(_sums_path(directory), 'r', encoding='utf-8', errors='replace') as f:
            for line in f:
                line = line.rstrip('\r\n')
                if len(line) < 67 or line[64] not in ' *':
                    continue
                digest, name = line[:64], line[66:]
                if name and all(c in '0123456789abcdefABCDEF' for c in digest):
                    result[_unescape(name)] = digest.lower()
    except OSError:
        return {}
    return result


def _write(directory: Path, data: dict) -> None:
    path = _sums_path(directory)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + '.tmp')
        with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
            for name in sorted(data):
                f.write('%s  %s\n' % (data[name], _escape(name)))
        os.replace(tmp, path)
        if os.name == 'nt':
            try:
                import ctypes
                kernel32 = ctypes.windll.kernel32
                kernel32.SetFileAttributesW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
                kernel32.SetFileAttributesW(str(path), 0x02)
            except Exception:
                pass
    except OSError:
        pass


def record(directory: Path, name: str, size: int = 0, verified: bool = True) -> None:
    """登记一个成品的 sha256（size/verified 只用于兼容调用方，格式里不存）"""
    path = Path(directory) / name
    try:
        digest = sha256_of(path)
    except OSError:
        return
    with _lock_for(Path(directory)):
        data = load(Path(directory))
        data[name] = digest
        _write(Path(directory), data)


def forget(directory: Path, name: str) -> None:
    with _lock_for(Path(directory)):
        data = load(Path(directory))
        if data.pop(name, None) is not None:
            _write(Path(directory), data)


def has_entry(directory: Path, name: str) -> bool:
    return name in load(Path(directory))


def matches(directory: Path, name: str, size: int = 0) -> bool:
    """记录里的 sha256 与本地重算一致，才算这份文件没被动过"""
    entry = load(Path(directory)).get(name)
    if not entry:
        return False
    try:
        return sha256_of(Path(directory) / name) == entry
    except OSError:
        return False
