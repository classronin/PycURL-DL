# config.py - 批量下载器配置
# 这个文件包含了下载器的所有设置，您可以根据需要修改这些值
# 大多数情况下，您不需要修改默认设置，它们已经过优化
import os

# ========== 下载设置 ==========
# CONCURRENT: 同时下载的文件数量
# 说明：这个值决定了同时可以下载多少个文件
# 建议：如果您有高速网络，可以设置为32-64；如果网络较慢，设置为8-16
# 注意：设置过大的值可能会对服务器造成压力，导致您的IP被限制访问
# 注意：此设置仅对批量模式有效
BATCH_ENGINE = 'multi'
BATCH_NOTIFY = True        # True = 用 CURLMOPT_NOTIFYFUNCTION 通知代替 info_read 轮询（curl>=8.17）   # 'thread' = 3.15t 每文件一线程（默认）；'multi' = 单线程 multi
CONCURRENT = 32

# ========== 整批空闲收尾（批量轴） ==========
# BATCH_QUIET_SECONDS: 连续这么多秒"没有任何文件完成"，整批就收尾。
# 说明：判据落在"整批完成数还在不在涨"，不落在单条连接上 ——
#       libcurl 只给字节数与时间，"服务端收下请求却不回响应头"与"连接已死"在 API 层无法区分，
#       所以单条判死总在赌一个窗口；批级判据只赌"这一批还有没有希望"，不误杀任何一条。
#       收尾时已落盘的字节全部保留，下次同一条命令会把它们 Skip 掉继续。
# 依据：docs/libcurl/opts/CURLOPT_LOW_SPEED_LIMIT.md（libcurl 只有平均速度/时间两个量）；
#       60 这个数与 aria2 `-t, --timeout` 的默认值一致（aria2c.rst:362-365）。设 0 = 关闭。
# 2026-12-10：批量已改为**单条**判死（`stall_guard(..., from_start=True)`，一个文件只活 STALL_TIMEOUT 秒），
#       整批空闲这一层就不需要了，故置 0。要留作兜底再改成非 0 即可。
BATCH_QUIET_SECONDS = 0


# ========== 网页抓取设置 ==========
# SCRAPE_PREFER_LARGE: 是否优先下载 <a> 包裹的大图（原图）
# 说明：当抓取网页图片时，如果图片被 <a> 标签包裹（鼠标悬停会显示链接），
#       启用后将下载该链接指向的图片（通常为大图/原图），否则下载 <img> 的 src 小图。
# 可选值：
#   True = 优先下载包裹链接的大图（默认）
#   False = 直接下载 <img> 的 src 小图
# 建议：保持为 True，可获取更高画质图片。如需临时下载小图，可使用命令行参数 -N 覆盖。
# 注意：此设置仅对网页抓取模式有效，不影响单文件下载和批量范围下载。
SCRAPE_PREFER_LARGE = True

# ========== 批量模式专用设置 ==========
# 以下设置仅对批量模式有效，单文件模式会忽略这些设置

# MAX_RETRIES: 下载失败时的最大重试次数
# 说明：当下载失败时，程序会自动重试的次数
# 示例：
#   0 = 不重试，失败即停止
#   3 = 失败后重试3次（默认）
#   5 = 失败后重试5次
# 建议：保持默认值3，这已经足够大多数情况使用
# 注意：设置过大的值可能会导致失败下载占用过多时间
MAX_RETRIES = 3

# RETRY_DELAY: 重试延迟
# 说明：每次重试之间的等待时间（秒）
# 特点：使用指数退避算法，每次重试的等待时间是上一次的2倍
# 示例：
#   RETRY_DELAY=1，重试间隔为：1秒、2秒、4秒、8秒...
#   RETRY_DELAY=2，重试间隔为：2秒、4秒、8秒、16秒...
# 建议：保持默认值1秒，这样可以快速重试
# 注意：设置过大的值可能会导致重试过程过慢
RETRY_DELAY = 1

# ========== 单文件模式专用设置 ==========
# 以下设置仅对单文件模式有效，批量模式会忽略这些设置

