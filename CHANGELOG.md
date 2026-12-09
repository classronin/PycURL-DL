# 变更记录

原则：每一条都写明**依据**（源码/文档/RFC），不写"看起来更好"。依据指向
`E:\source\github.com\...` 下的仓，或 `main.py`/`config.py` 里的注释。

---

## 2026-12-09 · 尾巴塌方的三个机制（全部对着源码改）

现象：进度到 90% 后速度掉到几 KB/s，而 Surge 同 URL 直线到 100%。

### 修的：`last_gain_t` 只在 `_start` 里赋值，写数据时从不刷新

判据退化成"这一段启动满 25 秒"，而不是"25 秒没有字节"。11~24 条连接在第 25 秒
被一起杀掉重连，形成锯齿；尾巴只剩一两条时，每条按固定周期自杀重连，速度掉到 KB/s。

依据：`Surge/internal/strategy/concurrent/worker.go:503-507`

> CONTINUOUS HEALTH KEEPALIVE: Update LastActivity directly off the TCP socket
> instead of waiting for the buffer to completely fill and hit disk. This prevents
> the Health Monitor from killing workers on slightly slower networks.

Surge 在读 socket 拿到字节的那一刻刷新存活时刻。现在 `writer` 里每次写成功就刷新
`seg.last_gain_t`。

### 改的：连接数不再硬写，照抄 Surge 的平方根策略

`Surge/internal/strategy/concurrent/downloader.go:82-137 InitialConnectionCount`：

```
sizeMB  := float64(fileSize) / MiB
workers := int(math.Round(math.Sqrt(sizeMB)))
上限 max_connections_per_host（默认 16），再按 fileSize/MinChunkSize(2MiB) 收紧
```

126.71MB → 11 条。硬上 24 条时源站只服务得了其中一部分，6~8 条连接 25 秒拿不到
一个字节（排队），被 watchdog 杀掉重连再排队尾，40 秒后整体从 2~4MB/s 塌到 0.03MB/s。
`_conn_count()` 实现该策略，`SEGMENT_CONNECTIONS` 改为上限 16。

### 改的：小洞按洞大小发 Range，源站几乎不流

只剩最后一段时，每次重连只拿回约 8KB 就再停住，95 秒才挪 80KB。原因是重发的是
几 KB 的 Range。现在 `RESUME_SPAN`(2MB)：重发某段时请求起点向前扩到 `end-2MB`，
让源站有足够长的流可发；重复写的是同一 URL 同一区间的相同字节，覆盖无害。
`writer` 改成按"请求内绝对位置 `pos`"写，进度只认落在 `[start,end)` 的新高点，
重写的前置字节不重复计数。

### 停滞阈值分档

`SEGMENT_STALL_TIMEOUT=25`（连接多，源站排队是常态）、
`SEGMENT_STALL_TIMEOUT_LOW=8`（活动连接 ≤4，没有队可排，长时间没字节就是真死）。

### 实测（DevSidecar-2.3.5-x64.zip 132,861,859B，11 连接）

| 阶段 | 结果 |
|---|---|
| 改前 | 215.3s，最后 80KB 花了 95 秒 |
| 改后 | 177.3s，最后 0.6MB 只花 7 秒 |
| 产物 | 132,861,859 字节，逐字节对齐源站 |
| 对照 Surge（同时段） | 125.8s |

剩余差距来自 gh-proxy 自身的中段抖动（实测 0.11~1.75MB/s 之间跳），不是引擎判死。

---


现象：同一 URL 同一时段，Surge `-c 16` 稳定 3~4MB/s，本项目只有 0.5~1.5MB/s 且时快时慢。

### 修的：`_Segmented._last_total_t` / `_last_health` 用 0.0 初始化（致命）

`time.monotonic()` 是开机以来的秒数（几千到几百万）。`_watchdog` 首次调用时：

```
now - self._last_health < 1.0      # now(数千) - 0 < 1  → 假，节流失效，第一拍就执行
total > self._last_total           # 总进度还是 0 → 假
elif now - self._last_total_t > SEGMENT_GIVEUP(120)   # 数千 - 0 > 120 → 恒真
    → stalled = True; fallback = True
```

