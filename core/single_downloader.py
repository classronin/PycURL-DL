# single_downloader.py - 单文件下载模式（修复版）
import os
import sys
import time
import threading
import pycurl
import certifi
from pathlib import Path
import config
from utils.file_handler import FileHandler

# 停止标志
_stop_flag = None
_thread_local = threading.local()


def set_stop_flag(flag):
    global _stop_flag
    _stop_flag = flag


def get_remote_file_info(url: str):
    curl = pycurl.Curl()
    try:
        curl.setopt(pycurl.URL, url)
        curl.setopt(pycurl.NOBODY, 1)
        curl.setopt(pycurl.HEADER, 0)
        curl.setopt(pycurl.VERBOSE, 0)
        curl.setopt(pycurl.TIMEOUT, 10)
        curl.setopt(pycurl.CONNECTTIMEOUT, 5)
        curl.setopt(pycurl.FOLLOWLOCATION, 1)
        curl.setopt(pycurl.CAINFO, certifi.where())
        curl.setopt(pycurl.USERAGENT, config.USER_AGENT)

        header_buffer = []
        def dummy_header_function(header_line):
            header_buffer.append(header_line.decode('iso-8859-1', errors='ignore'))

        curl.setopt(pycurl.HEADERFUNCTION, dummy_header_function)
        curl.perform()
        status = curl.getinfo(pycurl.RESPONSE_CODE)

        if status == 200:
            headers_str = ''.join(header_buffer)
            for line in headers_str.splitlines():
                if line.lower().startswith('content-length:'):
                    try:
                        size = int(line.split(':', 1)[1].strip())
                        return (status, size)
                    except ValueError:
                        pass
            return (status, 0)
        else:
            return (status, -1)
    except Exception:
        pass
    finally:
        curl.close()
    return (-1, -1)


def progress_callback(download_total, downloaded, upload_total, uploaded):
    if _stop_flag and _stop_flag.is_set():
        sys.stderr.write('\n')
        return 1
    if download_total > 0:
        offset = getattr(_thread_local, 'resume_offset', 0)
        total = getattr(_thread_local, 'expected_total', download_total)
        if total <= 0:
            total = download_total
        absolute_downloaded = offset + downloaded
        percent = absolute_downloaded * 100.0 / total if total > 0 else 0

        downloaded_str = format_size(absolute_downloaded).replace(' ', '')
        total_str = format_size(total).replace(' ', '')

        sys.stderr.write(f"\r{downloaded_str}/{total_str}  {percent:.1f}% ")
        sys.stderr.flush()
    return 0


class SingleDownloadStats:
    def __init__(self):
        self.completed = False
        self.failed = False
        self.current_bytes = 0
        self.current_total = -1
        self.lock = threading.Lock()
        self.start_time = time.time()
        self.last_bytes = 0
        self.last_time = time.time()
        self.smoothed_speed = 0.0

    def set_completed(self):
        with self.lock:
            self.completed = True

    def set_failed(self):
        with self.lock:
            self.failed = True

    def update_progress(self, downloaded: int, total: int = -1):
        with self.lock:
            self.current_bytes = downloaded
            if total > 0:
                self.current_total = total

            current_time = time.time()
            time_delta = current_time - self.last_time

            if time_delta > 0:
                bytes_delta = downloaded - self.last_bytes
                instant_speed = bytes_delta / time_delta

                smoothing_factor = getattr(config, 'SPEED_SMOOTHING', 0.3)
                if self.smoothed_speed == 0:
                    self.smoothed_speed = instant_speed
                else:
                    self.smoothed_speed = (smoothing_factor * instant_speed +
                                          (1 - smoothing_factor) * self.smoothed_speed)

                self.last_bytes = downloaded
                self.last_time = current_time

    def set_resume_state(self, existing_size: int, total_size: int):
        with self.lock:
            self.current_bytes = existing_size
            self.current_total = total_size
            self.last_bytes = existing_size
            self.last_time = time.time()

    def snapshot(self):
        with self.lock:
            return (self.completed, self.failed,
                    self.current_bytes, self.current_total,
                    self.start_time, self.smoothed_speed)


def format_size(size: float) -> str:
    if size >= 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024 * 1024):.2f} GB"
    elif size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.2f} MB"
    elif size >= 1024:
        return f"{size / 1024:.2f} KB"
    else:
        return f"{size:.0f} B"


def format_speed(bytes_per_sec: float) -> str:
    if bytes_per_sec >= 1024 * 1024:
        return f"{bytes_per_sec / (1024 * 1024):.2f} MB/s"
    elif bytes_per_sec >= 1024:
        return f"{bytes_per_sec / 1024:.2f} KB/s"
    else:
        return f"{bytes_per_sec:.2f} B/s"


