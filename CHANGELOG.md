# 变更记录

原则：每一条都写明**依据**（源码/文档/RFC），不写"看起来更好"。依据指向
`E:\source\github.com\...` 下的仓，或 `main.py`/`config.py` 里的注释。

---

## 2026-12-10 · 批量轴单独给一条连接预算（`CONNECT_TIMEOUT_BATCH`）

问题：批量里卡在握手的句柄不会早退。`curl_session.stall_guard()` 只认 `dlnow` 停涨，
握手阶段一个字节都没有，它不判死（docstring 原话："握手/连接阶段不算停滞"），
于是这些句柄只能等 `CONNECT_TIMEOUT`（单文件轴的 20 秒）到期，占着位置不干活。

改法：`curl_session.configure()` 增加 `connect_timeout` 参数（默认 None = 用 `config.CONNECT_TIMEOUT`，
单文件轴一字未变）；`core/multi.py:_start()` 传 `config.CONNECT_TIMEOUT_BATCH`。
新增 `config.CONNECT_TIMEOUT_BATCH = 10`，注释写明它不是推出来的结论、只是起点，改一行即可。

依据：`docs/libcurl/opts/CURLOPT_CONNECTTIMEOUT.md` —— 连接阶段 "includes the name resolve (DNS)
and all protocol handshakes and negotiations until there is an established connection"，
这一段本来就该由它管，不该交给 `stall_guard`。

回归：本地 HTTP 服务 5 个文件（各 300KB），批量模板 `f0[1-5].bin`，0.73 秒 5/5 完成，字节数不变。
真实站点由用户测。

---

## 2026-12-10 · 一条命令跑到底（批次内部自动多轮，"判死"不再等于判失败）

用户定调：再跑再跑会把玩家劝走，续跑不能推给用户。

两个真问题（0255 自带）：
1. `_reap` 里 `code == 1`（`CURLE_ABORTED_BY_CALLBACK`）直接 `_finalize('aborted')`，不扣尝试、不重排队 ——
   于是 `stall_guard` 一旦返回 1，文件就永久记 Fail。
2. 批次没有多轮概念，只能靠用户重跑。

改法：`_start` 把 guard 包一层记 `self._stalled`；`_reap` 里 `code == 1` 分两支（停滞 → 扣一次尝试 + 重排队；
其它 → 仍按中止处理）；失败项进 `_parked`，一轮走完若 `ok` 比上一轮基线有新增，就复活再来一轮，
**一整轮零新增**才收尾。

验证：2 秒成 + 3 挂住混合 → 一条命令 `OK:5`，9.2 秒；正常 5 文件 0.33 秒；全挂死一轮后收尾不空转。

---

## 2026-12-10 · 批量改为单条判死：每个文件只活 STALL_TIMEOUT（2 秒）

用户定调：批量模式每个文件都很小，一个文件只值这几秒；速率是死的、且超过 2 秒，直接判死让位。

改法：`curl_session.stall_guard(timeout, from_start=False)` 加参数；`from_start=True` 时计时从
"发出去那一刻"开始（此前是"首个字节之后"才开始，所以一个字节都不来的那些永远不开表）。
`core\multi.py:_start` 传 `from_start=True`；单文件轴不传，仍是 0255 语义。
`BATCH_QUIET_SECONDS` 置 0（单条判死已接管）。

代价：首包超过 2 秒的文件会被中止并按 `MAX_RETRIES=3` 重试，三次拿不到首包就记 Fail。

验证：黑洞 3 个 → Fail:3，7.1 秒收尾；滴流（每 300ms 一字节）→ OK:1，2.7 秒、10 字节，不误杀；正常 5 个 → OK:5，0.3 秒。

---

## 2026-12-10 · 批量收尾判据换成"整批完成数"（`BATCH_QUIET_SECONDS`）

`supergirl-[1-242].webp` 实测 `53/242` 之后 3 分钟不动。2 秒那条 `stall_guard` 只管首字节之后，
这 189 张从没来过字节，永远不开表；把窗口前移又分不开"秒成的 53 张"与"服务端不回的 189 张"。

改法：不判单条，判整批。`core\multi.py` 记 `_last_progress`（每次 `_finalize` 刷新），
主循环里连续 `config.BATCH_QUIET_SECONDS`（=60）秒完成数不涨就收尾。
依据：libcurl 只给字节数与时间（`CURLOPT_LOW_SPEED_*`、`lib/progress.c:130-169`），没有"这条还有没有救"的信号；
批级判据不误杀任何一条慢连接。60 与 aria2 `-t` 默认同值。设 0 = 关闭。

验证：本地黑洞端口 3 URL，判据设 2 秒 → 2.0 秒收尾；正常 5 文件 0.71 秒 5/5 不误伤。

---

## 2026-12-10 · 修崩溃：中文路径的 URL 交 libcurl 前百分号编码

