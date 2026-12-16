# batch/blocks.py - 批量的内存缺块表（16KiB 块）与写入器
#
# 批量轴“无情且极速”：文件小、单次只活 STALL_TIMEOUT；超时不丢已拿到的块。
# 运行期间只在内存记“哪些块已齐”，丢块换排队，下次只补缺块（Range）。
# 不落 .pcdl / 不建 .db：跨进程续传才需要持久化，不在批量热路径上。
from pathlib import Path

from utils.file_handler import FileHandler
from utils.url_utils import named_path

BLOCK = 16384


class BlockMap:
    """一个文件的内存块表：total 已知时按 16KiB 分块记完成位。"""

    __slots__ = ('total', 'bits', 'cursor', 'prefix')

    def __init__(self, initial_prefix: int = 0):
        self.total = 0
        self.bits = bytearray()
        self.cursor = 0
        self.prefix = initial_prefix if initial_prefix > 0 else 0

    def set_total(self, total: int) -> bool:
        """设置总长；首次设置时把已有前缀（已对齐的旧残片）记成已完成块。
        总长变了（远端内容换了）则清空重来，返回 True 让调用方把 offset 归零。"""
        if total <= 0:
            return False
        if self.total == total:
            return False
        changed = bool(self.total)
        self.total = total
        self.bits = bytearray((total + BLOCK - 1) // BLOCK)
        self.cursor = 0
        if self.prefix and not changed:
            self._mark_upto(self.prefix)
            self.prefix = 0
        return changed

    def restart(self) -> None:
        """服务器忽略 Range 回 200 时：从 0 重新记块（总长保留）。"""
        self.cursor = 0
        if self.bits:
            self.bits = bytearray(len(self.bits))
        self.prefix = 0

    def _mark_upto(self, pos: int) -> None:
        if not self.total:
            return
        pos = min(pos, self.total)
        n = len(self.bits)
        while self.cursor < n:
            end = min((self.cursor + 1) * BLOCK, self.total)
            if pos < end:
                break
            self.bits[self.cursor] = 1
            self.cursor += 1

    def mark_upto(self, pos: int) -> None:
        self._mark_upto(pos)

    def first_missing(self):
        """第一个缺块起点；全齐返回 total；总长未知返回 None。"""
        if not self.total:
            return None
        if self.cursor >= len(self.bits):
            return self.total
        return self.cursor * BLOCK

    def complete(self) -> bool:
        return bool(self.total) and self.cursor >= len(self.bits)


class BatchWriter:
    """批量写回调：延迟到第一个字节才建文件；保留已完成块，断点从块边界续写。

    行为：
      - 200（含服务器忽略 Range）：清空块表，从 0 覆盖写；
      - 206 / 续写：截到 offset（块边界）后从那里写，前面已收块不动；
      - 每写一段就推进内存块表，只有完整覆盖的 16KiB 块才算完成。
    """

    __slots__ = ('base', 'owner', 'offset', 'blockmap', 'fp', 'pos')

    def __init__(self, base, owner, offset, blockmap):
        self.base = Path(base)
        self.owner = owner
        self.offset = int(offset or 0)
        self.blockmap = blockmap
        self.fp = None
        self.pos = 0

    def _open(self):
        target = named_path(self.base, getattr(self.owner, 'disposition', None),
                            getattr(self.owner, 'ctype', None))
        if target != self.base:
            FileHandler.ensure_directory(target)
            self.owner.path = target
            self.owner.final = target
        target = Path(target)
        FileHandler.ensure_directory(target)
        status = int(self.owner.headers.get(':status') or 0)
        if status == 200:
            # 服务器不认 Range，回了整份文件：旧残片不可再用，从 0 覆盖
            self.blockmap.restart()
            self.owner.offset = 0
            start = 0
            self.fp = open(target, 'wb', buffering=1024 * 1024)
        else:
            start = self.offset
            if start > 0 and target.exists():
                self.fp = open(target, 'r+b', buffering=1024 * 1024)
                self.fp.truncate(start)
                self.fp.seek(start)
            else:
                self.fp = open(target, 'wb', buffering=1024 * 1024)
                if start > 0:
                    self.fp.truncate(start)
                    self.fp.seek(start)
        self.pos = start
        return self.fp

    def write(self, data):
        fp = self.fp or self._open()
        n = fp.write(data)
        if n:
            self.pos += n
            self.blockmap.mark_upto(self.pos)
        return n

    def close(self):
        if self.fp is not None:
            self.fp.close()
            self.fp = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()