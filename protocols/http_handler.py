# http_handler.py - HTTP/HTTPS协议处理模块
import pycurl
import certifi
from typing import Optional, Dict, List
import config
from utils.http_headers import HeaderManager
from utils.dns_resolver import DNSResolver


class HTTPHandler:
    """HTTP/HTTPS协议处理器，负责配置和管理HTTP连接"""
    
    def __init__(self, header_manager: HeaderManager = None, dns_resolver: DNSResolver = None):
        """
        初始化HTTP处理器
        
        参数:
            header_manager: 请求头管理器
            dns_resolver: DNS解析器
        """
        self.header_manager = header_manager or HeaderManager()
        self.dns_resolver = dns_resolver or DNSResolver()
        self.curl = None
    
    def create_curl(self) -> pycurl.Curl:
        """
        创建并配置一个PyCURL对象
        
        返回:
            pycurl.Curl: 配置好的PyCURL对象
        """
        curl = pycurl.Curl()
        
        # 基本配置
        curl.setopt(pycurl.NOPROGRESS, 0)  # 启用进度回调
        curl.setopt(pycurl.BUFFERSIZE, 256 * 1024)  # 缓冲区大小
        curl.setopt(pycurl.TCP_NODELAY, 1)  # 禁用Nagle算法
        curl.setopt(pycurl.FOLLOWLOCATION, True)  # 跟随重定向
        curl.setopt(pycurl.MAXREDIRS, 5)  # 最大重定向次数
        curl.setopt(pycurl.CONNECTTIMEOUT, config.CONNECT_TIMEOUT)  # 连接超时
        curl.setopt(pycurl.TIMEOUT, config.TIMEOUT)  # 传输超时
        curl.setopt(pycurl.NOSIGNAL, 1)  # 禁用信号
        curl.setopt(pycurl.CAINFO, certifi.where())  # CA证书
        curl.setopt(pycurl.VERBOSE, 0)  # 禁用详细输出
        curl.setopt(pycurl.HEADER, 0)  # 禁用响应头输出
        
        # 设置User-Agent
        curl.setopt(pycurl.USERAGENT, self.header_manager.user_agent)
        
        # IP解析偏好
        curl.setopt(pycurl.IPRESOLVE, pycurl.IPRESOLVE_V4)
        
        # DNS缓存
        curl.setopt(pycurl.DNS_CACHE_TIMEOUT, 300)
        
        # TCP Keep-Alive
        curl.setopt(pycurl.TCP_KEEPALIVE, 1)
        
        # 连接池设置
        if hasattr(config, 'MAX_CONNECTS') and config.MAX_CONNECTS > 0:
            curl.setopt(pycurl.MAXCONNECTS, config.MAX_CONNECTS)
        
        # HTTP管道设置
        if hasattr(config, 'ENABLE_PIPELINING') and config.ENABLE_PIPELINING:
            curl.setopt(pycurl.PIPEWAIT, 1)
            curl.setopt(pycurl.FORTE_SSL, 1)
        
        # 代理设置
        if hasattr(config, 'PROXY') and config.PROXY:
            curl.setopt(pycurl.PROXY, config.PROXY)
            if hasattr(config, 'PROXY_AUTH') and config.PROXY_AUTH:
                curl.setopt(pycurl.PROXYUSERPWD, config.PROXY_AUTH)
            if hasattr(config, 'PROXY_TYPE') and config.PROXY_TYPE:
                proxy_type_map = {
                    'http': pycurl.PROXYTYPE_HTTP,
                    'https': pycurl.PROXYTYPE_HTTPS,
                    'socks4': pycurl.PROXYTYPE_SOCKS4,
                    'socks5': pycurl.PROXYTYPE_SOCKS5,
                }
                if config.PROXY_TYPE.lower() in proxy_type_map:
                    curl.setopt(pycurl.PROXYTYPE, proxy_type_map[config.PROXY_TYPE.lower()])
        
        # 速度限制
        if config.LIMIT_RATE > 0:
            curl.setopt(pycurl.MAX_RECV_SPEED_LARGE, config.LIMIT_RATE)
        
        # 自定义DNS解析
        # 注意：PyCURL不直接支持自定义DNS，这里只是预留接口
        # 实际应用中可能需要通过修改hosts文件或其他方式实现
        
        # 压缩支持
        curl.setopt(pycurl.ENCODING, "gzip, deflate")
        
        self.curl = curl
        return curl
    
    def set_headers(self, curl: pycurl.Curl, url: str = None) -> None:
        """
        设置HTTP请求头
        
        参数:
            curl: PyCURL对象
            url: 目标URL
        """
        headers = self.header_manager.get_headers(url)
        
        # 转换为PyCURL需要的格式
        header_list = [f"{k}: {v}" for k, v in headers.items()]
        curl.setopt(pycurl.HTTPHEADER, header_list)
    
    def set_cookie(self, curl: pycurl.Curl, cookie_string: str) -> None:
        """
        设置Cookie
        
        参数:
            curl: PyCURL对象
            cookie_string: Cookie字符串，格式为"name=value; name2=value2"
        """
        curl.setopt(pycurl.COOKIE, cookie_string)
    
    def set_cookie_file(self, curl: pycurl.Curl, cookie_file: str) -> None:
        """
        设置Cookie文件
        
        参数:
            curl: PyCURL对象
            cookie_file: Cookie文件路径
        """
        curl.setopt(pycurl.COOKIEFILE, cookie_file)
        curl.setopt(pycurl.COOKIEJAR, cookie_file)
    
    def set_referer(self, curl: pycurl.Curl, referer: str) -> None:
        """
        设置Referer
        
        参数:
            curl: PyCURL对象
            referer: Referer URL
        """
        curl.setopt(pycurl.REFERER, referer)
    
    def set_ssl_options(self, curl: pycurl.Curl, verify_ssl: bool = True, 
                       ssl_version: int = None) -> None:
        """
        设置SSL/TLS选项
        
        参数:
            curl: PyCURL对象
            verify_ssl: 是否验证SSL证书
            ssl_version: SSL版本，如果为None则使用默认值
        """
        if not verify_ssl:
            curl.setopt(pycurl.SSL_VERIFYPEER, 0)
            curl.setopt(pycurl.SSL_VERIFYHOST, 0)
        
        if ssl_version is not None:
            curl.setopt(pycurl.SSLVERSION, ssl_version)
    
    def close(self) -> None:
        """关闭PyCURL对象"""
        if self.curl:
            try:
                self.curl.close()
            except:
                pass
            self.curl = None