`c https://raw.githubusercontent.com/.../测试资源imglist/[0001-0010].jpg aa` 崩在
`core\multi.py:87 curl.setopt(pycurl.URL, t.url)`，`UnicodeEncodeError: 'ascii' codec ... position 70-73`。
pycurl 把 str 按 ascii 编给 libcurl，而 `CURLOPT_URL` 只接受 ASCII URI —— 0255 本来就有这个洞。

新增 `utils\url_utils.py: to_ascii()`（IRI→URI，`%` 列入 safe 防二次编码，ASCII 原样返回）；
`core\multi.py`、`core\download.py`(2)、`core\concurrent.py`(2)、`core\single_downloader.py`(2) 的
`setopt(pycurl.URL, ...)` 全部改为先过 `to_ascii`。

核对：原串 setopt 复现同一错误；编码后通过；`multi.py` 与 0255 仅差 3 行（1 import + 1 行换 1 行）。

---

## 2026-12-10 · 批量轴整体撤回 0255（`multi.py` 逐字节相同）

用户定调：批量不要排队、不要层层卡住。做法不是继续调，而是把 `core\multi.py` 直接换成 0255 原文。
核对：两份 11,859 字节，sha256 前 16 位同为 `FF23B0A0562C7CBE`。
删除我这轮新增的 `CONNECT_TIMEOUT_BATCH`、`BATCH_MAX_HOST_CONNECTIONS`、`BATCH_NO_DATA_SECONDS`，
以及 `configure()` 里的低速判死块。批量轴恢复为：不限路数、无让位、无首字节判死。
规则：批量轴不再加任何时间/速度/路数类阈值，除非先有能区分"慢"与"死"的信号。

---

## 2026-12-10 · 撤回：批量轴我加的这两层全部置 0

三次实测（同一组 20 张，用户亲测）：不限路数 `7/20` → 限 5 路 `6/20` → 限 5 路 + 60 秒让位 `1/20~3/20`。
两层都是负收益。`BATCH_MAX_HOST_CONNECTIONS`、`BATCH_NO_DATA_SECONDS` 都置 0，批量轴回到 0255 原样；
代码留着当开关，注释写明为什么是 0。

另外撤回一条方法论：`127.0.0.1` 的本地回归（0.7 秒 5/5）对本问题零信息量 —— 没有 RTT、没有握手、没有边缘排队，
它只证明代码不报错。以后不以它为依据。

---

## 2026-12-10 · 路数上限必须配"让位时间"（`BATCH_NO_DATA_SECONDS`）

用户实测：只加 `BATCH_MAX_HOST_CONNECTIONS=5` → `6/20 OK:6 Fail:0`，比不加（`7/20`）更差，且慢得像逐个审批。
原因：限 5 路之后，5 个连上却不来字节的句柄各自都没有预算到期（`TIMEOUT=0`，`stall_guard` 只认首字节之后的
`dlnow`），5 个位置被永久占满，第 6 张以后永远轮不到 —— 限路数不给让位时间，是自锁。

改法：`config.BATCH_NO_DATA_SECONDS = 60`；`curl_session.configure()` 在批量轴设
`LOW_SPEED_LIMIT=1` + `LOW_SPEED_TIME=60`（1 字节/秒的语义就是"基本没有数据"）。
依据：`CURLOPT_LOW_SPEED_LIMIT.md` / `CURLOPT_LOW_SPEED_TIME.md`、`lib/progress.c:130-169 pgrs_speedcheck`；
60 取自 aria2 `-t, --timeout` "Default: 60"（`aria2c.rst:362-365`，连接建立后的读写超时）。

回归：本地 5 文件 0.72 秒 5/5。

---

## 2026-12-10 · 批量轴补"同一域名几路"（`BATCH_MAX_HOST_CONNECTIONS`）

问题：20 张同域名，`7/20` 之后不动、Fail 为 0 —— 那 13 条不是死了，是拿不到首包。
0255 从来没设 `CURLMOPT_MAX_HOST_CONNECTIONS`，libcurl 默认不限，20 条一起挤同一个域名。

改法：`core/multi.py` 构造里 `setopt(pycurl.M_MAX_HOST_CONNECTIONS, config.BATCH_MAX_HOST_CONNECTIONS)`，
新增 `config.BATCH_MAX_HOST_CONNECTIONS = 5`（设 0 = 关闭，回到 0255 行为）。

依据（都是原文，不是我推的数）：`docs/libcurl/opts/CURLMOPT_MAX_HOST_CONNECTIONS.md`（按 host 限、超出由库排队）；
`aria2/doc/manual-src/en/aria2c.rst:54-58` `-j` "Default: 5"、`:183-186` `-x` "Default: 1" → 同域名 5 路；
`:174-181` `--lowest-speed-limit` "Default: 0" → 成熟实现不做低速判死（D19 第二道被推翻的旁证）。

回归：本地 5 文件 0.74 秒 5/5。

---

## 2026-12-10 · 批量轴补第二道判死：libcurl 自带的低速判死（补"连上了但一个字不来"）

