# batch_downloader.py - 批量下载模式（独立实现）
import os
import sys
import time
import threading
import queue
import pycurl
import certifi
from pathlib import Path
from typing import List
import config
from utils.file_handler import FileHandler


# 停止标志
_stop_flag = None
_thread_local = threading.local()


def set_stop_flag(flag):
    """设置停止标志"""
    global _stop_flag
    _stop_flag = flag


def get_remote_file_info(url: str) -> tuple:
    """
    通过HEAD请求获取远程文件信息（批量模式专用）

    参数:
        url: URL地址

    返回:
        tuple: (状态码, 文件大小)，失败返回(-1, -1)
    """
    curl = pycurl.Curl()
    try:
        curl.setopt(pycurl.URL, url)
        curl.setopt(pycurl.NOBODY, 1)  # HEAD请求
        curl.setopt(pycurl.HEADER, 0)  # 不打印响应头
        curl.setopt(pycurl.VERBOSE, 0)  # 不打印详细信息
        curl.setopt(pycurl.TIMEOUT, 10)
        curl.setopt(pycurl.CONNECTTIMEOUT, 5)
        curl.setopt(pycurl.FOLLOWLOCATION, 1)
        curl.setopt(pycurl.CAINFO, certifi.where())
        curl.setopt(pycurl.USERAGENT, config.USER_AGENT)

        # 创建一个哑巴缓冲区，吞噬所有输出
        header_buffer = []
        def dummy_header_function(header_line):
            header_buffer.append(header_line.decode('iso-8859-1', errors='ignore'))

        # 设置哑巴回调函数
        curl.setopt(pycurl.HEADERFUNCTION, dummy_header_function)

        # 执行请求
        curl.perform()
        status = curl.getinfo(pycurl.RESPONSE_CODE)

        # 从缓冲区中解析Content-Length
        if status == 200:
            headers_str = ''.join(header_buffer)
            for line in headers_str.splitlines():
                if line.lower().startswith('content-length:'):
                    try:
                        size = int(line.split(':', 1)[1].strip())
                        return (status, size)
                    except ValueError:
                        pass
            # 状态码是200但没有Content-Length，返回0大小
            return (status, 0)
        else:
            # 状态码不是200，返回状态码和-1大小
            return (status, -1)
    except Exception as e:
        pass
    finally:
        curl.close()
    return (-1, -1)


class BatchDownloadStats:
    """批量下载统计类，跟踪下载进度和统计信息"""

    def __init__(self, total_files: int):
        """
        初始化下载统计

        参数:
            total_files: 总文件数
        """
        self.total_files = total_files
        self.completed = 0
        self.failed = 0
        self.skipped = 0
        self.lock = threading.Lock()
        self.start_time = time.time()
        # 速度平滑相关
        self.last_files = 0
        self.last_time = time.time()
        self.smoothed_speed = 0.0

    def add_completed(self):
        """增加已完成文件计数"""
        with self.lock:
            self.completed += 1

    def add_failed(self):
        """增加失败文件计数"""
        with self.lock:
            self.failed += 1

    def add_skipped(self):
        """增加跳过文件计数"""
        with self.lock:
            self.skipped += 1

    def snapshot(self):
        """
        获取统计快照

        返回:
            tuple: (completed, failed, skipped, total_files, start_time, smoothed_speed)
        """
        with self.lock:
            # 计算平滑速度
            current_time = time.time()
            time_delta = current_time - self.last_time

            if time_delta > 0:
                files_delta = self.completed - self.last_files
                instant_speed = files_delta / time_delta

                # 使用指数移动平均进行平滑
                smoothing_factor = getattr(config, 'SPEED_SMOOTHING', 0.3)
                if self.smoothed_speed == 0:
                    self.smoothed_speed = instant_speed
                else:
                    self.smoothed_speed = (smoothing_factor * instant_speed +
                                          (1 - smoothing_factor) * self.smoothed_speed)

                self.last_files = self.completed
                self.last_time = current_time

            return (self.completed, self.failed, self.skipped,
                    self.total_files, self.start_time, self.smoothed_speed)


def format_speed(files_per_sec: float) -> str:
    """
    格式化下载速度（批量模式专用，显示文件/秒）

    参数:
        files_per_sec: 下载速度（文件/秒）

    返回:
        str: 格式化后的速度字符串
    """
    return f"{files_per_sec:.2f} files/s"


