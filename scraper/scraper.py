# core/scraper.py
import re
import pycurl
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse
from typing import List, Set, Optional
import config
from transport import curl_session


class ImageExtractor(HTMLParser):
    """解析HTML，提取图片URL；prefer_large=True 时优先取<a>包裹的大图"""

    def __init__(self, base_url: str, format_filter: Optional[str] = None, prefer_large: bool = True):
        super().__init__()
        self.base_url = base_url
        self.format_filter = format_filter.lower() if format_filter else None
        self.prefer_large = prefer_large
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
            # 优先判断是否有包裹的<a>（-N / SCRAPE_PREFER_LARGE=False 时跳过）
            if self.prefer_large and self._parent_a_href and self._is_image_url(self._parent_a_href):
                # 使用<a>中的URL
                full_url = urljoin(self.base_url, self._parent_a_href)
                if self._match_format(full_url):
                    self.images.add(full_url)
            else:
                # 大图优先模式下再看 srcset；-N 模式直接只取 src
                if self.prefer_large and self._current_img_srcset:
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


def fetch_html(url: str, _retry: bool = True) -> Optional[str]:
    """使用pycurl获取HTML内容（自动 HTTP/2 + 解压）；遇 Cloudflare 校验自动过检重试一次"""
    curl = curl_session.new_curl()
    try:
        curl.setopt(pycurl.URL, url)
        curl_session.prepare(curl, url)
        # 先收字节再整体解码，避免多字节字符被分块切断
        chunks = []
        def write_callback(data):
            chunks.append(data)
            return len(data)
        curl.setopt(pycurl.WRITEFUNCTION, write_callback)
        curl.perform()
        status = curl.getinfo(pycurl.RESPONSE_CODE)
        if status == 200:
            return b''.join(chunks).decode('utf-8', errors='ignore')
        if status == 403 and _retry:
            from transport import cf_clearance
            if cf_clearance.ensure_clearance(url):
                return fetch_html(url, _retry=False)
        return None
    except Exception:
        return None
    finally:
        curl.close()


def scrape_images(page_url: str, format_filter: Optional[str] = None,
                  prefer_large: Optional[bool] = None) -> List[str]:
    """
    从网页提取图片URL列表。
    prefer_large=None 时取 config.SCRAPE_PREFER_LARGE；False 等价于命令行 -N。
    返回去重且符合格式的URL列表。
    """
    if prefer_large is None:
        prefer_large = getattr(config, 'SCRAPE_PREFER_LARGE', True)
    html = fetch_html(page_url)
    if not html:
        return []
    parser = ImageExtractor(page_url, format_filter, prefer_large=prefer_large)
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