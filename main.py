# main.py (修正版)
import sys
import os

os.environ['PYTHONUNBUFFERED'] = '1'

import argparse
import re
import time
import threading
from pathlib import Path
from urllib.parse import urlparse   # 新增导入

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config
from core.batch_downloader import run_batch_downloads, set_stop_flag as set_batch_stop_flag
from core.single_downloader import download_file, set_stop_flag as set_single_stop_flag
from core.scraper import scrape_images, auto_folder_name

def expand_url_range(url_pattern: str):
    range_pattern = re.compile(r'\[(\d+)-(\d+)\]')
    match = range_pattern.search(url_pattern)
    if not match:
        return [url_pattern]
    
    start_str, end_str = match.groups()
    start = int(start_str)
    end = int(end_str)
    width = len(start_str)
    urls = []
    for i in range(start, end + 1):
        num_str = str(i).zfill(width)
        new_url = url_pattern[:match.start()] + num_str + url_pattern[match.end():]
        urls.append(new_url)
    return urls

def apply_mirror(url: str) -> str:
    if not config.USE_GITHUB_MIRROR or "github.com" not in url:
        return url
    
    mirror = config.GITHUB_MIRRORS[0]
    if "ghfast.top" in mirror or "ghproxy.net" in mirror:
        return mirror + url
    elif "gh-proxy.com" in mirror:
        stripped = url.replace("https://", "").replace("http://", "")
        return mirror + stripped
    return mirror + url

def is_common_file(url: str) -> bool:
    """判断URL是否指向常见文件（非网页）"""
    common_ext = {'.jpg','.jpeg','.png','.gif','.webp','.bmp','.ico','.svg',
                  '.mp4','.mp3','.zip','.tar','.gz','.7z','.pdf','.doc','.docx',
                  '.xls','.xlsx','.ppt','.pptx','.txt','.exe','.msi','.iso'}
    path = Path(urlparse(url).path)
    ext = path.suffix.lower()
    return ext in common_ext

def main():
    parser = argparse.ArgumentParser(description="PycURL 文件下载器（支持批量、单文件、网页抓取）")
    parser.add_argument("url", help="URL地址或包含 [start-end] 的 URL 模板")
    parser.add_argument("extra", nargs="*", help="可选参数：文件名 和/或 格式过滤（如 webp）")
    parser.add_argument("--output", "-o", default=None, help="输出目录（优先级最高）")
    parser.add_argument("--concurrent", "-c", type=int, default=config.CONCURRENT, help="并发数（仅批量模式）")
    parser.add_argument("--no-resume", action="store_true", help="禁用断点续传（仅单文件模式）")
    args = parser.parse_args()

    extra_format = None
    if len(args.extra) >= 2:
        extra_format = args.extra[1]

    known_image_ext = {'jpg','jpeg','png','gif','webp','bmp','ico','svg'}
    if extra_format and extra_format.lower() not in known_image_ext:
        print(f"警告：'{extra_format}' 不是已知图片格式，已忽略。", file=sys.stderr)
        extra_format = None

    urls = expand_url_range(args.url)
    if not urls:
        print("错误：无法解析 URL。", file=sys.stderr)
        sys.exit(1)

    is_range_mode = len(urls) > 1
    is_single_file = len(urls) == 1 and is_common_file(urls[0])

    original_url = urls[0] if is_single_file else None

    if is_single_file:
        urls = [apply_mirror(u) for u in urls]


    extra_dir = None
    extra_name = None
    if len(args.extra) >= 1:
        if is_single_file:
            extra_name = args.extra[0]
        else:
            extra_dir = args.extra[0]

    if args.output is not None:
        out_dir = args.output
    elif extra_dir is not None:
        out_dir = extra_dir
    elif is_single_file:
        out_dir = "."
    else:
        out_dir = auto_folder_name(args.url)

    output_dir = str(Path(out_dir).resolve())
    if output_dir != ".":
        Path(output_dir).mkdir(parents=True, exist_ok=True)

    if len(urls) == 1 and not is_range_mode and not is_single_file:
        print(f"正在分析网页: {urls[0]}", file=sys.stderr)
        image_urls = scrape_images(urls[0], extra_format)
        if not image_urls:
            print("未找到任何图片。", file=sys.stderr)
            sys.exit(0)
        print(f"发现 {len(image_urls)} 张图片，开始批量下载到 '{output_dir}'", file=sys.stderr)
        stop_flag = threading.Event()
        set_batch_stop_flag(stop_flag)
        run_batch_downloads(image_urls, output_dir, args.concurrent)
    elif is_range_mode:
        stop_flag = threading.Event()
        set_batch_stop_flag(stop_flag)
        run_batch_downloads(urls, output_dir, args.concurrent)
    else:
        stop_flag = threading.Event()
        set_single_stop_flag(stop_flag)
        start_time = time.time()
        success = download_file(urls[0], output_dir, resume=not args.no_resume, filename=extra_name, original_url=original_url)
        end_time = time.time()
        duration = end_time - start_time
        if success:
            print(f"下载成功，耗时: {duration:.3f}s", file=sys.stderr)
        else:
            print(f"下载失败，耗时: {duration:.3f}s", file=sys.stderr)

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)