# LIMIT_RATE: 下载速度限制
# 说明：限制下载速度，避免占用全部网络带宽
# 单位：字节/秒（B/s）
# 示例：
#   0 = 不限制速度（默认）
#   1048576 = 1MB/s（约1兆每秒）
#   5242880 = 5MB/s（约5兆每秒）
#   10485760 = 10MB/s（约10兆每秒）
# 建议：如果您需要在下载时进行其他网络活动，可以设置一个合理的限制
LIMIT_RATE = 0

# USER_AGENT: 浏览器标识
# 说明：告诉服务器您使用的是什么浏览器
# 建议：保持默认值，除非您有特殊需求
# 注意：某些网站可能会根据User-Agent限制访问
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

# ========== Cookie管理设置 ==========
# ENABLE_COOKIE: 是否启用Cookie管理
# 说明：启用后，程序会自动保存和发送Cookie，可以保持登录状态
# 建议：如果需要下载需要登录的内容，设置为True
# 注意：Cookie数据存储在data/cookies.db中，会自动备份到data/cookies_backup.db
ENABLE_COOKIE = True

# COOKIE_AUTO_BACKUP: 是否自动备份Cookie数据库
# 说明：启用后，每次Cookie更新时都会自动备份
# 建议：保持为True，可以防止Cookie数据丢失
COOKIE_AUTO_BACKUP = True

# COOKIE_EXPIRE_CHECK: 是否自动清理过期的Cookie
# 说明：启用后，程序启动时会自动清理过期的Cookie
# 建议：保持为True，可以保持Cookie数据库的整洁
COOKIE_EXPIRE_CHECK = True

# ========== HTTP协议设置 ==========
# ENABLE_HTTP2: 是否启用HTTP/2协议
# 说明：启用后，支持HTTP/2的网站会使用HTTP/2协议，下载更快
# 建议：保持为True，可以提升下载速度
# 注意：不是所有网站都支持HTTP/2，不支持时会自动降级到HTTP/1.1
ENABLE_HTTP2 = True

# ENABLE_COMPRESSION: 是否启用压缩支持
# 说明：启用后，程序会自动处理压缩的响应，下载更快
# 建议：保持为True，可以节省带宽和时间
# 注意：大多数现代网站都支持压缩
ENABLE_COMPRESSION = True

# ACCEPT_ENCODING: 声明支持的压缩算法
# 说明：官方 pycurl wheel 内置 brotli 1.2.1，可以带 br；写 libcurl 不支持的算法会报错
# 示例：
#   "gzip, deflate, br" = 默认
#   "gzip" = 只收 gzip
ACCEPT_ENCODING = "gzip, deflate, br"

# ENABLE_CUSTOM_HEADERS: 是否启用自定义请求头
# 说明：启用后，可以使用自定义的HTTP请求头
# 建议：保持为True，可以绕过某些网站的限制
# 注意：程序已经内置了常用的请求头，通常不需要手动设置
ENABLE_CUSTOM_HEADERS = True

# ========== DNS解析设置 ==========
# ENABLE_DNS_CACHE: 是否启用DNS缓存
# 说明：启用后，DNS解析结果会被缓存，减少DNS查询次数
# 建议：保持为True，可以提升下载速度
# 注意：DNS缓存默认5分钟过期
ENABLE_DNS_CACHE = True

# DNS_CACHE_TTL: DNS缓存生存时间（秒）
# 说明：DNS解析结果在缓存中保存的时间
# 建议：保持默认值300秒（5分钟）
# 注意：设置过大的值可能导致DNS更新不及时
DNS_CACHE_TTL = 300

