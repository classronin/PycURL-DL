# delivery.py - 本地路径、成品判定、原子收尾（不依赖下载引擎）
import os
import re
import threading
from pathlib import Path
from urllib.parse import unquote

import config
import naming
from result import Result
from transport.probe import remote_size
from utils import manifest
from utils.file_handler import FileHandler


def resolve_paths(url: str, output_dir: str, filename: str = None):
    """返回 (final, path)：内容直接写目标文件；进度标记是同目录 `<name>.pcdl`"""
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


def unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def already_have(final: Path, path: Path, url: str, fast: bool = False) -> bool:
    """成品在本地且可信就返回 True；没下完（有 .pcdl）就返回 False 让上层续传

    fast=True（批量轴）：只做本地容器标记检查，不算 sha256、不读账本、不发网络请求。
    """
    if not final.exists():
        return False
    if state_path(final).exists():
        return False
    if fast:
        state = FileHandler.is_complete(final)
        if state is False:
            unlink(final)
            return False
        return True
    size = FileHandler.get_file_size(final)
    parent = final.parent

    if manifest.matches(parent, final.name, size):
        return True
    if manifest.has_entry(parent, final.name):
        unlink(final)
        manifest.forget(parent, final.name)
        return False

    state = FileHandler.is_complete(final)
    if state is True:
        manifest.record(parent, final.name, size, verified=False)
        return True
    if state is False:
        unlink(final)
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

    try:
        os.replace(final, path)
    except OSError:
        pass
    return False


def filename_from_disposition(value: str):
    """Content-Disposition 里的真名：RFC 6266 / 5987 的 filename* 优先"""
    match = re.search(r"filename\*\s*=\s*(?:UTF-8'')?([^;]+)", value, re.I)
    if match:
        name = match.group(1).strip().strip('"')
        try:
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


def finish(path: Path, final: Path, disposition: str, url: str, ctype: str = None,
           record_manifest: bool = True) -> Result:
    """收尾：删进度标记 + 改名（服务器真名 > 按类型补后缀）+ 记 manifest"""
    if os.path.abspath(str(path)) != os.path.abspath(str(final)):
        try:
            os.replace(path, final)
        except OSError as exc:
            return Result(False, 'rename failed: %s' % exc, False)
    unlink(state_path(path))
    unlink(state_path(final))
    if disposition and disposition != final.name:
        target = final.with_name(disposition)
        try:
            os.replace(final, target)
            final = target
        except OSError:
            pass
    if not final.suffix:
        target = naming.ensure_suffix(final, ctype or '')
        if target != final:
            try:
                os.replace(final, target)
                final = target
            except OSError:
                pass
    if record_manifest:
        manifest.record(final.parent, final.name, FileHandler.get_file_size(final))
    return Result(True, '', False, str(final))


def target_for(final: Path, disposition: str = None, ctype: str = None) -> Path:
    """下载开始前就能确定的最终路径：服务器真名 > URL 名；无后缀按 Content-Type 补"""
    final = Path(final)
    name = Path(str(disposition)).name if disposition else final.name
    name = FileHandler.sanitize_filename(name)
    if not Path(name).suffix:
        ext = naming.suffix_for_ctype(ctype or '')
        if ext:
            name = name + ext
    return final.with_name(name)


_CLAIM_LOCK = threading.Lock()
_CLAIMS = set()


def _claim_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def claim_target(desired: Path):
    """在写第一个字节前占住目标文件名：仅本进程内存 set 占位，不落任何锁文件。

    同进程内已被占用则自动改用 <name>-2.ext / <name>-3.ext ...
    返回 (目标路径, 占位 token)；结束时必须 release_claim()。
    跨进程不互斥（不落 `.claim`），进程退出占位自动消失。
    """
    desired = Path(desired)
    FileHandler.ensure_directory(desired)
    with _CLAIM_LOCK:
        index = 1
        while True:
            if index == 1:
                candidate = desired
            else:
                suffix = desired.suffix
                stem = desired.stem if suffix else desired.name
                candidate = desired.with_name('%s-%d%s' % (stem, index, suffix))
            key = _claim_key(candidate)
            if key in _CLAIMS:
                index += 1
                continue
            _CLAIMS.add(key)
            return candidate, key


def release_claim(token) -> None:
    if token is not None:
        with _CLAIM_LOCK:
            _CLAIMS.discard(token)

# 兼容旧名字（外部/实验脚本还在用带下划线的符号）
_already_have = already_have
_finish = finish
_unlink = unlink
_filename_from_disposition = filename_from_disposition