结果是：**多段引擎刚启动就把自己判成"整单 120 秒没涨"，立刻 fallback，
整单退回单连接。**分段代码从来没真正并行跑过，所以实测一直贴着单连接速度。

修正：`__init__` 里两个时间戳都用 `time.monotonic()` 初始化。

### 修的：`_probe` 的 `TIMEOUT=3` 与实测首字节往返撞车（严重）

实测 gh-proxy 的 `Range: 0-0` 响应头往返在 1.0~4.1 秒之间抖：

```
T=3  # 1.38s OK  3.01s 超时  2.12s OK  2.27s OK  1.33s OK  3.00s 超时   → 4/6
T=10 6/6 通过；T=20 6/6 通过
```

超时原文 `(28, 'Operation timed out after 3009 ms with 0 bytes received')`。
probe 一失败 `try_segment` 就返回 `None`，`fetch()` 静默走单连接——
这是"时好时坏"的第二个来源。改为 `HEADER_TIMEOUT`（10s），与
`core/download.py` 的 `remote_size()` 保持一致。

### 改的：关掉相对慢速判据（Surge 0.3 倍阈值照搬会反噬）

`SLOW_WORKER_THRESHOLD: 0.3 → 0.0`。实测（18 秒，16 连接）：

```
t= 6s  0.62MB  {'slow segment': 13}
t= 9s  2.82MB  {'slow segment': 14}
t=12s  7.51MB  {'slow segment': 25}
```

grace 5 秒一到就把 13~16 条连接全杀一遍。Surge 敢这么判是因为它重开请求便宜；
gh-proxy 每次重新发 Range 要重付 1~6 秒首字节 + 一次 TCP/TLS 握手，杀掉就是净亏。
只保留"一个字节都不写"的绝对停滞判据。

### 改的：`SEGMENT_STALL_TIMEOUT: 15 → 25`

16 段并发时源站会排队，15 秒就把仍在排队的段判死。

### 改的：`SEGMENT_CONNECTIONS: 16 → 24`

裸 pycurl 同段 20 秒对照（`PIPE_NOTHING`，h1.1，各持一段 Range）：

| 连接数 | 20 秒平均 |
|---|---|
| 8 | 1.65 MB/s |
| 16 | 1.14 MB/s |
| 24 | **2.52 MB/s**（稳态 2.3）|

镜像对每条连接单独限速约 100~150KB/s，聚合速度跟连接数走。

### 实测（同一时段背靠背，DevSidecar-2.3.5-x64.zip 132,861,859B）

| 轮次 | 耗时 |
|---|---|
| Surge `-c 24` | 51.1s（幸运窗口）|
| 本项目 `-c 24` | 125.5s |
| Surge `-c 24` | 125.8s |

修复前同一 URL 是 `Done in 4m43s` / `5m21s`。现在与 Surge 持平，剩余抖动来自 gh-proxy。

### 记录的坑：`part.stat().st_size` 不能当进度

分段写入用 `lseek` 随机写，`.part` 是稀疏文件。下到 124MB 偏移的第 24 段只写了几百
KB，文件 `st_size` 就已经是 124MB。进度只能按 `sum(seg.offset - seg.start)` 汇总
（`_draw` 已经是这么算的）。

---


### 修的：`_probe` 把 206 的 Content-Length 当成文件总长（严重回归）

`_probe` 用 `Range: bytes=0-0` 探测，为了不等 body，加了"拿到长度头就停"。
但 206 响应里 `Content-Length` 是**本段长度**，0-0 探测时就是 `1`。
结果 `_probe` 返回 `(True, 1)`，`1 < SEGMENT_MIN_SIZE(4MB)` → **分段永久关闭**，
所有下载退化为单连接（实测 0.2~0.5 MB/s）。

修正：206 只认 `Content-Range` 的 `*/len`；只有 200 才用 `Content-Length`。

修复后同一 URL：单连接 0.22 MB/s → 9 段并行 1.5 MB/s。

### 修的：416 判据太松

原逻辑"本地比远端长就 truncate 到远端长度然后算完成"。远端换了文件时，
这把别人的内容截断后当成你的文件。判据改为 **`Content-Range: */len` 的 len
必须等于本地 offset**，不等就作废 `.part` 重下。

同时 416 不再拿 `Content-Length` 当资源长度（那是错误页长度）。