# DOH_URL: 用哪个解析器做名字解析（libcurl 自带 DNS-over-HTTPS）
# 说明：这不是"要不要 DNS"，是"用谁的 DNS"。系统解析器与浏览器解析器给的答案不是同一个。
# 依据：
#   1. 本机火狐 prefs.js 里两行原文：
#        user_pref("network.trr.mode", 2);
#        user_pref("network.trr.uri", "https://mozilla.cloudflare-dns.com/dns-query");
#      effect: 火狐不走系统解析器，把名字 POST 到上面这个 DoH 服务。
#   2. curl 的官方选项 docs/libcurl/opts/CURLOPT_DOH_URL.md：
#      "Pass in a pointer to a URL for the DoH server to use for name resolving"、
#      "curl sends POST requests to the given DNS-over-HTTPS URL"。
#   3. pycurl 已暴露 DOH_URL。
# 注意：DoH 服务器自己的名字仍要用系统解析器找（同一份文档："To find the DoH server itself,
#       which might be specified using a name, libcurl uses the default name lookup function"），
#       必要时用 CUSTOM_DNS 给它钉地址。
# 示例：
#   "https://mozilla.cloudflare-dns.com/dns-query" = 与火狐同一条路（默认）
#   "" = 不用 DoH，回到系统解析器
DOH_URL = ""

# MAX_CONNECTS: 单个句柄的连接池上限
# 说明：批量模式每个线程复用一个句柄，这个值决定该句柄最多缓存几条连接
# 建议：保持默认值10；线程数 × 该值就是进程级并发连接上限
MAX_CONNECTS = 10

# BUFFERSIZE: 接收缓冲字节数（libcurl 默认 16KB）
# 说明：写回调每次拿到这么大一块数据；调大减少回调次数与随机写的 lseek 系统调用。
#       依据 Surge 的 worker_buffer_size 默认 512KB，这里对齐。
BUFFERSIZE = 512 * 1024

# ========== 输出设置 ==========
# OUTPUT_DIR: 默认输出目录
# 说明：指定下载文件的保存位置
# 示例：
#   "" = 空字符串，使用命令行参数指定的目录或当前目录（默认）
#   "D:\Downloads" = 保存到D盘的Downloads文件夹
#   "C:\Users\YourName\Desktop" = 保存到桌面
# 建议：如果您经常下载到同一个位置，可以在这里设置
# 注意：路径中的反斜杠需要双写，如 "D:\\Downloads"
OUTPUT_DIR = ""

# NAMING: 文件命名方式
# 说明：决定下载文件的保存方式和目录结构
# 可选值：
#   "flat": 所有文件保存在同一目录下，只保留文件名（默认）
#   "preserve": 保留URL中的完整目录结构
#   "levels": 保留URL中的最后N级目录结构，N由DIR_LEVELS指定
# 示例：
#   URL: https://example.com/photos/2023/travel/image.jpg
#   flat: 保存为 image.jpg
#   preserve: 保存为 photos/2023/travel/image.jpg
#   levels (DIR_LEVELS=2): 保存为 travel/image.jpg
# 建议：对于大量文件，使用"flat"可以避免目录过深；对于需要保持结构的文件，使用"preserve"
NAMING = "flat"

# DIR_LEVELS: 保留URL中的最后几级目录结构
# 说明：当NAMING设置为"levels"时，此选项决定保留多少级目录
# 示例：
#   URL: https://example.com/a/b/c/image.jpg
#   DIR_LEVELS=1: 保存为 image.jpg
#   DIR_LEVELS=2: 保存为 c/image.jpg
#   DIR_LEVELS=3: 保存为 b/c/image.jpg
# 建议：设置为2-3通常是一个好的选择，既能保持一定的目录结构，又不会过深
# 注意：此选项只在NAMING="levels"时生效
DIR_LEVELS = 2

# ========== 网络与重试 ==========
# CONNECT_TIMEOUT: 连接超时时间
# 说明：建立TCP连接时的最大等待时间（秒）
# 实测：通往Cloudflare等线路会丢掉部分SYN包，靠TCP重传要4~17秒才连上，
#       5~10秒的超时会把这类连接全部判死（表现为大量 ERR28）
# 示例：
#   10 = 10秒超时（线路好时够用）
#   20 = 20秒超时（默认，可容忍2次SYN重传）
#   30 = 30秒超时（链路很差时）
CONNECT_TIMEOUT = 20

# TIMEOUT: 整个下载操作的总时长上限
# 说明：0 = 不限制总时长（推荐），只靠下面的低速判定来掐死死连接
# 示例：
#   0 = 不限制（默认）
#   300 = 5分钟强制中断
# 注意：设成非0会把大文件硬砍掉，不要用总时长控制超时
TIMEOUT = 0

