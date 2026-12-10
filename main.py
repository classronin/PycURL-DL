# main.py - 命令行入口：只做参数解析和路由，下载全在 core/download.py
import argparse
import os
import re
import sys
import threading
import time
from pathlib import Path

os.environ['PYTHONUNBUFFERED'] = '1'
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
from core.batch_downloader import run_batch_downloads, set_stop_flag as set_batch_stop_flag
from core.download import fetch
from core.media_downloader import download_media, sniff
from core.scraper import auto_folder_name, scrape_images
from utils.console import ProgressLine, report

IMAGE_EXTS = {'jpg', 'jpeg', 'png', 'gif', 'webp', 'bmp', 'ico', 'svg'}


def expand_url_range(pattern: str):
    """[1-93] 模板展开；宽度按起点补零（[001-012] 保留三位）"""
    match = re.search(r'\[(\d+)-(\d+)\]', pattern)
    if not match:
        return [pattern]
    start_str, end_str = match.groups()
    width = len(start_str)
    return [pattern[:match.start()] + str(i).zfill(width) + pattern[match.end():]
            for i in range(int(start_str), int(end_str) + 1)]


def candidate_urls(url: str):
    """huggingface.co 换 hf-mirror.com；github.com 套镜像；blender release 走阿里云。镜像逐个试，直连放最后"""
    url = url.rstrip('/')
    if config.USE_HF_MIRROR and 'huggingface.co' in url:
        # hf-mirror.com 只换域名、路径不变
        return [url.replace('huggingface.co', config.HF_MIRROR_HOST), url]
    if config.USE_BLENDER_MIRROR and url.startswith('https://download.blender.org/release/'):
        # download.blender.org 是 Cloudflare managed challenge（不是 Range/镜像问题），
        # 站点本身给不了裸连接；阿里云 mirror 是同一 release 树，路径多一段 /blender
        mirrored = url.replace('https://download.blender.org/release/',
                               config.BLENDER_MIRROR_ROOT + '/release/', 1)
        return [mirrored, url]
    if not config.USE_GITHUB_MIRROR or 'github.com' not in url:
        return [url]
    stripped = url.replace('https://', '').replace('http://', '')
    urls = []
    for mirror in config.GITHUB_MIRRORS:
        # gh-proxy.com 的形状是 https://gh-proxy.com/github.com/...，其余是 https://镜像/https://github.com/...
        urls.append(mirror + (stripped if 'gh-proxy.com' in mirror else url))
    urls.append(url)
    return urls


def download_with_mirrors(url: str, output_dir: str, filename: str, resume: bool, stop) -> bool:
    """单文件下载：镜像逐个试，第一个成功就停；失败原因只在最后报一次"""
    candidates = candidate_urls(url)
    bar = ProgressLine()
    ok = False
    reason = ''
    try:
        for candidate in candidates:
            result = fetch(candidate, output_dir, filename=filename, resume=resume,
                           progress=bar, stop=stop)
            if result.ok:
                ok = True
                break
            reason = result.reason
    finally:
        bar.finish()
    if not ok and reason:
        print('Failed: %s' % reason, file=sys.stderr)
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(description='PycURL downloader')
    parser.add_argument('url', help='URL, or URL template with [start-end]')
    parser.add_argument('extra', nargs='*', help='optional: output folder (batch/page) or filename (single)')
    parser.add_argument('--output', '-o', default=None, help='output directory (highest priority)')
    parser.add_argument('--concurrent', '-c', type=int, default=config.CONCURRENT, help='concurrency (batch only)')
    parser.add_argument('--no-resume', action='store_true', help='disable resume')
    parser.add_argument('-N', dest='no_large', action='store_true',
                        help='page scrape: take <img> src instead of <a> full-size links')
    parser.add_argument('-p', '--page', action='store_true', help='treat the URL as a web page')
    parser.add_argument('-m', '--media', action='store_true', help='treat the URL as a media stream')
    args = parser.parse_args()

    urls = expand_url_range(args.url)
    is_range = len(urls) > 1
    page_mode = args.page and not is_range
    media_mode = args.media and not is_range

    format_filter = None
    if len(args.extra) >= 2:
        if args.extra[1].lower() in IMAGE_EXTS:
            format_filter = args.extra[1].lower()
        else:
            print("Warning: '%s' is not a known image format, ignored." % args.extra[1], file=sys.stderr)

    # 第二个位置参数随模式变：批量/网页 = 输出目录，单文件 = 文件名
    named = args.extra[0] if args.extra else None
    extra_dir = named if (page_mode or is_range) else None
    extra_name = None if (page_mode or is_range) else named

    out_dir = args.output or extra_dir or (auto_folder_name(args.url) if page_mode else '.')
    output_dir = str(Path(out_dir).resolve())
    Path(output_dir).mkdir(parents=True, exist_ok=True)

    stop = threading.Event()
    resume = not args.no_resume
    started = time.time()

    # B 站：单链接走 core/bilibili.py（API + 本项目 fetch 引擎 + Firefox cookie）
    if not (is_range or page_mode or media_mode):
        from core.bilibili import is_bilibili
        if is_bilibili(urls[0]):
            from core import bilibili
            print('Reading bilibili: %s' % bilibili.display_url(urls[0]), file=sys.stderr)
            result = bilibili.download(urls[0], output_dir, filename=extra_name,
                                       stop=stop, progress_factory=ProgressLine)
            if not result.ok:
                print('Failed: %s' % result.reason, file=sys.stderr)
            report(result.ok, time.time() - started)
            return 0 if result.ok else 1

    if media_mode:
        print('Inspecting media: %s' % urls[0], file=sys.stderr)
        ok = download_media(urls[0], output_dir, filename=extra_name, stop_event=stop, resume=resume)
        report(ok, time.time() - started)
        return 0 if ok else 1

    if page_mode:
        info = sniff(urls[0])
        if info['kind'] in ('video', 'hls'):
            print('Detected %s, downloading video' % (info['content_type'] or 'media stream'), file=sys.stderr)
            ok = download_media(urls[0], output_dir, stop_event=stop, info=info, resume=resume)
            report(ok, time.time() - started)
            return 0 if ok else 1
        if info['kind'] != 'html':
            print('Not a web page (%s), downloading as a file' % (info['content_type'] or 'unknown type'),
                  file=sys.stderr)
            ok = download_with_mirrors(info['final_url'], output_dir, extra_name, resume, stop)
            report(ok, time.time() - started)
            return 0 if ok else 1
        print('Analyzing page: %s' % urls[0], file=sys.stderr)
        image_urls = scrape_images(urls[0], format_filter, prefer_large=not args.no_large)
        if not image_urls:
            print('No images found.', file=sys.stderr)
            return 0
        print("Found %d images, downloading to '%s'" % (len(image_urls), output_dir), file=sys.stderr)
        set_batch_stop_flag(stop)
        run_batch_downloads(image_urls, output_dir, args.concurrent)
        return 0

    if is_range:
        set_batch_stop_flag(stop)
        run_batch_downloads(urls, output_dir, args.concurrent)
        return 0

    ok = download_with_mirrors(urls[0], output_dir, extra_name, resume, stop)
    report(ok, time.time() - started)
    return 0 if ok else 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.stderr.write('\n')      # 进度行没有换行，补一个，别让 Abort 提示粘在进度后面
        sys.stderr.flush()
        sys.exit(130)