def format_eta(seconds: float) -> str:
    """
    格式化预计剩余时间

    参数:
        seconds: 剩余秒数

    返回:
        str: 格式化后的时间字符串
    """
    if seconds < 0 or seconds == float('inf') or seconds != seconds:
        return "--:--"
    seconds = int(seconds)
    m, s = divmod(seconds, 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def progress_reporter(stats: BatchDownloadStats, stop_flag: threading.Event):
    """
    进度报告器，定期更新下载进度显示（批量模式专用）

    参数:
        stats: 下载统计对象
        stop_flag: 停止标志
    """
    last_line_len = 0
    while not stop_flag.is_set():
        comp, fail, skip, total_files, start, smoothed_speed = stats.snapshot()
        done_files = comp + fail + skip
        elapsed = time.time() - start

        if total_files > 0 and elapsed > 0:
            file_percent = done_files / total_files * 100 if total_files > 0 else 0
            file_speed = smoothed_speed if smoothed_speed > 0 else (done_files / elapsed)
            file_eta = (total_files - done_files) / file_speed if file_speed > 0 else 0
            eta_str = format_eta(file_eta)
            speed_str = format_speed(file_speed)

            # 格式: [85/86] 98.8% 1.18 files/s 00:00
            line = f"\r{done_files}/{total_files}  {file_percent:.1f}% {speed_str} {eta_str} "
        else:
            line = "\r准备中... "

        # 清除旧行残留
        if len(line) < last_line_len:
            line += ' ' * (last_line_len - len(line))

        sys.stderr.write(line)
        sys.stderr.flush()
        last_line_len = len(line)

        if done_files >= total_files and total_files > 0:
            break
        time.sleep(config.PROGRESS_INTERVAL)

    sys.stderr.write('\n')


def download_one(url: str, output_dir: str, stats: BatchDownloadStats, stop_event: threading.Event) -> bool:
    """
    下载单个文件（批量模式专用）

    参数:
        url: URL地址
        output_dir: 输出目录
        stats: 下载统计对象
        stop_event: 停止事件

    返回:
        bool: 下载是否成功
    """
    # 第一步：检查远程文件是否存在
    status, remote_size = get_remote_file_info(url)
    if status != 200 or remote_size <= 0:
        stats.add_failed()
        return False

    local_path = FileHandler.build_local_path(url, output_dir)
    FileHandler.ensure_directory(local_path)

    file_exists = FileHandler.file_exists(local_path)
    file_size = FileHandler.get_file_size(local_path)

    # 覆盖模式
    if config.OVERWRITE and file_exists:
        local_path.unlink()
        file_exists = False
        file_size = 0

    # 如果文件已存在且完整，则跳过
    if file_exists and file_size >= remote_size:
        stats.add_skipped()
        return True

    # 如果文件已存在但不完整，删除重新下载（批量模式不支持断点续传）
    if file_exists:
        local_path.unlink()
        file_exists = False
        file_size = 0

    # 创建PyCURL对象
    curl = pycurl.Curl()
    try:
        curl.setopt(pycurl.URL, url)
        curl.setopt(pycurl.USERAGENT, config.USER_AGENT)
        curl.setopt(pycurl.FOLLOWLOCATION, 1)
        curl.setopt(pycurl.CONNECTTIMEOUT, config.CONNECT_TIMEOUT)
        curl.setopt(pycurl.TIMEOUT, config.TIMEOUT)
        curl.setopt(pycurl.CAINFO, certifi.where())
        curl.setopt(pycurl.VERBOSE, 0)

        # 速度限制
        if config.LIMIT_RATE > 0:
            curl.setopt(pycurl.MAX_RECV_SPEED_LARGE, config.LIMIT_RATE)

        # 代理设置
        if config.PROXY:
            curl.setopt(pycurl.PROXY, config.PROXY)
            if config.PROXY_AUTH:
                curl.setopt(pycurl.PROXYUSERPWD, config.PROXY_AUTH)
            if config.PROXY_TYPE:
                proxy_type_map = {
                    'http': pycurl.PROXYTYPE_HTTP,
                    'https': pycurl.PROXYTYPE_HTTPS,
                    'socks4': pycurl.PROXYTYPE_SOCKS4,
                    'socks5': pycurl.PROXYTYPE_SOCKS5,
                }
                if config.PROXY_TYPE.lower() in proxy_type_map:
                    curl.setopt(pycurl.PROXYTYPE, proxy_type_map[config.PROXY_TYPE.lower()])

        # 使用指数退避算法进行重试
        retry_delay = getattr(config, 'RETRY_DELAY', 1)

        for attempt in range(config.MAX_RETRIES):
            if stop_event.is_set():
                return False

            try:
                with open(local_path, 'wb', buffering=1024*1024) as f:
                    curl.setopt(pycurl.WRITEDATA, f)
                    curl.perform()

                status = curl.getinfo(pycurl.RESPONSE_CODE)
                if 200 <= status < 400:
                    final_size = FileHandler.get_file_size(local_path)
                    if final_size > 0:
                        stats.add_completed()
                        return True
                    else:
                        if local_path.exists():
                            local_path.unlink()
                        if attempt == config.MAX_RETRIES - 1:
                            break
                        time.sleep(retry_delay * (2 ** attempt))
                else:
                    if local_path.exists():
                        local_path.unlink()
                    if attempt == config.MAX_RETRIES - 1:
                        break
                    time.sleep(retry_delay * (2 ** attempt))

            except pycurl.error:
                if local_path.exists():
                    local_path.unlink()
                if attempt == config.MAX_RETRIES - 1:
                    break
                time.sleep(retry_delay * (2 ** attempt))

    finally:
        curl.close()

    if local_path.exists():
        local_path.unlink()
    stats.add_failed()
    return False


def worker(task_q: queue.Queue, output_dir: str, stats: BatchDownloadStats, stop_event: threading.Event):
    """
    工作线程函数，从任务队列中获取URL并下载（批量模式专用）

    参数:
        task_q: 任务队列
        output_dir: 输出目录
        stats: 下载统计对象
        stop_event: 停止事件
    """
    while not stop_event.is_set():
        try:
            url = task_q.get(timeout=0.2)
        except queue.Empty:
            continue

        if url is None:
            break

        download_one(url, output_dir, stats, stop_event)
        task_q.task_done()


def run_batch_downloads(urls: List[str], output_dir: str, concurrent: int):
    """
    运行批量下载任务（批量模式专用）

    参数:
        urls: URL列表
        output_dir: 输出目录
        concurrent: 并发数
    """
    if not urls:
        return

    output_dir = os.path.abspath(output_dir)
    Path(output_dir).mkdir(parents=True, exist_ok=True)

    # 大数量警告
    if len(urls) > 500:
        print(f"警告：将要下载 {len(urls)} 个文件。", file=sys.stderr)
        confirm = input("是否继续？(y/n): ").strip().lower()
        if confirm != 'y':
            return

    stats = BatchDownloadStats(len(urls))
    task_queue = queue.Queue()
    for url in urls:
        task_queue.put(url)

    # 创建本地停止事件
    stop_event = threading.Event()

    # 启动进度reporter（非守护线程）
    reporter_thread = threading.Thread(target=progress_reporter, args=(stats, stop_event), daemon=False)
    reporter_thread.start()

    start_time = time.time()

    # 启动工作线程
    threads = []
    for _ in range(concurrent):
        t = threading.Thread(target=worker, args=(task_queue, output_dir, stats, stop_event))
        t.daemon = True
        t.start()
        threads.append(t)

    try:
        while task_queue.unfinished_tasks > 0:
            time.sleep(0.2)
            if stop_event.is_set():
                break
    except KeyboardInterrupt:
        stop_event.set()
        sys.stderr.write("\n\n下载已取消\n")
        sys.stderr.flush()
        return
    finally:
        stop_event.set()
        # 向所有工作线程发送停止信号
        for _ in threads:
            task_queue.put(None)
        # 等待工作线程结束
        for t in threads:
            t.join(timeout=0.5)
        # 等待进度报告线程结束
        reporter_thread.join(timeout=0.5)

    end_time = time.time()
    duration = end_time - start_time

    comp, fail, skip = stats.completed, stats.failed, stats.skipped

    # 最终总结格式
    # ANSI 颜色代码
    GREEN = '\033[92m'
    RED = '\033[91m'
    RESET = '\033[0m'
    print(f"{GREEN}S:{comp}{RESET} {RED}F:{fail}{RESET} K:{skip} T:{duration:.3f}s", file=sys.stderr)
