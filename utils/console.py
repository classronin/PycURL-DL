# utils/console.py - 终端着色（Windows 需先开启 VT 处理）
import os
import sys
import threading
import time

from utils.fmt import format_elapsed, format_size, format_speed

_checked = None
_io_lock = threading.RLock()


def ansi_ok() -> bool:
    global _checked
    if _checked is not None:
        return _checked
    if os.environ.get('NO_COLOR') is not None:
        _checked = False
        return False
    stream = sys.stderr
    if not getattr(stream, 'isatty', lambda: False)():
        _checked = False
        return False
    if os.name == 'nt':
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            for handle_id in (-11, -12):   # STD_OUTPUT_HANDLE / STD_ERROR_HANDLE
                handle = kernel32.GetStdHandle(handle_id)
                mode = ctypes.c_uint32()
                if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                    kernel32.SetConsoleMode(handle, mode.value | 0x0004)
        except Exception:
            pass
    _checked = True
    return True


def paint(text: str, code: str) -> str:
    return '\x1b[%sm%s\x1b[0m' % (code, text) if ansi_ok() else text


def green(text: str) -> str:
    return paint(text, '92')


def red(text: str) -> str:
    return paint(text, '91')


def yellow(text: str) -> str:
    return paint(text, '93')


def orange(text: str) -> str:
    return paint(text, '38;5;208')


def cyan(text: str) -> str:
    return paint(text, '96')


class ProgressLine:
    """单文件进度行：唯一写入者，固定宽度补空格，避免残留字符拼出第二个百分比"""

    def __init__(self, interval: float = 0.1, smooth: float = 0.3):
        self._interval = interval
        self._smooth = smooth
        self._shown = 0
        self._t = time.time()
        self._bytes = 0
        self._wrote = 0.0
        self._total = 0
        self.speed = 0.0

    def update(self, done: int, total: int) -> None:
        if done <= 0:
            return                      # 一个字节都没到（404 / 挑战页）不画，免得干扰错误信息
        if total > 0:
            self._total = total
        now = time.time()
        dt = now - self._t
        if dt >= 0.2:
            instant = (done - self._bytes) / dt
            self.speed = instant if not self.speed else self._smooth * instant + (1 - self._smooth) * self.speed
            self._t, self._bytes = now, done
        if now - self._wrote < self._interval:
            return
        self._wrote = now

        done_str = format_size(done).replace(' ', '')
        if total > 0:
            pct = min(100.0, done * 100.0 / total)
            text = '%s/%s  %.1f%% %s' % (done_str, format_size(total).replace(' ', ''),
                                         pct, format_speed(self.speed))
        else:
            text = '%s %s' % (done_str, format_speed(self.speed))
        pad = max(0, self._shown - len(text))
        with _io_lock:
            sys.stderr.write('\r' + text + ' ' * pad)
            sys.stderr.flush()
        self._shown = len(text)

    def final(self, done: int, total: int = 0) -> None:
        """收尾强制补一帧：XFERINFO 在最后一个字节落地后就不再回调（文档：低速时约每秒一次），
        屏幕会停在最后一个回调的帧上，于是出现 88.8% 就 Done。这里绕过节流再画一次满帧。"""
        if total:
            self._total = total
        if done <= 0:
            return
        self._wrote = 0.0
        self.update(done, self._total)

    def clear(self) -> None:
        if self._shown:
            with _io_lock:
                sys.stderr.write('\r' + ' ' * self._shown + '\r')
                sys.stderr.flush()
            self._shown = 0

    def finish(self) -> None:
        if self._shown:
            with _io_lock:
                sys.stderr.write('\n')
                sys.stderr.flush()
            self._shown = 0


class ProgressObserver:
    """旁路观察线程：下载主线程只在初始化调用 start()，热路径零接触。
    tick 在观察线程里读共享事实（bitfield/文件大小）并调用 ProgressLine.update；
    final 在退出前补最后一帧。stop() 会 join，保证之后主线程输出不与进度行交错。
    """

    def __init__(self, tick, final=None, interval: float = 0.1):
        self._tick = tick
        self._final = final
        self._interval = max(0.02, float(interval))
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._run, name='progress-observer', daemon=True)
        self._thread.start()
        return self

    def _run(self):
        while not self._stop.wait(self._interval):
            try:
                self._tick()
            except Exception:
                pass
        try:
            (self._final or self._tick)()
        except Exception:
            pass

    def stop(self, timeout: float = 1.0):
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        self._thread = None


class LineObserver:
    """旁路线程：间隔调用 sample(final) 得到整行文本并负责 stderr 输出。
    调用方主循环/回调里不出现任何进度计算或终端写入。
    """

    def __init__(self, sample, interval: float = 0.1):
        self._sample = sample
        self._interval = max(0.02, float(interval))
        self._stop = threading.Event()
        self._thread = None
        self._shown = 0

    def start(self):
        self._thread = threading.Thread(target=self._run, name='line-observer', daemon=True)
        self._thread.start()
        return self

    def _emit(self, final=False):
        try:
            text = self._sample(final)
        except Exception:
            return
        if not text:
            return
        pad = max(0, self._shown - len(text))
        with _io_lock:
            sys.stderr.write('\r' + text + ' ' * pad)
            sys.stderr.flush()
        self._shown = len(text)

    def _run(self):
        while not self._stop.wait(self._interval):
            self._emit(False)
        self._emit(True)
        if self._shown:
            with _io_lock:
                sys.stderr.write('\n')
                sys.stderr.flush()
            self._shown = 0

    def stop(self, timeout: float = 1.0):
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        self._thread = None


def paint_path(path: str) -> str:
    """路径只给文件名上青色，目录部分保持默认白色"""
    cut = max(path.rfind('\\'), path.rfind('/'))
    if cut < 0:
        return cyan(path)
    return path[:cut + 1] + cyan(path[cut + 1:])


def report(ok: bool, seconds: float, failed: int = 0, path: str = '') -> None:
    """统一的结束行：
    Done in 7.616s（绿，全部成功）/ Done in 112.969s (1 failed)（黄，部分成功）/ Failed in 7.616s（红，全失败）
    成功且给了 path 时下一行输出文件绝对路径。
    """
    if ok and failed:
        label, tail = yellow('Done'), ' (%d failed)' % failed
    elif ok:
        label, tail = green('Done'), ''
    else:
        label, tail = red('Failed'), ''
    if ok and not failed and path:
        with _io_lock:
            sys.stderr.write('%s\n' % paint_path(path))
    with _io_lock:
        sys.stderr.write('%s in %s%s\n' % (label, format_elapsed(seconds), tail))
        sys.stderr.flush()


def report_skip(path: str, seconds: float) -> None:
    """文件已存在：橙色 SKIP + 用时 + 文件绝对路径"""
    with _io_lock:
        sys.stderr.write('%s\n[%s] %s\n' % (paint_path(path), orange('SKIP'), format_elapsed(seconds)))
        sys.stderr.flush()