用户实测：`hentaidad` 20 张那一组 "7/20 OK:7 Fail:0 Skip:0"，且部分卡在 6/20~7/20 不再前进。
上一版只给了连接预算，覆盖不到新洞：`CURLOPT_CONNECTTIMEOUT` 的边界是"连接建立"
（`docs/libcurl/opts/CURLOPT_CONNECTTIMEOUT.md`），连接建好之后服务器迟迟不回正文，
`stall_guard()` 也不判（它只认首字节之后的 `dlnow`），`TIMEOUT=0` 又没有总限 → 句柄干挂着占位。

改法：`curl_session.configure()` 在有 `connect_timeout`（即批量轴）时，额外设
`CURLOPT_LOW_SPEED_LIMIT = 1`、`CURLOPT_LOW_SPEED_TIME = int(connect_timeout)`。单文件轴不设。

依据：`docs/libcurl/opts/CURLOPT_LOW_SPEED_LIMIT.md`（平均速度低于该值持续
`CURLOPT_LOW_SPEED_TIME` 秒即中止，结果码 `CURLE_OPERATION_TIMEDOUT`）；
`CURLOPT_LOW_SPEED_TIME.md` 同；`lib/progress.c:130-169 pgrs_speedcheck`（任一参数为 0 即整体关闭、
paused 传输豁免、回升清零）。十分钟这个数仍是 `CONNECT_TIMEOUT_BATCH` 那一个数，不新开旋钮。

回归：本地 5 文件批量 0.96 秒 5/5，字节数 307200×5 不变。

**同一天撤销**：这一道被用户实测推翻。同一站点同一机器：不设低速判死 `7/20 OK:7 Fail:0`；设了之后
`20/20 OK:2 Fail:18 / Done in 41.232s`。`LOW_SPEED_LIMIT=1 / LOW_SPEED_TIME=10` 把"首包慢但活着"
的连接当成死连接掐掉，是误杀。已从 `curl_session.configure()` 摘除，批量轴只留连接预算那一道。
教训：那组"卡在 6/20~7/20"是首包慢，不是挂死——我把一次观测当成了结论。

---

## 2026-12-10 · 撤掉图片缓存通道（D17）

删 `utils\firefox_cache.py`、`config.USE_FIREFOX_CACHE`、`core\download.py` `fetch()` 里的缓存分支。
`fetch()` 现在的顺序：已存在跳过 → 指纹外套 → 分段/续传。

触发是用户原话："图片缓存是没价值！它是唯一阻碍我重复测试的价值。"
它取字节没问题（1.8 毫秒、200 状态、长度与正文相等），问题是同一个 URL 第二次跑会从缓存秒回，
拿不到真实的网络行为；它也不是他要的东西——他要的是"用缓存的 DNS"，而火狐的 DNS 缓存只在进程内存
（`netwerk\dns\nsHostResolver.cpp` 无落盘代码，profile 无对应文件，`network.dnsCacheExpiration` 默认 60 秒）。

---

## 2026-12-10 · 单文件模式加一件握手外套：curl_cffi 的 firefox160 指纹

新增 `core\impersonate_fetch.py`、`config.IMPERSONATE = "firefox160"`，挂点
`core\download.py` `fetch()`（缓存之后、分段之前）；`core\curl_session.py` 加
`client_state(url, site_only)`，把"该带哪些头/Cookie/UA"的口径抽出来给别的引擎复用。

依据用文档（用户这轮的原话：代码是死的，文档是活的）：
`curl_cffi/docs/impersonate/fingerprint.rst:5-16` 指纹 = 浏览器固定的扩展/套件组合（JA3）与
Akamai http2 指纹；`targets.rst:4-7` 版本只在指纹变化时才新增目标，所以本机 Firefox 162
用 `firefox160` 再报自己的 UA；`targets.rst:107-108` firefox160 没有 HTTP/3 指纹；
`faq.rst:78-83` 改不了 JavaScript 指纹；`faq.rst:61-65` 多数站用白名单，随机指纹无效。

三条纪律：只在 `IMPERSONATE` 非空时启用；任何异常返回 None，交回 pycurl 原路，盘上字节不动；
已有字节用 Range 续，服务端回 200 就从头写。请求头只带站点覆盖头与 Cookie，
Accept / Accept-Encoding 交给指纹自带——我们的全局头是 Chrome 味的 `gzip, deflate, br`，
配 Firefox 的 ClientHello 自相矛盾。

未测：能否过 booru 的握手等待，交给用户。`IMPERSONATE = ""` 即完全退回原行为。

---

## 2026-12-10 · 新增 cache2 直读通道：由 URL 算条目名，不从目录里找

新增 `utils\firefox_cache.py` + `config.USE_FIREFOX_CACHE`（默认 True）+ `core\download.py`
`fetch()` 里的一个挂点（`_already_have` 之后、分段之前）。

