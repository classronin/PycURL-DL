
### PycURL-DL

基于 PycURL 的高性能图片批量下载工具，支持 GitHub 镜像加速、Referer 伪装，内含 Windows 免编译 DLL。

---


网页图片批量下载功能简要：
- 自动识别：URL不以常见文件扩展名结尾时，自动进入网页抓取模式
- 命令格式：c.bat <URL> [目录名] [格式过滤]
- 目录名：可选，省略时自动从URL路径末段生成
- 格式过滤：可选，只能写图片扩展名（webp/jpg/png等），只下载该格式
- 图片提取优先级：鼠标悬停的<a>链接（大图）> srcset最大尺寸 > src

---

## 安装
```
git clone https://github.com/classronin/PycURL-DL
cd PycURL-DL
uv venv --python 3.15t
uv pip install -r requirements.txt
```


## 外部调用脚本 C.bat 用作 PATH
```
@echo off
chcp 65001 >nul
uv run --project "%SCRIPTS%\PycURL-DL" "%SCRIPTS%\PycURL-DL\main.py" %*
```

---

## 批量下载
```
c <URL>
c https://images/pic[001-100].jpg            # 批量范围下载
c https://images/pic[001-100].jpg 目录       # 批量范围下载 创建目录
c https://images/pic[001-100].jpg "目录"     # 批量范围下载 创建目录
```

## 单文件下载
```
c <URL>
c <URL> "重命名"
c https://example.com/video.zip            # 下载单个文件：video.zip （无创建目录）
c https://example.com/video.zip 重命名      # 下载单个文件并且重命名：重命名.zip
c https://example.com/video.zip "重命名"    # 下载单个文件并且重命名：重命名.zip
```

## 网页抓取
```
c <URL>
c <URL> "重命名"
c https://example.com/image            # 批量下载文件并创建目录：image
c https://example.com/image  目录      # 批量下载文件并重命目录：目录
c https://example.com/image  "目录"    # 批量下载文件并重命目录：目录
```


### 网页图片批量下载功能简要：
- 自动识别：URL不以常见文件扩展名结尾时，自动进入网页抓取模式
- 命令格式：c.bat <URL> [目录名] [格式过滤] [可选参数]
- 目录名：可选，省略时自动从URL路径末段生成
- 格式过滤：可选，只能写图片扩展名（webp/jpg/png等）


- 图片提取优先级：默认 <a>包裹链接 > srcset最大尺寸 > src；使用 -N 后直接取 src
- 示例：

```
c.bat https://xxx/images                    # 默认优先大图
c.bat https://xxx/images "我的图像" webp -N  # 下载小图，只取webp
c.bat https://xxx/images -N -c 8
```

- 可选参数：
```
	--output, -o <目录> 指定输出目录（优先级最高）
	--concurrent, -c <数量> 并发线程数
	--no-resume 禁用断点续传（仅单文件模式）
	-N 禁用跟随大图（即直接下载<img>的小图，不优先取<a>包裹的链接）
```


---

## 可选参数
```
--output, -o 指定输出目录
--concurrent, -c 临时覆盖并发数
示例
c "https://.../pic[1-10].jpg" -o "D:\downloads" -c 16
```

---

## 配置文件 config.py

### 下载设置
```
# ========== 下载设置 ==========
CONCURRENT = 32               # 并发任务数（建议 4~16）
RESUME = True                 # 断点续传（True/False）
LIMIT_RATE = 0                # 全局限速（字节/秒），0 表示不限速
USER_AGENT = "Mozilla/5.0..." # 自定义 User-Agent
```

###  网页抓取模式：是否优先下载 <a> 包裹的大图
```
SCRAPE_PREFER_LARGE = True
```

### Cookie管理设置
```
ENABLE_COOKIE = True          # 是否启用Cookie管理（保持登录状态）
COOKIE_AUTO_BACKUP = True     # 是否自动备份Cookie数据库
COOKIE_EXPIRE_CHECK = True    # 是否自动清理过期的Cookie
```

### HTTP协议设置
```
ENABLE_HTTP2 = True           # 是否启用HTTP/2协议（下载更快）
ENABLE_COMPRESSION = True     # 是否启用压缩支持（节省带宽）
ENABLE_CUSTOM_HEADERS = True  # 是否启用自定义请求头
```

### DNS解析设置
```
ENABLE_DNS_CACHE = True       # 是否启用DNS缓存
DNS_CACHE_TTL = 300           # DNS缓存生存时间（秒）
```

### 输出设置
```
OUTPUT_DIR = ""               # 默认输出目录（空 = 当前目录）
NAMING = "flat"               # 文件命名方式：
                              #   "flat"     - 所有文件平铺在输出目录
                              #   "preserve" - 保持 URL 完整目录结构
                              #   "levels"   - 保留 URL 最后 N 层目录
DIR_LEVELS = 2                # 当 NAMING = "levels" 时，保留的层数
```

### 网络与重试
```
MAX_RETRIES = 3               # 失败重试次数
CONNECT_TIMEOUT = 30          # 连接超时（秒）
TIMEOUT = 60                  # 传输超时（秒）
PROGRESS_INTERVAL = 1.0       # 进度刷新间隔（秒）
OVERWRITE = False             # 是否覆盖已存在的完整文件
```

### GitHub 镜像（可选）
```
USE_GITHUB_MIRROR = True      # 对 github.com 链接自动添加镜像前缀
GITHUB_MIRRORS = [            # 镜像列表，按顺序尝试
    "https://gh-proxy.com/",
    "https://ghfast.top/",
]
```

---

## 新功能说明

### Cookie管理
- 自动保存和发送Cookie，保持登录状态
- Cookie数据存储在`data/cookies.db`中
- 自动备份到`data/cookies_backup.db`
- 自动清理过期的Cookie
- 对内存和性能影响极小

### HTTP/2支持
- 自动使用HTTP/2协议（如果服务器支持）
- 下载速度更快
- 不支持时自动降级到HTTP/1.1

### 压缩支持
- 自动处理压缩的响应
- 节省带宽和时间
- 大多数现代网站都支持

### 自定义请求头
- 内置常用请求头
- 可绕过某些网站的限制
- 通常不需要手动设置

### DNS缓存
- DNS解析结果会被缓存
- 减少DNS查询次数
- 提升下载速度


