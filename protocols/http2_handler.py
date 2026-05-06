# http2_handler.py - HTTP/2协议处理模块
import pycurl
from typing import Optional
from protocols.http_handler import HTTPHandler


class HTTP2Handler(HTTPHandler):
    """HTTP/2协议处理器，继承自HTTPHandler，添加HTTP/2特定配置"""
    
    def __init__(self, header_manager=None, dns_resolver=None):
        """
        初始化HTTP/2处理器
        
        参数:
            header_manager: 请求头管理器
            dns_resolver: DNS解析器
        """
        super().__init__(header_manager, dns_resolver)
    
    def create_curl(self) -> pycurl.Curl:
        """
        创建并配置一个支持HTTP/2的PyCURL对象
        
        返回:
            pycurl.Curl: 配置好的PyCURL对象
        """
        curl = super().create_curl()
        
        # 启用HTTP/2
        try:
            curl.setopt(pycurl.HTTP_VERSION, pycurl.CURL_HTTP_VERSION_2TLS)
        except (AttributeError, pycurl.error):
            # 如果不支持HTTP/2，回退到HTTP/1.1
            pass
        
        return curl
    
    def set_multiplexing(self, curl: pycurl.Curl, enabled: bool = True) -> None:
        """
        设置HTTP/2多路复用
        
        参数:
            curl: PyCURL对象
            enabled: 是否启用多路复用
        """
        if enabled:
            try:
                curl.setopt(pycurl.PIPEWAIT, 1)
            except (AttributeError, pycurl.error):
                pass
        else:
            try:
                curl.setopt(pycurl.PIPEWAIT, 0)
            except (AttributeError, pycurl.error):
                pass