依据：`netwerk/cache2/CacheEntry.cpp:298-324` 原文 "The hash key (which is also the filename)
is: A[~B]:C"，`:314-322` 组法 = storageID + ':' + URI ascii spec；
`netwerk/cache2/CacheFileUtils.cpp:198-216` storageID = `O` + OriginAttributes 后缀 + `,`；
`caps/OriginAttributes.cpp:221-279` 后缀 = `^partitionKey=%28<scheme>%2C<eTLD+1>%29`；
`netwerk/docs/cache2/doc.md:556-633` 文件布局（末尾 4 字节偏移 = 正文总长，全大端）。

不做的事：不扫 `cache2\entries`（全量 15,967 条要 3.2 秒，那是自己造的延迟）；
不认过期条目，不认非 200，不认 content-length 与正文长度不等的条目——三种情况直接回网络。
at-rest encryption 打开时条目里没有明文 URL，`_parse()` 找不到 key 就返回 None，同样回网络。

实测（本地取字节，非测速）：`body_for_url(该 booru 图)` 命中 134775 字节，1.8 毫秒；
`nope.jpg` 与 blender 大包均返回 None。

---

## 2026-12-10 · 退回 0255 基线，只留四条修补（D12）

用户定的形态就在 `PycURL-DL-202612100255.zip` 里：批量 极速无情 / 单文件 极速持久。
我在它上面加的那层（`core/download.py` 曾 +137/-35）属于加码，拆掉。

做法：`core\download.py`、`core\curl_session.py`、`core\concurrent.py`、`core\cf_clearance.py`
四个文件先恢复 0255 原文，再只补四条：

1. `curl_session.drive()` —— `CurlMulti` + `perform()` + `select(0.2)`，`running==0` 时
   `info_read()` 收尸（`pycurl/src/multi.c:1430` / `:1407`）。`fetch()` 里 `curl.perform()` 换成它，
   Ctrl+C 才有落点。
2. `WRITEDATA` → `WRITEFUNCTION`，当前跳 `:status` 是 3xx 就不写（`curl/lib/http.c:2589-2600`）。
3. `remote_probe()` / `concurrent._probe()` 的正文回调：最终响应的第一个字节就返回 0 掐断
   （`CURLOPT_WRITEFUNCTION.md`：返回字节数不符即中止）；3xx 那一跳照常读完，否则读不到 `Location`。
4. 失败文案走 `_fail_reason()`（带 `kept N/M bytes`）；有字节落盘时 `attempts_left` 重新给满。

不保留：`fetch()` 进门先上膛 cf 凭证、首包判定整块、把新下载改到 `single_downloader`、
`CONNECT_TIMEOUT` 压到 6（已回 0255 的 20）。

差异：`core/download.py` **+56/-11**，`core/concurrent.py` +20/-3，`core/curl_session.py` +39/-0，
`core/cf_clearance.py` 与 0255 一致。

当次实测（各一次，不作结论）：`_probe` 6.1s → `(True, 1083030599)`；`remote_probe` 6.0s → `(206, 1083030599)`；
porntubeai 大文件 14s 搬 1.19MB；booru 小图当场未通（TLS 握手，见 D01）。

---

## 2026-12-10 · 82.9% 已落盘却报 Failed："重试梯子只剩一次"

现象：`109.09KB/131.62KB 82.9%` → `Failed: curl 28 … 6096 milliseconds` → `Failed in 39.778s`，
而目标目录里躺着 111,708 字节。

拆开两趟：第 1 趟被 `stall_guard` 的涓流掐断（最后一秒只有 45 B/s，但 dlnow 一直在涨，
`curl_session.stall_guard` 只认"零字节"，不认"每秒几十字节"），此时盘上 111,708 字节；
第 2 趟带 `RESUME_FROM=111708` 重连，撞上握手超时（`curl 28`，`CONNECT_TIMEOUT` 6s）。

问题在错误分支那一行：

```python
t.attempts_left = max(t.attempts_left, 1)     # 只剩一次
```

"这一趟搬了字节"本来该是"重新给满"，写成 `max(…,1)` 等于整单只剩一次机会：
那一次超时就判 Failed，虽然有 82.9% 在盘上、再跑一次就能续完。

改两处：

1. 有字节落地 → `t.attempts_left = max_attempts`（单文件模式是"持久"，续传的一段不该消耗梯子）。
2. 失败文案由 `_fail_reason()` 生成，带上盘上留了多少：
   `curl 28 … (kept 111708/134775 bytes, rerun to resume)`。只说 `curl 28` 看着像一字节没下到。

验证：拿盘上那份 111,708 字节原样当输入，同一 URL 续传 → **134,775 完成，9.3s，
进度条末帧 134775/134775**。

---

## 2026-12-10 · booru 的"开头延迟"是 TLS 握手被丢，不是下载慢

按时间把一次裸 pycurl 请求拆开（同一时刻、同一 URL）：

| 站点 | dns | TCP | TLS | 首字节 |
|---|---|---|---|---|
| booru.borvar.art | 0.01 | **0.23** | **不通**（`curl 28`） | 无 |
| porntubeai.com | 0.01 | 0.30 | **2.97** | 3.29 |