# STALL_TIMEOUT: 停滞判死——从最后一次收到字节起，超过这个秒数就中止当前传输
# 依据：docs/libcurl/opts/CURLOPT_XFERINFOFUNCTION.md
#   - dlnow = "the number of bytes downloaded so far"：有下载 = dlnow 在涨；无下载 = dlnow 停住
#   - 回调在无数据传输时约每秒一次："during slow periods like when nothing is being
#     transferred it can slow down to about one call per second"
#   - "Return 1 from this callback to make libcurl abort the transfer and return
#     CURLE_ABORTED_BY_CALLBACK"：回调返回 1 就是即时中止，不需要平均速度或固定等待
# 取 2 秒：回调约 1 次/秒，连续两次回调 dlnow 不涨（≈2 秒）即可确认连接停了，
# 这是回调频率决定的最短可确认间隔；有数据时哪怕慢，dlnow 也在涨，不算死。
# 单文件与批量共用（configure 全局）。
STALL_TIMEOUT = 2

# SINGLE_STALL_TIMEOUT: 单文件轴的停滞窗口，和批量轴分开（两轴不共享阈值）
# 为什么值得单独一个键：TCP 重传退避本身就是秒级。RFC 6298 的初始 RTO 是 1 秒，连丢就
# 1→2→4→8 翻倍；Windows 的初始 RTO 是 300ms，退避序列 0.3/0.6/1.2/2.4/4.8/9.6。
# 一条正在愈合的连接，字节间隔超过 2 秒是常态，2 秒秒表有误杀风险。
# 但抬到 15 秒实测更糟（booru 那张 131KB：68 秒只到 5.4KB，然后 incomplete），
# 说明这条链路上不是"愈合慢"，是真的没字节。所以默认值与 STALL_TIMEOUT 一致，
# 先失败快、靠 RESUME_FROM 续起来；要放宽就改这里，不动批量轴。
SINGLE_STALL_TIMEOUT = 2

# ========== Cloudflare 边缘选择 ==========
# ENABLE_CF_EDGE: 用 CURLOPT_RESOLVE 把域名钉到一条 RTT 更低的边缘地址
# 依据：docs/libcurl/opts/CURLOPT_RESOLVE.md —— "This option effectively populates the DNS
# cache with entries for the host+port pair"，只在进程内、只在 handle 上生效，
# 不写 hosts、不改系统 DNS、不起服务。
# 为什么：小文件的高延迟是 RTT 的乘法（booru 的 cf-ray 在 LAX，conn 0.24s / ttfb 1.80s），
# 把边缘换近比给小文件多开连接更靠谱（aria2/Surge 都不给小文件分段）。
# 为什么默认关：实测这台机器上把 booru 的地址钉死反而打死连接 ——
#   不钉：conn 0.336s，PRIMARY_IP=104.21.58.170，通
#   钉到同一个 104.21.58.170：curl 28 Connection timed out
#   钉到另一个 A 记录 172.67.162.77：curl 28
# 同一时刻 aliyun / cloudflare.com 钉 IP 都正常（0.008s / 0.241s），所以不是 RESOLVE 用法错，
# 是这条出口对 booru 这个域名的直连行为特殊。默认关，要试就把下面打开并填 CF_EDGE_IPS。
ENABLE_CF_EDGE = False

# CF_EDGE_IPS: 额外候选地址。留空且 ENABLE_CF_EDGE=True 时不做任何探测（只剩站点自己的 A 记录，挑了等于没挑）
# 想主动换边就往里填（同一 CF 边缘通常有多个 anycast 地址）
CF_EDGE_IPS = []

# CF_EDGE_MARGIN: 候选必须比基线快到这个比例才钉（0.75 = 快 25% 以上），钉错比不钉更糟
CF_EDGE_MARGIN = 0.75

# CF_EDGE_TIMEOUT: 单个候选的握手上限（秒）。全部候选在同一个 multi 里并行量，总耗时≈1 个 RTT
CF_EDGE_TIMEOUT = 1.0