依据：RFC 9110 §15.5.16、§14.4；curl 8.24 `lib/http.c`
`http: check remote size on resume after 416`（`remote file size differs from offset`
→ `CURLE_RANGE_ERROR`）。

### 修的：心跳在"从未收到字节"时永不启动

原 `stall_guard` 只在 `dlnow` 涨过之后才置 `active`。服务器接受连接但永不响应时，
`active` 恒为 `None`，回调永远返回 0 → 无限挂（实测曾挂 4 分钟）。

现在两段判死：
- 响应头未到（`dltotal == 0`）→ `HEADER_TIMEOUT`（10s）
- 响应头已到但不出字节 → `STALL_TIMEOUT`（2s）

`CONNECTTIMEOUT` 只管到连接建立，管不到"已连接、等响应"，所以必须单独有这一段。
依据：`docs/libcurl/opts/CURLOPT_XFERINFOFUNCTION.md`、`CURLOPT_CONNECTTIMEOUT.md`。

### 修的：`CURLE_RANGE_ERROR(33)` 被当成普通错误重试

`docs/libcurl/libcurl-errors.md`：33 = "The server does not support or accept
range requests."。原来当普通错误重试，offset 越试越大，永远 33。
现在作废 `.part` 从 0 重来一次。

### 修的：传输异常时不看状态码

403 响应的 body 卡住会触发 stall(42)，异常路径直接重试，`.part` 里留下半个
HTML 错误页，下一轮带 Range 撞 33。现在异常路径也读 `RESPONSE_CODE`，
4xx 立即判死并删 `.part`；`judge()` 里 4xx 也一律作废 `.part`。

### 修的：`_Segmented.run()` 中止时返回 None

`None` 在 `try_segment` 里表示"不可分段"，调用方会从 0 单连接重下，
等于用户按了中止反而又跑一遍。现在返回 `Result(False, 'aborted')`。

### 修的：`prepare()` 吞掉 header 回调的返回值

包装层固定 `return len(line)`，任何"头够了就停"的探测都失效。
现在透传，`None` 才按 `len(line)` 处理。

### 修的：内部探测漏进度条

`remote_size`、`_probe` 会往 stderr 打 curl 内置进度条。都加 `NOPROGRESS=1`。

---

## 实测：与 Surge 的对比（同一 URL、同一时段）

URL：`https://gh-proxy.com/github.com/docmirror/dev-sidecar/releases/download/v2.3.5/DevSidecar-2.3.5-x64.zip`（126.7MB）

| 工具 | 连接 | 速度 |
|---|---|---|
| 本项目单连接 | 1 | 0.22 MB/s |
| 本项目分段 | 8~9 | 1.50 MB/s |
| 本项目分段 | 16 | 1.41 MB/s |
| 本项目分段 | 32 | 1.91 MB/s |
| Surge `-c 8` | 8 | 1.6 MB/s（12s 下 14MB） |

结论：**当前持平**。用户先前看到的 4MB/s 是链路状态更好的时段。

8→16→32 连接收益递减（1.5→1.41→1.91），说明瓶颈在链路总量，不在并发数。

### 唯一真实技术差异：HTTP/2

Surge `internal/service/http_client.go`：

```go
ForceAttemptHTTP2: true,
MaxIdleConns:      100,
IdleConnTimeout:   90 * time.Second,
```

本项目的 libcurl 8.23.0 构建**不含 HTTP2**（`pycurl.HTTP_VERSION_2` 不存在）。
h1.1 只能靠多连接堆叠，h2 可以在一条连接上多流并发。

这一项无法在应用层补偿，只能换带 nghttp2 的 libcurl 构建。

### Surge 有但本项目未实现：StealWork

`internal/strategy/concurrent/worker.go` `StealWork()`：空闲 worker 找"剩余最多"
的活动任务，把剩余量切一半（4KB 对齐）自己接下。

本项目靠 `_health_check()` 把慢段作废、放回 pending，由先完成的段取走。
语义接近但不同：Surge 的快连接**继续用已证明快的连接**干活，
本项目是重开连接。

在 126MB 这个量级上没有实测收益（8 段已与 Surge 持平），暂不实现。
若将来出现"部分段停滞、链路仍有余量"的场景再补。

---

## 2026-12-09 · B 站支持