TCP 是通的（0.23s），卡死的是 TLS 握手；而历史上同一 URL 通的时候 `appconnect` 是 2.30s。
即：这个出口对 `booru.borvar.art` 的 ClientHello 时通时不通，**与文件、镜像、Range、连接数都无关**。

排除过的变体（各 4 秒上限，均 `curl 28`，TLS 0.00）：`SSLVERSION_TLSv1_2`、`HTTP_VERSION_1_1`。
换 ClientHello 形状都救不回被丢的包，所以这不是协议协商问题，改 libcurl 选项无解。

因此 `CONNECT_TIMEOUT` 20 → **6**。它不是"连接慢所以放宽"的参数，而是**TCP + TLS 握手的预算**：
握手通了在 3 秒内通，不通就永远不通，20 秒只是在死握手上原地烧 20 秒。降到 6 秒后，
同样的墙钟时间里能换 3 条新连接（`MAX_RETRIES=3`），而每一次重试都是一次独立机会。

同一时刻的对照：`porntubeai` 走完整 `fetch()` → 分段引擎，10 秒搬 **4.07MB（396KB/s）**。
此前那次"0 bytes / total=0"就是这条握手死在同一台 API 主机上，不是引擎的问题。

---

## 2026-12-10 · 3xx 的正文被写进目标文件（成品整体错位）

`c https://porntubeai.com/api/videos/<id>/download` → `HTTP/1.1 302` → `Location` 指向
`s3.eu-west-par.io.cloud.ovh.net`（OVH 巴黎对象存储，1.01GB）。这一跳的 `Content-Length: 892`，
而那 892 字节 HTML 落进了目标文件的开头。

后果不是"多几个字节"：整份文件从第 0 字节起就错位 892，最后 `judge()` 按远端总长截断，
末尾丢掉 892 字节——**不报错，只给一个校验不过的成品**。

依据 `lib/http.c:2589-2600`：

```c
  if(data->req.newurl) {
    if(conn->bits.close) {
      /* Abort after the headers if "follow Location" is set
         and we are set to close anyway. */
      CURL_REQ_CLEAR_RECV(data);
      k->done = TRUE;
      return CURLE_OK;
    }
    k->ignorebody = TRUE;
    infof(data, "Ignoring the response-body");
```

`ignorebody` 只在"跟随时"被置位，且 `conn->bits.close` 那条分支是"读完头就断"；
落到 `WRITEDATA` 的路径并没有替我们过滤。所以过滤要自己写在写回调里：
**当前跳的 `:status` 是 3xx 就不写**（`fetch()` 的 `on_body`，用 `WRITEFUNCTION` 取代 `WRITEDATA`）。

顺带把这条 URL 的"慢"定死，不是代码问题：302 之后是巴黎的 OVH，8 条连接各拿
`8/14/15/20/36/44/46 KB/s`，合计约 50KB/s——与用户看到的 `52.96 KB/s` 一致。
Surge 的 `round(sqrt(1010MB))` 要 32 条，`config.SEGMENT_CONNECTIONS = 8` 把它压住了。

---

## 2026-12-10 · 一条命令从 URL 到第一个字节：把多余的四趟连接砍成一趟

现象（用户实测）：`c <131KB jpg>` 开头 30 多秒没有任何输出，然后"秒完成"；
上行给的分段大包能动，但小图永远先静默半分钟。上一轮把它当成"吞吐问题"去调停滞窗口，
方向错了——静默期根本没在搬字节，而是在**为决策付连接费**。

把这条命令的每个动作按时间摆开（`import main` → `fetch` 返回）：

| 顺序 | 动作 | 代价 |
|---|---|---|
| 1 | `concurrent._probe()` 发 `Range: 0-0` | 一整趟 TCP+TLS+请求 |
| 2 | 服务器不理会 Range，回 200 + 整个文件，探针把正文全丢掉 | 最多一整趟文件 |
| 3 | 真实请求 #1：无票、默认 UA | 必然 403 challenge，又一整趟 |
| 4 | `ensure_clearance()` 注入 Firefox 的票与 UA | 读 sqlite |
| 5 | 真实请求 #2 | 这趟才开始出字节 |

四趟连接，三趟是白烧的。逐条改：

### 一、`curl_session.drive()` 从不 `info_read()`，传输错误被吞掉（根因）

`multi.perform()` 返回 `running == 0` **不等于成功**：回调里返回 1、连接超时、对端掐断，
都表现为 `running == 0`，真正的结果躺在 multi 的消息队列里。

依据 `pycurl/src/multi.c:1407`：

```c
v = Py_BuildValue("(OiO)", (PyObject *)co, (int)msg->data.result, error_str);
```

即错误项是 `(handle, code, message)`，`info_read()` 返回 `(in_queue, ok_list, err_list)`。
不取这一下，`return 1` 掐断的传输会被当成"正常结束"，上层拿着 `status=0` 继续瞎判——
这正是"首包判定"第一版没生效的原因：分段分支一次都没进，日志里只有一串 `status=0`。

