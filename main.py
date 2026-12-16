# main.py - 唯一入口：只做参数解析、网址来源判断、按需分派
import argparse
import os
import re
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

os.environ['PYTHONUNBUFFERED'] = '1'
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
from utils.console import ProgressLine, report, report_skip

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


def pick_channel(url: str):
    """按域名先筛一遍再懒加载对应渠道模块；不是渠道就返回 None"""
    host = (urlparse(url if '://' in url else 'https://' + url).hostname or '').lower()
    if host.endswith('bilibili.com') or host.endswith('b23.tv') or host.endswith('bilibili.tv'):
        from channels import bilibili
        return bilibili if bilibili.is_bilibili(url) else None
    if host == 'weixin.qq.com' or not host:
        from channels import wechat
        return wechat if wechat.is_wechat_channels(url) else None
    if host == 'xiaohongshu.com' or host.endswith('.xiaohongshu.com') \
            or host == 'xhslink.com' or host.endswith('.xhslink.com'):
        from channels import xiaohongshu
        return xiaohongshu if xiaohongshu.is_xiaohongshu(url) else None
    if host == 'douyin.com' or host.endswith('.douyin.com') \
            or host == 'iesdouyin.com' or host.endswith('.iesdouyin.com'):
        from channels import douyin
        return douyin if douyin.is_douyin(url) else None
    return None


def run_channel(mod, url: str, output_dir: str, filename: str, stop, started: float) -> int:
    name = mod.__name__.rsplit('.', 1)[-1]
    if name == 'bilibili':
        print('Reading bilibili: %s' % mod.display_url(url), file=sys.stderr)
    elif name == 'wechat':
        print('Resolving wechat channel: %s' % url, file=sys.stderr)
    try:
        result = mod.download(url, output_dir, filename=filename, stop=stop,
                              progress_factory=ProgressLine)
    except Exception as exc:
        if type(exc).__name__ != 'ChannelsError':
            raise
        print('Failed: %s' % exc, file=sys.stderr)
        report(False, time.time() - started)
        return 1
    if not result.ok:
        print('Failed: %s' % result.reason, file=sys.stderr)
    report(result.ok, time.time() - started)
    return 0 if result.ok else 1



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

    out_dir = args.output or extra_dir
    if not out_dir and page_mode:
        from scraper.scraper import auto_folder_name
        out_dir = auto_folder_name(args.url)
    output_dir = str(Path(out_dir or '.').resolve())
    Path(output_dir).mkdir(parents=True, exist_ok=True)

    stop = threading.Event()
    resume = not args.no_resume
    started = time.time()

    # 渠道：按域名预筛 → 懒加载对应模块 → 统一 Result
    if not (is_range or page_mode or media_mode):
        mod = pick_channel(urls[0])
        if mod is not None:
            return run_channel(mod, urls[0], output_dir, extra_name, stop, started)

    if media_mode:
        from media.downloader import download_media
        print('Inspecting media: %s' % urls[0], file=sys.stderr)
        ok = download_media(urls[0], output_dir, filename=extra_name, stop_event=stop, resume=resume)
        report(ok, time.time() - started)
        return 0 if ok else 1

    if page_mode:
        from media.downloader import sniff, download_media
        from scraper.scraper import scrape_images
        info = sniff(urls[0])
        if info['kind'] in ('video', 'hls'):
            print('Detected %s, downloading video' % (info['content_type'] or 'media stream'), file=sys.stderr)
            ok = download_media(urls[0], output_dir, stop_event=stop, info=info, resume=resume)
            report(ok, time.time() - started)
            return 0 if ok else 1
        if info['kind'] != 'html':
            print('Not a web page (%s), downloading as a file' % (info['content_type'] or 'unknown type'),
                  file=sys.stderr)
            from fetch.download import download_file
            res = download_file(info['final_url'], output_dir, extra_name, resume, stop)
            if res.skipped:
                report_skip(res.path, time.time() - started)
                return 0
            report(res.ok, time.time() - started, path=res.path)
            return 0 if res.ok else 1
        print('Analyzing page: %s' % urls[0], file=sys.stderr)
        image_urls = scrape_images(urls[0], format_filter, prefer_large=not args.no_large)
        if not image_urls:
            print('No images found.', file=sys.stderr)
            return 0
        print("Found %d images, downloading to '%s'" % (len(image_urls), output_dir), file=sys.stderr)
        from batch.downloader import run_batch_downloads, set_stop_flag as set_batch_stop_flag
        set_batch_stop_flag(stop)
        run_batch_downloads(image_urls, output_dir, args.concurrent)
        return 0

    if is_range:
        from batch.downloader import run_batch_downloads, set_stop_flag as set_batch_stop_flag
        set_batch_stop_flag(stop)
        run_batch_downloads(urls, output_dir, args.concurrent)
        return 0

    from fetch.download import download_file
    res = download_file(urls[0], output_dir, extra_name, resume, stop)
    if res.skipped:
        report_skip(res.path, time.time() - started)
        return 0
    report(res.ok, time.time() - started, path=res.path)
    return 0 if res.ok else 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.stderr.write('\n')      # 进度行没有换行，补一个，别让 Abort 提示粘在进度后面
        sys.stderr.flush()
        sys.exit(130)
