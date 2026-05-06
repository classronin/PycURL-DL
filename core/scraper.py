# core/scraper.py
import re
import pycurl
import certifi
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse
from typing import List, Set, Optional
import config


class ImageExtractor(HTMLParser):
    """解析HTML，提取图片URL，优先取<a>包裹的大图"""

    def __init__(self, base_url: str, format_filter: Optional[str] = None):
        super().__init__()
        self.base_url = base_url
        self.format_filter = format_filter.lower() if format_filter else None
        self.images: Set[str] = set()
        self._current_img_src = None
        self._current_img_srcset = None
        self._parent_a_href = None
        self._in_a = False

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        if tag == 'a':
            self._in_a = True
            self._parent_a_href = attrs_dict.get('href')
        elif tag == 'img':
            self._current_img_src = attrs_dict.get('src')
            self._current_img_srcset = attrs_dict.get('srcset')
            # 优先判断是否有包裹的<a>
            if self._parent_a_href and self._is_image_url(self._parent_a_href):
                # 使用<a>中的URL
                full_url = urljoin(self.base_url, self._parent_a_href)
                if self._match_format(full_url):
                    self.images.add(full_url)
            else:
                # 处理srcset
                if self._current_img_srcset:
                    best = self._best_from_srcset(self._current_img_srcset)
                    if best:
                        full_url = urljoin(self.base_url, best)
                        if self._match_format(full_url):
                            self.images.add(full_url)
                # 处理src
                if self._current_img_src:
                    full_url = urljoin(self.base_url, self._current_img_src)
                    if self._match_format(full_url):
                        self.images.add(full_url)

    def handle_endtag(self, tag):
        if tag == 'a':
            self._in_a = False
            self._parent_a_href = None
        elif tag == 'img':
            self._current_img_src = None
            self._current_img_srcset = None

    def _is_image_url(self, url: str) -> bool:
        ext = self._get_extension(url)
        return ext in self._image_extensions()

    def _get_extension(self, url: str) -> str:
        path = urlparse(url).path
        if '.' not in path:
            return ''
        ext = path.split('.')[-1].lower()
        return ext

    def _image_extensions(self) -> Set[str]:
        return {'jpg', 'jpeg', 'png', 'gif', 'webp', 'bmp', 'ico', 'svg'}

    def _match_format(self, url: str) -> bool:
        if not self.format_filter:
            return True
        ext = self._get_extension(url)
        return ext == self.format_filter

    def _best_from_srcset(self, srcset: str) -> Optional[str]:
        """从srcset中选择尺寸最大的图片URL"""
        # srcset格式: url width, url width, ...
        candidates = []
        for part in srcset.split(','):
            part = part.strip()
            if not part:
                continue
            tokens = part.split()
            if len(tokens) == 1:
                # 只有URL，无尺寸，假设为1x
                url = tokens[0]
                size = 1
            else:
                # 最后一个token可能是尺寸描述，如'100w'或'2x'
                url = tokens[0]
                size_str = tokens[-1]
                if size_str.endswith('w'):
                    try:
                        size = int(size_str[:-1])
                    except:
                        size = 1
                elif size_str.endswith('x'):
                    try:
                        size = int(float(size_str[:-1]) * 100)  # 近似
                    except:
                        size = 1
                else:
                    size = 1
            candidates.append((size, url))
        if candidates:
            candidates.sort(key=lambda x: x[0], reverse=True)
            return candidates[0][1]
        return None


def fetch_html(url: str) -> Optional[str]:
    """使用pycurl获取HTML内容"""
    curl = pycurl.Curl()
    try:
        curl.setopt(pycurl.URL, url)
        curl.setopt(pycurl.USERAGENT, config.USER_AGENT)
        curl.setopt(pycurl.FOLLOWLOCATION, 1)
        curl.setopt(pycurl.CONNECTTIMEOUT, config.CONNECT_TIMEOUT)
        curl.setopt(pycurl.TIMEOUT, config.TIMEOUT)
        curl.setopt(pycurl.CAINFO, certifi.where())
        curl.setopt(pycurl.VERBOSE, 0)
        if config.PROXY:
            curl.setopt(pycurl.PROXY, config.PROXY)
            if config.PROXY_AUTH:
                curl.setopt(pycurl.PROXYUSERPWD, config.PROXY_AUTH)
        # 缓冲区收集数据
        buffer = []
        def write_callback(data):
            buffer.append(data.decode('utf-8', errors='ignore'))
            return len(data)
        curl.setopt(pycurl.WRITEFUNCTION, write_callback)
        curl.perform()
        status = curl.getinfo(pycurl.RESPONSE_CODE)
        if status == 200:
            return ''.join(buffer)
        else:
            return None
    except Exception:
        return None
    finally:
        curl.close()


def scrape_images(page_url: str, format_filter: Optional[str] = None) -> List[str]:
    """
    从网页提取图片URL列表，自动优先使用<a>包裹的大图。
    返回去重且符合格式的URL列表。
    """
    html = fetch_html(page_url)
    if not html:
        return []
    parser = ImageExtractor(page_url, format_filter)
    try:
        parser.feed(html)
    except Exception:
        pass
    return list(parser.images)


def auto_folder_name(url: str) -> str:
    """从URL路径自动生成文件夹名"""
    parsed = urlparse(url)
    path = parsed.path.rstrip('/')
    if path:
        last = path.split('/')[-1]
        if last:
            return last
    # 使用域名
    domain = parsed.netloc
    # 移除www.
    if domain.startswith('www.'):
        domain = domain[4:]
    return domain