现在 `drive()` 在 `running == 0` 时收尸，有错误就 `raise pycurl.error(code, message)`。

### 二、第一次真实请求本身就是探针

`Range: 0-0` 那一趟唯一的用途是"要不要分段"。而响应头里已经写着 `content-length` 与
`accept-ranges`，头一到就能判，不必再问一次。

依据 `docs/libcurl/opts/CURLOPT_XFERINFOFUNCTION.md`：
"Return 1 from this callback to make libcurl abort the transfer"，且 `dlnow`
（"the number of bytes downloaded so far"）在回调里可读。

`fetch()` 里新增首包判定（只在"从零开始、没有 `.pcdl`"时武装）：

- 头到手且 `200/206` + `accept-ranges: bytes` + 总长 ≥ `SEGMENT_MIN_SIZE` → 返回 1 掐断，交给分段引擎
- 否则 → 不掐，正文顺着这条连接直接收完（131KB 的图就只花这一趟）
- `4xx/5xx` → 立刻返回 1：错误页正文没有任何价值，而走慢链路它能拖上百秒

### 三、票先上膛，别先撞 403

`cookie_manager` 里没有该域名的票（实测 booru 为空），`prepare()` 只在
`set_cf_clearance()` 之后才带票与配套 UA。于是第一个请求必然空手出门 → 必然 403 →
再注入重试。**这是设计出来的浪费**。

`fetch()` 进门先 `cf_clearance.ensure_clearance(url, quiet=True)`；`_resolve()` 只认
`cf_clearance` 这个键（别的 cookie 不需要与 UA 配对，换 UA 反而多余）。
`prepare()` 里同名键由登记的那份覆盖掉库里的——同一 Cookie 头出现两个同名值，
服务器取哪个由它自己定（RFC 6265 §5.4），CF 只认与 UA 配对的那一份。

### 四、分段只交给 `single_downloader`

`concurrent` 那套不落 bitfield：中断后只剩一个稀疏文件，`st_size` 当 offset 会 416。
只有 `single_downloader` 有 `.pcdl` 16KiB bitfield（`Control`），断了能按位图补洞。
`fetch()` 的首包判定和"有 `.pcdl`"两条路现在都收敛到它。

### 五、探针拿到头就掐断

`concurrent._probe()` / `download.remote_probe()` 都是 `Range: 0-0` + 丢弃正文。
服务器可以不理会 Range 而回 200 + 整个文件（booru 就是），不掐的话这一问会把
131KB 完整下一遍再扔掉——那就是"开头 30 多秒没动静"的直接来源。
两处都挂上"有第一个字节就返回 1"。

### 结果（一次跑完，同一台机器同一时刻）

```
booru jpg    True   7.0s   134775 bytes   （一条连接，之前 4 条、40s 量级）
big1 5s      aborted        59.7 MB  + b.zip.pcdl(3269B)
big2 5s      aborted        71MB → 134.7MB（从位图续，first=71008256，不是 0）
sha256 777B  True   0.36s
```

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

## 2026-12-10 支持 Ctrl+C 取消（单连接路径）

问题：`fetch()` 里 `curl.perform()` 是阻塞 C 调用，主线程在里面时 Python 没有字节码边界，
SIGINT 只能等 perform 返回才生效 —— 表现就是"按 Ctrl+C 没反应"。

改（依据 `docs/libcurl/opts/CURLOPT_XFERINFOFUNCTION.md`：
"Return 1 from this callback to make libcurl abort the transfer"）：
1. `on_progress` 里整段包 `try/except KeyboardInterrupt`：命中就置 `aborted` 标志并 `return 1`，
   libcurl 立刻中止本次传输。XFERINFO 回调是传输期间唯一会跑 Python 的地方，所以中断只能在这里落地。
2. `except pycurl.error` 里先看 `aborted`，命中直接 `raise KeyboardInterrupt`，
   不扣重试次数、不当失败重来、不写 Failed 行。
3. `main.py` 的 `except KeyboardInterrupt` 补一个换行再 `sys.exit(130)`，进度行不会粘在退出上。

实测（同进程 `_thread.interrupt_main()`，与 SIGINT 同一条路径，≤10 秒）：
`KeyboardInterrupt propagated in 4.51s`，无 traceback，退出码 130。

已知边界：中断发生在 connect/DNS 阶段时没有回调可落脚，要等 `perform()` 返回才生效，
上限是 `CONNECT_TIMEOUT`(20)。要让连接阶段也能秒停，得把单连接也走 multi 循环（Python 主循环），
那是结构改动，未做。

## 2026-12-10 download.blender.org：走阿里云镜像（CF managed challenge 不是能裸解的题）