`core/bilibili.py`。依据 BBDown 1.6.3 源码，不凭记忆：

| 行为 | 出处 |
|---|---|
| `x/web-interface/view` 取 title/aid/`pages[].cid`，分P 就是 pages | `Core/Fetcher/NormalInfoFetcher.cs` |
| `x/player/wbi/playurl`，`w_rid = md5(query + mixinKey)`，`fnval=4048` 才给 DASH | `Core/Parser.cs` WbiSign / GetPlayJsonAsync |
| mixinKey = nav 的 `img_url`/`sub_url` 文件名拼 64 字符后按 32 位索引表重排 | `BBDown/BBDownUtil.cs` GetMixinKey |
| 番剧走 `pgc/view/web/season`，返回在 `result` 而非 `data`，且不做 WBI 签名 | `Core/Fetcher/BangumiInfoFetcher.cs`、`Core/Parser.cs` |
| 选流跳过带端口的 PCDN 地址 | `Core/Parser.cs` `BaseUrlRegex = "http.*:\d+"` |
| 音视频分别下载后 `ffmpeg -c copy` 合并 | `BBDown/BBDownMuxer.cs` |

字节传输全部复用 `core/download.fetch`，因此自动继承分段、心跳、续传、账本。
Cookie 从 Firefox `cookies.sqlite` 直读（已有 `SESSDATA`），无需手动登录。

---

## 此前已定的规则（备忘）

