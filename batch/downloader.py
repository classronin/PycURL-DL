# core/batch_downloader.py - 批量下载入口
# 真正的传输在 core/multi.py：单线程 CurlMulti 事件驱动（libcurl multi 接口），
# 一个 URL 一条 easy handle，同一个 multi 句柄内并发，这正是 libcurl 批量场景的特色接口；
# 判定与落名复用 core/download.py（judge / _finish），单文件与批量共用同一条规则。
import threading

from batch.engine import download_many
from utils.console import report

_stop_flag = None


def set_stop_flag(flag) -> None:
    global _stop_flag
    _stop_flag = flag


def run_batch_downloads(urls, output_dir, concurrent=None) -> None:
    """批量下载：并行度 = -c / config.CONCURRENT，只影响同时 in-flight 的句柄数"""
    if not urls:
        return

    if len(urls) > 500:
        print('Downloading %d files.' % len(urls))
        if input('Continue? (y/n): ').strip().lower() != 'y':
            return

    stop = _stop_flag if _stop_flag is not None else threading.Event()
    ok, failed, skipped, elapsed = download_many(urls, output_dir, concurrent, stop)
    report(ok > 0 or skipped > 0, elapsed, failed=failed)