# ========== 单文件分段下载（Surge 式 Large chunks + HealthCheck）==========
# 依据：E:\source\github.com\SurgeDM\Surge 的 docs/OPTIMIZATIONS.md 与
#       internal/config/settings.go 的默认值（min_chunk_size=2MiB、slow_worker_threshold=0.3、
#       slow_worker_grace_period=5s、stall_timeout=3s）。
# 说明：只对“从零开始的较大单文件”生效（批量模式与续传不经过这里）；服务器不支持 Range
#       或文件太小会自动回落到单连接，无需手动切换。

# ENABLE_SEGMENT_DOWNLOAD: 单文件是否启用多连接分段
# True = 启用（默认）；False = 一律走单连接
ENABLE_SEGMENT_DOWNLOAD = True

# SEGMENT_CONNECTIONS: 单个文件最多用多少条连接分段（上限，起步是 round(sqrt(sizeMB))）
# 上限 16：Surge getInitialConnections 用 round(sqrt(sizeMB))，PerHostMax=64 / 默认
# MaxConnectionsPerHost=32（internal/config/settings.go:212），226MB→15 条、126MB→11 条；
# 硬写 8 会把 226MB 的 whl 压到 8 条（8→15 约是 2 倍差）。这是”单文件内部并行”，
# 与批量模式的 CONCURRENT（文件间并行）是两个维度。
SEGMENT_CONNECTIONS = 16

# MIN_CHUNK_SIZE: 单段最小字节数（Surge min_chunk_size 默认 2MiB）
# 太小会让段数变多、Range 请求开销吃掉提速收益
MIN_CHUNK_SIZE = 2 * 1024 * 1024

# SEGMENT_MIN_SIZE: 文件小于这个字节数时不分段
# 分段要先做一次 Range 探测，小文件单连接反而更快，所以设 4MiB 门槛
SEGMENT_MIN_SIZE = 4 * 1024 * 1024

# SLOW_WORKER_THRESHOLD: 某段速度低于均值×此比例就重启它（Surge slow_worker_threshold 默认 0.3）
SLOW_WORKER_THRESHOLD = 0.3

# SLOW_WORKER_GRACE: 段启动后多少秒内不做慢速判定，避免刚握手就被误杀（Surge 默认 5s）
SLOW_WORKER_GRACE = 5

# PROGRESS_INTERVAL: 进度条更新间隔
# 说明：进度条刷新的时间间隔（秒）
# 示例：
#   0.5 = 每0.5秒刷新一次（更频繁，但可能影响性能）
#   0.8 = 每0.8秒刷新一次（默认，平衡性能和响应速度）
#   1.0 = 每1秒刷新一次（更省资源，但响应较慢）
# 建议：保持默认值0.8秒，这已经提供了良好的用户体验
# 注意：设置过小的值可能会增加CPU使用率
PROGRESS_INTERVAL = 0.8

# SPEED_SMOOTHING: 速度平滑系数
# 说明：控制下载速度显示的平滑程度，值在0-1之间
# 工作原理：使用指数移动平均算法平滑速度显示
# 示例：
#   0.1 = 非常平滑，但响应慢（速度变化不明显）
#   0.3 = 适中平滑，响应较快（默认）
#   0.5 = 较少平滑，响应很快（速度波动明显）
# 建议：保持默认值0.3，这提供了平滑和响应的良好平衡
# 注意：如果不喜欢速度波动，可以减小此值；如果希望看到实时速度，可以增加此值
SPEED_SMOOTHING = 0.3

# ========== 代理设置 ==========
# PROXY: 代理服务器地址
# 说明：通过代理服务器进行下载，可以用于突破网络限制
# 格式示例：
#   "" = 不使用代理（默认）
#   "http://127.0.0.1:8080" = 使用本地HTTP代理
#   "socks5://127.0.0.1:1080" = 使用本地SOCKS5代理
#   "http://user:pass@proxy.example.com:8080" = 使用需要认证的代理
# 建议：如果您需要通过代理下载，请在此设置代理地址
# 注意：代理可能会降低下载速度，请确保代理服务器稳定
PROXY = ""