def format_eta(seconds: float) -> str:
    if seconds < 0 or seconds == float('inf') or seconds != seconds:
        return "--:--"
    seconds = int(seconds)
    m, s = divmod(seconds, 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def progress_reporter(stats: SingleDownloadStats, stop_flag: threading.Event):
    last_line_len = 0
    while not stop_flag.is_set():
        completed, failed, cur_bytes, cur_total, start, smoothed_speed = stats.snapshot()
        elapsed = time.time() - start

        if elapsed > 0:
            if smoothed_speed > 0:
                byte_speed = smoothed_speed
            else:
                byte_speed = cur_bytes / elapsed if elapsed > 0 else 0

            speed_str = format_speed(byte_speed)

            if cur_total > 0:
                percent = cur_bytes / cur_total * 100
                remaining_bytes = cur_total - cur_bytes
                byte_eta = remaining_bytes / byte_speed if byte_speed > 0 else 0
                eta_str = format_eta(byte_eta)
                line = f"\r{format_size(cur_bytes).replace(' ', '')}/{format_size(cur_total).replace(' ', '')} {percent:.0f}% {speed_str} {eta_str} "
            else:
                line = f"\r{format_size(cur_bytes).replace(' ', '')} {speed_str} "
        else:
            line = "\r准备中... "

        if len(line) < last_line_len:
            line += ' ' * (last_line_len - len(line))

        sys.stderr.write(line)
        sys.stderr.flush()
        last_line_len = len(line)

        if completed or failed:
            break
        time.sleep(config.PROGRESS_INTERVAL)

    sys.stderr.write('\n')


def download_file(url: str, output_dir: str, resume: bool = True, stop_event: threading.Event = None, filename: str = None, original_url: str = None) -> bool:
    if stop_event is None:
        stop_event = threading.Event()
        set_stop_flag(stop_event)

    if original_url is None:
        original_url = url

    status, remote_size = get_remote_file_info(url)
    if status != 200 or remote_size <= 0:
        if url != original_url and "github.com" in original_url:
            return download_file(original_url, output_dir, resume, stop_event, filename, original_url)
        return False

    local_path = FileHandler.build_local_path(url, output_dir, filename)
    FileHandler.ensure_directory(local_path)

    file_exists = FileHandler.file_exists(local_path)
    file_size = FileHandler.get_file_size(local_path)

    if config.OVERWRITE and file_exists:
        local_path.unlink()
        file_exists = False
        file_size = 0

    existing_size = 0
    mode = "wb"
    resume_offset = 0

    if resume and file_exists and file_size > 0:
        if file_size >= remote_size:
            return True
        else:
            existing_size = file_size
            mode = "ab"
            resume_offset = existing_size

    # 不再需要 stats 对象，但需设置线程本地变量供回调使用
    _thread_local.expected_total = remote_size if remote_size > 0 else -1
    _thread_local.resume_offset = resume_offset

    curl = pycurl.Curl()
    try:
        curl.setopt(pycurl.URL, url)
        curl.setopt(pycurl.USERAGENT, config.USER_AGENT)
        curl.setopt(pycurl.FOLLOWLOCATION, 1)
        curl.setopt(pycurl.CONNECTTIMEOUT, config.CONNECT_TIMEOUT)
        curl.setopt(pycurl.TIMEOUT, config.TIMEOUT)
        curl.setopt(pycurl.CAINFO, certifi.where())
        curl.setopt(pycurl.VERBOSE, 0)

        curl.setopt(pycurl.XFERINFOFUNCTION, progress_callback)
        curl.setopt(pycurl.NOPROGRESS, 0)

        if config.LIMIT_RATE > 0:
            curl.setopt(pycurl.MAX_RECV_SPEED_LARGE, config.LIMIT_RATE)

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

        retry_delay = getattr(config, 'RETRY_DELAY', 1)

        for attempt in range(config.MAX_RETRIES):
            if stop_event.is_set():
                return False

            try:
                if existing_size > 0:
                    curl.setopt(pycurl.RESUME_FROM, existing_size)
                else:
                    curl.setopt(pycurl.RESUME_FROM, 0)

                with open(local_path, mode, buffering=1024*1024) as f:
                    curl.setopt(pycurl.WRITEDATA, f)
                    curl.perform()

                status = curl.getinfo(pycurl.RESPONSE_CODE)
                if 200 <= status < 400:
                    final_size = FileHandler.get_file_size(local_path)
                    if final_size > 0:
                        # 下载成功，直接返回
                        return True
                    else:
                        if local_path.exists():
                            local_path.unlink()
                        if attempt == config.MAX_RETRIES - 1:
                            break
                        time.sleep(retry_delay * (2 ** attempt))
                else:
                    if attempt == config.MAX_RETRIES - 1:
                        break
                    time.sleep(retry_delay * (2 ** attempt))

            except pycurl.error:
                if attempt == config.MAX_RETRIES - 1:
                    break
                time.sleep(retry_delay * (2 ** attempt))

    finally:
        curl.close()

    return False


def run_single_download(url: str, output_dir: str, resume: bool = True):
    if not url:
        return

    output_dir = os.path.abspath(output_dir)
    Path(output_dir).mkdir(parents=True, exist_ok=True)

    stop_event = threading.Event()
    set_stop_flag(stop_event)

    start_time = time.time()

    try:
        success = download_file(url, output_dir, resume, stop_event)
        end_time = time.time()
        duration = end_time - start_time

        # 下载完成后换行，避免覆盖最后一行进度
        sys.stderr.write("\n")
        if success:
            sys.stderr.write(f"Done in  {duration:.3f}s\n")
        else:
            sys.stderr.write(f"Done in  {duration:.3f}s\n")
    except KeyboardInterrupt:
        stop_event.set()
        sys.stderr.write("\n\n下载已取消\n")
        sys.stderr.flush()
        return
    finally:
        stop_event.set()