| 规则 | 依据 |
|---|---|
| 续传只发 Range，服务器回 200 说明忽略 Range，作废 `.part` | `CURLOPT_RESUME_FROM.md` |
| 416 = 起点越界；`*/len == offset` 才算完整 | RFC 9110 §15.5.16 |
| 批量走单线程 CurlMulti（perform + select + info_read） | `libcurl-multi.md` |
| 无 c-ares 时用 `CURLOPT_RESOLVE` 预填 DNS，避免阻塞 multi | `libcurl-multi.md` BLOCKING |
| 分段：chunk = size/conn，clamp 到 `MIN_CHUNK_SIZE`，4KB 对齐 | Surge `calculateChunkSize()` |
| 慢段 <0.3×均值且超 5s 宽限才作废 | Surge `health.go` |
| 账本 `SHA256SUMS` 格式，外置到 `%LOCALAPPDATA%\PycURL-DL\ledger\` | coreutils `src/cksum.c` |
| 镜像只对 github.com 生效，gh-proxy.com 优先 | 用户要求 |
| `huggingface.co` → `hf-mirror.com` | 用户要求 |
| CLI 输出全英文，无中文 | 用户要求 |

---

## 2026-12-09 · 单文件模式重做成 core/single_downloader.py

- 删掉自造的 core/engine.py、core/control.py，逻辑合并进 core/single_downloader.py（沿用项目原有模块名）。
- config.py、core/download.py 回退到快照；只留 download.py 三行调用点改为 single_downloader。
- core/concurrent.py 原样保留在盘上，不再被调用。
- 结构照 Surge：ound(sqrt(sizeMB)) 起步、block 对齐切分、StealWork 偷尾部、stop_at 收笔。
- 持久化照 aria2：.part.pcdl 只存 TOTAL LENGTH + 16KiB bitfield，不存 URL/凭证。
- 判死交给 libcurl：LOW_SPEED_LIMIT=32KB/s + LOW_SPEED_TIME=15s（lib/progress.c:130-169）。
- 修掉的确定性 bug：holes() 不含在飞区间导致 11 条连接被派到同一段（_subtract 扣除）；
  multi 默认开多路复用把 11 条连接并成一条（lib/multi.c:266，用 M_PIPELINING=PIPE_NOTHING 关掉）。
- 旧的单连接残片（无 .pcdl）不再被删：	ry_segment 直接返回 None 交给单连接续传。
- 验证：132,861,859 字节逐字节对齐，.pcdl 完成后自动清除。

---

## 2026-12-09 · 去掉 .part（内容直接写目标文件）

- download.py: esolve_paths() 只返回一个路径；_finish() 不再 os.replace 自己；_already_have() 改看 <name>.pcdl
- .pcdl 存在时禁止走单连接续传（稀疏 st_size 会被当 offset 发 416，judge 会误判 done）
- concurrent.py、multi.py、media_downloader.py 里所有 .part 生成与改名一并删除
- 代码中已无 .part 字符串（仅剩 B 站字段 pages[].part 与 str.partition 两处假命中）
- 验证：132,861,859 字节对齐，目录里只剩成品

## 2026-12-09 批量驱动试改 socket_action + assign（否决，已回退）

原话依据：pycurl/src/multi.c:1039-1069 `do_multi_socket_action` 就是 curl_multi_socket_action。

做法：`multi.socket_action(-1,0)` 先踢一次 → `fdset()` 取 fd → 自己 select → 对就绪 fd 调
`socket_action(fd, CSELECT_IN/OUT/ERR)`，去掉 perform() 和 select(1.0)。

实测（hentaidad 71 张 / 8 张）：`fdset()` 自始至终只返回同一组 fd 且全在 wlist，
对就绪 fd 连续调用 socket_action 后 fd 集合不变，连接挂到 CONNECTTIMEOUT → `curl 28`。
71/71 全灭（OK:0 Fail:61），8 张里 6 张 20 秒超时。

结论（源码层面）：
1. libcurl 的 socket 事件模型要求 multi 的 CURLMOPT_SOCKETFUNCTION 回调自己重新注册 poll
   （multi.c:757-758 只在传 C 函数时 setopt）。
2. pycurl 的 Python 侧没有 C 回调，只能 fdset + socket_action 混用，而这两者混用在 libcurl 里未定义。
3. pycurl 有 Python 版 socket 回调（M_SOCKETFUNCTION, multi.c:440-480），但每个 socket 事件
   都要过一遍 Python/GIL，比 perform() 一次 C 调用更贵。
4. do_multi_perform（multi.c:1111-1135）同样是 curl_multi_perform + PYCURL_BEGIN_ALLOW_THREADS(1120-1122)，
   一次调用推进整批 handle，不经过 Python 回调 —— 这才是 pycurl 上正确的驱动。

处置：`core/multi.py run()` 回退为 perform() + select(1.0)；`BATCH_ENGINE` 默认回 'multi'。
回退后 71/71 落盘，15.7s（单次实测，不作结论）。

## 2026-12-10 更正：socket_action 那节的依据换成文档原话

上一节拿 `pycurl/src/multi.c` 的行号当依据，用户指出“源码代码是死的，源码文档是活的”。改按 curl 官方文档重述：

- `docs/libcurl/curl_multi_fdset.md`：“The curl_multi_perform(3) function should be called as soon as one of them is
  ready to be read from or written to.” → fdset 的搭档是 perform()。
- `docs/libcurl/curl_multi_socket_action.md` TYPICAL USAGE 第 2、3 步：先设 CURLMOPT_SOCKETFUNCTION 与
  CURLMOPT_TIMERFUNCTION；正文说明 socket 状态更新是“by doing none, one, or multiple calls to the socket
  callback function”。缺这两步，应用无从得知该等哪个 fd。
- 第 7 步：等待用回调给的 timeout，不是自己 select 猜。

结论不变（回退到 perform + select 是对的），但依据从代码行改成文档原话。
另记：curl 8.17 的 CURLMOPT_NOTIFYFUNCTION 是“别再轮询 multi”的官方解法，未实施。

## 2026-12-10 批量轴：改用 CURLMOPT_NOTIFYFUNCTION 通知，不再每轮 info_read

依据（全是文档原话）：
- `docs/libcurl/opts/CURLMOPT_NOTIFYFUNCTION.md`（Added-in 8.17.0）：
  "This can eliminate the need to constantly interrogate the multi handle to observe such changes."
- 同文档 `CURLMNOTIFY_INFO_READ`：消息栈由空变非空时通知，应用应把消息取空。
- `docs/libcurl/curl_multi_perform.md`：`running_handles` = still running transfers（用作兜底判据）。

实现：
- `_Batch.__init__`：`setopt(M_NOTIFYFUNCTION, self._on_notify)` + `notify_enable(M_NOTIFY_INFO_READ)`，
  放在 add_handle 之前（`pycurl/src/multi.c:878` 要求 not running）；失败则静默关掉，回落到轮询。
- `_on_notify(notification, easy)` 只置 `_msg_ready`。
- 主循环：`_res, running = multi.perform()`；仅当 `_msg_ready` 或 `running != len(self.handles)` 时 `_reap()`。
- 收尾强制 `_draw()`：`_draw` 有 0.2 秒节流，之前会把最后几个完成数漏在旧行（曾显示 66/71、70/71 而实际全成）。
- `config.BATCH_NOTIFY = True` 开关。

实测：71/71 全部落盘，显示行与磁盘一致（单次实测，不作速度结论）。

## 2026-12-10 恢复 B 站分发 + 站点级请求头/Cookie

现象：`c <b站链接>` 报 `Failed: looks like a web page, not a file (add -p to scrape it)`。
原因：解压 12-09 整包后 `main.py` 里没有 B 站分支（`bilibili.py` 本身还在 `core/`）。

改动：
- `main.py`：单链接、非 `-p`/`-m`、`is_bilibili()` 命中 → `bilibili.download(urls[0], output_dir, filename, stop, progress_factory=ProgressLine)`，
  打印 `Reading bilibili: <display_url>`，失败打 `Failed: <reason>`，统一走 `report()`。
- `core/curl_session.py`：新增站点级登记 `set_site_headers(host, dict)` / `set_site_cookies(host, str)` 与 `_site_for(url)`；
  `_apply_headers` 里站点头压过全局头，`prepare()` 里站点 Cookie 与 cookie 库结果合并。
  域名匹配用现有 `_domain_chain()`（`api.bilibili.com` → `bilibili.com`）。

实测：BV1XiCczUEJi 得到 `1080P 拆解听证会…mp4`，155.23MB，18.0s（单次实测）。

## 2026-12-10 分段复用跳转后的真实地址（省掉每条连接一次 302）

诊断：`c <hf链接>` 首字节前有 1~2s。实测单次探测 `status 206 redirects 1 connect 0.504 tls 1.563 ttfb 2.324`
——`hf-mirror.com` 302 到 `cas-bridge.xethub.hf.co`，且**分段引擎用的是镜像原始地址**，5 条连接各再吃一次 302。

改动：
- `core/download.py`：新增 `remote_probe(url, start)` → `(status, total, effective_url)`，内部 `NOPROGRESS=1`；
  `remote_size()` 变成 `remote_probe()` 的前两项包装（签名不变，`_already_have` 等调用点不受影响）。
- `core/concurrent.py`（新文件走这条）：`_probe()` 返回三元组，`try_segment()` 把 `effective_url` 交给 `_Segmented`。
- `core/single_downloader.py`（有 `.pcdl` 走这条）：改用 `remote_probe()`；**续传时也探一次**拿新签名地址，
  总长仍取本地控制文件（凭证有寿命，地址每轮重走适配层）。
- 探测句柄加 `NOPROGRESS=1`：之前 libcurl 自带进度表会漏到 stderr。

实测：`SEGMENT URL -> https://cas-bridge.xethub.hf.co/...`，24.76MB 5.27s（单次）；批量 71/71 7.28s 无回归。

## 2026-12-10 去掉 libcurl 自带进度表（-p 路径那两段 % Total ...）

现象：`c -p <页面>` 打印出两段 curl 风格的 `% Total % Received % Xferd` 表，分别来自 sniff 与 scrape 的句柄。

原因：`curl_session.configure()` 无条件 `NOPROGRESS=0`，而这些句柄没有设置 `XFERINFOFUNCTION`，
按 `docs/libcurl/opts/CURLOPT_XFERINFOFUNCTION.md`，回调为 NULL 时 libcurl 用**内部进度表**顶上。

不能改成 `NOPROGRESS=1`：`CURLOPT_NOPROGRESS.md` 原文 "It also prevents the CURLOPT_XFERINFOFUNCTION(3) or
CURLOPT_PROGRESSFUNCTION(3) from getting called" —— 那会把 `stall_guard` 一起停掉。

改法：`configure()` 里默认 `setopt(XFERINFOFUNCTION, _noop_progress)`，文档原话是
"This function gets called by libcurl instead of its internal equivalent"。谁要自己的进度谁再覆盖。

实测：同一 `-p` 页面，输出只剩 `Analyzing page` 与 `Found 19 images`，19/19 落盘，无进度表泄漏。