诊断（一次 8 秒探测，取回挑战页原文）：
- 403 页 61,343 字节，`_cf_chl_opt` 里 `cType: 'managed'`、`cvId: '3'`、`cZone: 'download.blender.org'`、`cRay: a67c2bcca8fc1360`。
- 全页没有 `jschl`、没有 `__CF$cv$params`、没有内联 `navigator`；真正的解题器是外链
  `/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1` 那段脚本，要 DOM / WebCrypto / WASM 才能跑。
- 带 Firefox 缓存里 `.blender.org` 的 `cf_clearance` + 真 UA `rv:162.0` 请求 → 仍然 403，页面不同但同为 managed challenge。
  `cf_clearance` 与出口 IP、UA 成对绑定，这张票是别的出口/别的时刻签的，本机现在这条出口认不了。
- 对照：`booru.borvar.art` 同一套注入方式，无 cookie 403、带 cookie 206 → 注入逻辑本身没坏。

结论：managed challenge 只能由浏览器环境通过，quickjs / js2py 这类裸 JS 引擎没有 DOM 与 WASM，跑不动它。
（顺带：`PetterS/quickjs` 的绑定在本机 MSVC 14.44 + CPython 3.15t 下也编不过：
 `setup.py` 写死 GCC 的 `-Werror=incompatible-pointer-types` → `cl D8021`；换掉后又撞
 `module.c` 的 `struct module_state {}` 空结构 `C2016`。这条路线作废，不再投入。）

落地：`config.USE_BLENDER_MIRROR` + `BLENDER_MIRROR_ROOT`，`main.candidate_urls()` 对
`https://download.blender.org/release/*` 先试 `https://mirrors.aliyun.com/blender/release/*`，直连放最后。

实测（镜像）：`blender-5.3.1.sha256`(777B) → `Done in 0.381s`；
`blender-5.3.1-windows-x64.zip`：`content-length: 425321584`、`accept-ranges: bytes`、`Range: 0-0` 得 206，首字节 `PK`。
镜像上没有 Cloudflare，分段/Range/续传全都正常。

## 2026-12-10 进度末帧（88.8% 就 Done）

`CURLOPT_XFERINFOFUNCTION.md`：回调是"传输期间顺带调用"，低速时约每秒一次；最后一个字节落地后不再有回调。
所以屏幕上永远是最后一个回调的帧。`ProgressLine.final()` 绕过节流补画满帧，
`download.fetch()` 在 `judge()=='done'` 时先 `progress.final(t.written)` 再 `_finish()`。
实测：`116930/131620` 之后补帧 → `128.54KB/128.54KB  100.0%`。

## 2026-12-10 三处：UA 配对、探针连接复用、Ctrl+C 用 multi 驱动

1. UA 配对（真正的 403 根因）
   `compatibility.ini` 的 `LastVersion=162.0_20261202184225/20261202184225` 是"版本_构建号/构建号"，
   原代码整串塞进 `rv:%s`，于是发出的 UA 是 `rv:162.0_20261202184225/...`。
   `cf_clearance` 与 UA 成对绑定，这条假 UA 直接让票作废。
   改成 `split('_')[0].split('/')[0]` → `rv:162.0`。
   对照（同一 URL、同一张票）：假 UA `403 cf-mitigated: challenge`；真 UA `206`。

2. 探针连接复用（省掉第二趟 TCP+TLS）
   `concurrent._probe(keep=True)` 不再 close，`try_segment` 判定"小文件走单连接"时把 handle 存进 `_REUSE[url]`，
   `fetch` 用 `concurrent.take_reusable(url)` 取走接着发真实请求。
   依据 `curl_easy_reset.md`："It does not change the following information kept in the handle:
   the connection cache, the Session ID cache, the DNS cache..."。
   本机到 CF 边缘一次 TCP+TLS 是 3~4 秒，小文件等于白扔一趟。

3. Ctrl+C：`curl.perform()` → `curl_session.drive()`
   `perform()` 是阻塞 C 调用（`pycurl/src/multi.c:1120` 放开 GIL），主线程在里面没有字节码边界，
   connect/TLS 阶段连 XFERINFO 都没有回调，按 Ctrl+C 得等整段握手。
   `drive()` 用 `CurlMulti` + `perform()` + `select(0.2)` 把时间切片（`multi.c:1430` do_multi_select，fdset+select、放开 GIL）。
   `_probe` / `remote_probe` / `fetch` 三处全换。实测（`_thread.interrupt_main`，与 SIGINT 同路径）：
   信号 1.20s 发出 → `KeyboardInterrupt` 1.39s 落地（原来 1.95s，connect 阶段要等 3~4s 握手）。

## 2026-12-10 按源码定案：小文件不分段、HTTP/2 复用要关、停滞窗口不是瓶颈

读的三处源码（`E:\source`，只读）：
1. `aria2/doc/manual-src/en/aria2c.rst:205-213`：`--min-split-size` 原话
   "aria2 does not split less than 2*SIZE byte range"，且 `Possible Values: 1M - 1024M`，默认 20M。
   代码侧 `src/BitfieldMan.cc:284-294`：只有当 `(endIndex-startIndex)*blockLength >= minSplitSize` 才切，
   否则 `return false`（不切）。→ 131KB 在任何合规取值下都不入分段。