# PROXY_AUTH: 代理认证信息
# 说明：如果代理服务器需要用户名和密码，在此设置
# 格式： "用户名:密码"
# 示例：
#   "" = 不需要认证（默认）
#   "myuser:mypassword" = 使用用户名myuser和密码mypassword
# 建议：只有在代理需要认证时才设置
# 注意：密码会以明文形式保存在配置文件中，请注意安全
PROXY_AUTH = ""

# PROXY_TYPE: 代理类型
# 说明：指定代理服务器的类型
# 可选值：
#   "" = 自动根据PROXY URL判断（默认）
#   "http" = HTTP代理
#   "https" = HTTPS代理
#   "socks4" = SOCKS4代理
#   "socks5" = SOCKS5代理
# 建议：保持为空，让程序自动判断
# 注意：如果自动判断失败，可以手动指定代理类型
PROXY_TYPE = ""

# CUSTOM_DNS: 自定义域名 → IP 映射
# 说明：写在这里的域名不再走系统DNS，直接通过 CURLOPT_RESOLVE 固定到指定IP（http/https 两个端口都会写）
# 示例：
#   {} = 不使用（默认）
#   {"example.com": "93.184.216.34"} = example.com 固定走该IP
# 注意：IP写错会直接连不上；域名大小写不敏感
CUSTOM_DNS = {}

# ========== GitHub 镜像队列 ==========
# USE_GITHUB_MIRROR: 是否对GitHub链接使用镜像加速
# 说明：启用后，GitHub文件的下载会通过镜像服务器进行，提高下载速度
# 可选值：
#   True = 使用镜像（默认）
#   False = 不使用镜像
# 建议：如果您在中国大陆，建议保持为True
# 注意：镜像服务器可能会偶尔不可用，如果遇到问题可以尝试关闭
USE_GITHUB_MIRROR = True

# GITHUB_MIRRORS: GitHub镜像服务器列表
# 说明：程序会按顺序尝试这些镜像服务器，直到成功为止
# 示例：
#   "https://ghfast.top/" = ghfast.top镜像
#   "https://ghproxy.net/" = ghproxy.net镜像
#   "https://gh-proxy.com/" = gh-proxy.com镜像
# 建议：保持默认列表，这些镜像通常比较稳定
# 注意：您可以添加或删除镜像，但请确保镜像服务器可靠
GITHUB_MIRRORS = [
    "https://gh-proxy.com/",
    "https://ghproxy.net/",
    "https://ghfast.top/",
]

# ENABLE_MIRROR_AUTO_SWITCH: 是否启用镜像自动切换
# 说明：启用后，当一个镜像服务器失败时，会自动尝试下一个镜像
# 可选值：
#   True = 自动切换（默认）
#   False = 不自动切换
# 建议：保持为True，这可以提高下载成功率
# 注意：如果所有镜像都失败，程序会尝试直接连接GitHub
ENABLE_MIRROR_AUTO_SWITCH = True

# ========== HuggingFace 镜像 ==========
# USE_HF_MIRROR: huggingface.co 是否替换为 hf-mirror.com（国内镜像）
# 说明：hf-mirror.com 是 HuggingFace 的国内镜像，只换域名、路径不变
USE_HF_MIRROR = True

# HF_MIRROR_HOST: huggingface.co 替换成的镜像域名
HF_MIRROR_HOST = "hf-mirror.com"

# ========== Blender 镜像 ==========
# USE_BLENDER_MIRROR: download.blender.org/release/* 是否改走 mirrors.aliyun.com/blender/release/*
# 依据（实测 + 挑战页原文）：download.blender.org 由 Cloudflare managed challenge 保护
# （挑战页 _cf_chl_opt 里 cType:'managed'、cvId:'3'），这一档不是 jschl 那种拼字符串的题，
# 它要浏览器环境（DOM/WebCrypto/WASM）跑 CF 自己的 orchestrate 脚本才发 cf_clearance。
# 裸 pycurl 即使注入浏览器缓存的 cf_clearance 也是 403（cookie 与出口 IP/UA 成对绑定）。
# 阿里云镜像同一 release 树、支持 Range（206），实测 0.39s 拿到首字节。
USE_BLENDER_MIRROR = True