2. `Surge/internal/strategy/concurrent/downloader.go:82-137`：`round(sqrt(sizeMB))`，
   `<1` 就 `return 1`。0.13MB 得 `round(0.36)=0` → 1 条。→ 也不给小文件多连接。
3. `curl/docs/libcurl/opts/CURLMOPT_PIPELINING.md`："# DEFAULT **CURLPIPE_MULTIPLEX**"，
   "Since 7.62.0, CURLPIPE_MULTIPLEX is enabled by default"，`CURLPIPE_NOTHING (0)`
   = "Make no attempts at multiplexing"。

据此三件事：
- 撤回"把 SEGMENT_MIN_SIZE 降到 16KiB 给 131KB 分 8 段"的方案：三家参考实现都反对。
- 修 `core/concurrent.py`：`CurlMulti` 没关多路复用，HTTP/2 站点（booru 是 `HTTP/2 206`）上
  N 个段会被塞进同一条 TCP、共用一个拥塞窗口，分段等于没分。补
  `setopt(M_PIPELINING, PIPE_NOTHING)`，与用户自己写的 `single_downloader.py:300` 对齐。
- 停滞窗口：新增 `config.SINGLE_STALL_TIMEOUT`（单文件轴独立）。按 RFC 6298 / Windows RTO
  退避（0.3/0.6/1.2/2.4/4.8/9.6）抬到 15 秒实测更糟：booru 68 秒只到 5.4KB 然后 incomplete。
  说明不是"愈合慢"，是真没字节。故默认仍取 2，靠 `RESUME_FROM` 续。

归属：booru 的 20 秒不是代码问题。`cf-cache-status: HIT`、`age: 709` 说明源站不参与；
`conn 0.24 / tls 1.41 / ttfb 1.80` 说明 RTT≈240ms、边缘是 LAX；131KB 跑不完慢启动。

## 2026-12-10 恢复 utils/cf_edge.py（按 CURLOPT_RESOLVE 文档），结果：默认关闭

写回来的东西：`utils/cf_edge.py`，`pick()` 用一次 multi 并行量各候选的 `CONNECT_ONLY` 握手时间，
`apply()` 用 `CURLOPT_RESOLVE`（`CURLOPT_RESOLVE.md`："This option effectively populates the DNS cache
with entries for the host+port pair"）把 host 钉到更快的地址。接在 `curl_session.prepare()` 里，
`config.CUSTOM_DNS` 手工钉优先。`config.ENABLE_CF_EDGE / CF_EDGE_IPS / CF_EDGE_MARGIN / CF_EDGE_TIMEOUT`。

实测结果（同一时刻，同一 URL，`CONNECT_ONLY`，4 秒上限）：
  不钉任何 IP                       ok   conn=0.336s  PRIMARY_IP=104.21.58.170
  RESOLVE 到 104.21.58.170（同一个）  ERR  curl 28 Connection timed out
  RESOLVE 到 172.67.162.77（另一个） ERR  curl 28
  对照组：aliyun 钉 IP 0.008s ok、www.cloudflare.com 钉 IP 0.241s ok
→ 不是 RESOLVE 用法错，是这条出口对 booru 这个域名的直连行为特殊：走系统 DNS 通，把地址钉死就死。
所以 `ENABLE_CF_EDGE` 默认 False；`CF_EDGE_IPS` 为空时 `pick()` 直接返回，不付任何探测时间。

booru 现状：`ok=False reason=incomplete 132134/134775`（98%），161 秒。链路本身在这台机器上
现在就是 ~1KB/s 级别，尾部 2.6KB 重试 3 次没拿到。

## 2026-12-10 撤回"复用探针连接"（它才是 booru 卡死的元凶）+ 续传不扣次数

A/B（同一 URL、同一时刻、走 `c` 的真实路径）：
  复用探针 handle 接着发真实请求  → `ok=False HTTP 0`，40.10s
  探针 close 掉、另起一条         → `ok=True`，25.86s
所以 `_probe` 回到"用完就 close"，`take_reusable()` 保留名字但永远返回 None，
`download.fetch` 里删掉 reused 分支。省一趟握手换来一条半死连接，不划算。

另一处：单文件模式是"持久"，一趟真的搬了字节就不该扣重试次数（扣了等于把自己搬过的进度
当失败重来，98% 处三次就放弃）。两处补：`fetch` 的 `except pycurl.error` 与 `judge()` 的
incomplete 分支，判据仍是 `CURLOPT_RESUME_FROM` / `Content-Range`。

结果：booru 那张图现在能下完整 —— `131.62KB/131.62KB 100.0%`，文件 134,775 字节，`Done in 6m22s`。
慢是这条链路此刻只有 ~700 B/s（同机 aliyun 镜像 15MB/s），不是代码。