# BLENDER_MIRROR_ROOT: 镜像根，路径保持 /release/... 不变
BLENDER_MIRROR_ROOT = "https://mirrors.aliyun.com/blender"

# ========== 高级优化 ==========
# OVERWRITE: 是否强制覆盖已存在文件
# 说明：决定当文件已存在时的行为
# 可选值：
#   True = 覆盖已存在的文件，重新下载
#   False = 跳过已存在的文件，不重新下载（默认）
# 工作原理：
#   当设置为True时，即使文件已存在且完整，也会重新下载
#   当设置为False时，如果文件已存在且完整，会跳过下载
# 建议：保持为False，这样可以节省时间和带宽
# 注意：如果您需要确保文件是最新的，可以设置为True
OVERWRITE = False

# ========== 浏览器指纹（curl_cffi / curl-impersonate）==========
# IMPERSONATE: 单文件模式先换一身浏览器握手再连；空字符串 = 完全关，一切照旧
# 说明：有些站的失败在握手阶段就结束了（HTTP 层根本没到），换地址、换分区都没用，
#       能换的只剩 ClientHello 的固定组合，也就是 JA3 / Akamai 指纹。
#       依据 curl_cffi 文档 docs/impersonate/fingerprint.rst:5-16 与 targets.rst:4-7：
#       浏览器版本只在指纹变化时才新增目标，所以本机 Firefox 162 用 firefox160，
#       再把自己的 UA 报成 162 —— 这是文档给的做法。
#       注意 targets.rst:107-108：firefox160 没有 HTTP/3 指纹，只走 HTTP/2。
#       faq.rst:78-83：这个库不改 JavaScript 指纹，要跑 JS 的人机校验它不解决。
# 可选值：
#   "firefox160" = 开启（默认，与你浏览器同一支）
#   ""           = 关闭，全部走 pycurl 原来的路
IMPERSONATE = "firefox160"

# ========== Cloudflare 人机校验（cf_clearance）==========
# ENABLE_CF_CLEARANCE: 被 Cloudflare 拦截时，是否自动复用 Firefox 里已有的通行 cookie
# 说明：Firefox 的 cookie 是明文存在 cookies.sqlite 里的，直接读即可，不启动浏览器、不弹窗。
#       要求：你平时用 Firefox 打开过那个站（一次就够），站点的 cf_clearance 存在浏览器里。
#       cf_clearance 只对“签发给它时的 User-Agent”有效，所以程序会同时按 Firefox 版本拼出同一个 UA。
# 可选值：
#   True = 开启（默认）
#   False = 关闭，遇到拦截只报告
ENABLE_CF_CLEARANCE = True

# ========== Cloudflare 落地边缘 ==========
# CF_USER_AGENT: 手动指定 UA，留空则按 Firefox 版本自动生成
# 说明：只有在“Firefox 升级后旧 cookie 还没刷新”或特殊 UA 时才需要手填
CF_USER_AGENT = ""

# ========== 下载模式说明 ==========
# 程序现在支持两种完全独立的下载模式：
# 
# 1. 批量模式：
#    - 触发条件：URL包含范围标记 [start-end]，如 https://example.com/image[1-100].jpg
#    - 特点：严格检查HTTP状态码，避免写入无效文件
#    - 行为：不保留部分文件，快速失败，不进行断点续传
#    - 进度显示：[已完成/总数] 百分比 速度 剩余时间
#    - 适用场景：下载大量文件，需要快速识别无效资源
#
# 2. 单文件模式：
#    - 触发条件：URL不包含范围标记，如 https://example.com/video.mp4
#    - 特点：强大的断点续传能力，保留部分文件
#    - 行为：保留部分文件以便续传，更多重试机会
#    - 进度显示：已下载/总大小 百分比 速度 剩余时间
#    - 适用场景：下载单个大文件，需要应对网络不稳定
#
# 注意：程序会根据URL是否包含范围标记自动选择模式，无需手动配置
