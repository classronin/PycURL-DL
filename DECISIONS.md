# 判决台账（只增不改）

规矩：

1. 一条判决只能有一处原文，就在这里。别处只许指向它。
2. **追加**，不编辑。要推翻，在末尾加一条"撤销 Dxx"并写新判决，原文留着。
3. 每条必须有三段：**判决** / **判据**（源码位置、命令输出、用户原话）/ **推翻条件**（什么证据才允许改）。
4. 单次实测不能立判决，只能"提请复核"。立判决要么有源码，要么有用户原话，要么 ≥3 次独立样本方向一致。
5. **判据必须指到可复核的位置**：`仓\路径:行号`（源码），或一条别人能重跑的命令。给不出行号的，不许写成判决，只能写在"待核"里。这样"有没有读过源码"是可验证的，结论被推翻时也能看到是哪一行变了。

---

## 一、已判决

**D01 · `booru.borvar.art` 的"开头延迟"不是下载问题，是 TLS 握手被丢**
判据：裸 pycurl 同一时刻——`dns 0.01 / TCP 0.23 / TLS 不通`（`curl 28`）；`SSLVERSION_TLSv1_2`、`HTTP_VERSION_1_1` 两种变体同样 `curl 28`、TLS 0.00；历史上通的那次 `appconnect 2.30`。
结论：与文件大小、镜像、Range、连接数全无关，libcurl 选项层无解。
推翻条件：出现"TCP 与 TLS 都正常、只有 body 每秒几十字节且持续 >10s"的样本 ≥3 次，才允许改判为"下载慢"。

**D02 · `download.blender.org` 的 403 不走本机解法，走阿里云镜像**
判据：挑战页 `_cf_chl_opt = {cType:'managed', cvId:'3'}`，解题器是外链 `/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1`，需 DOM + WebCrypto + WASM。
结论：裸 JS 引擎（quickjs / js2py）跑不动；`config.USE_BLENDER_MIRROR = True`。
推翻条件：无（除非用户要求换站点策略）。

**D03 · 403 的判定不得以 `cf-mitigated: challenge` 为前置条件**
判据：`download.blender.org` 的 403 不返回该头，前置条件让分支永不成立，Firefox 里明明有票也用不上。
推翻条件：无。

**D04 · 3xx 跳转的正文不得写进目标文件**
判据：`curl\lib\http.c:2589-2600`，`ignorebody` 只在 `conn->bits.close` 那条置位；实测 302 的 892 字节 HTML 落在文件头，1GB 成品整体错位 892 字节且不报错。
实现：`WRITEFUNCTION`，`:status` 是 3xx 就不写。
推翻条件：无。

**D05 · 新下载的分段归 `concurrent`，有 `.pcdl` 才归 `single_downloader`**
判据：`PycURL-DL-202612100255.zip` 的原分工；`single_downloader` 判死用 `LOW_SPEED_LIMIT` 默认 32KB/s，那是"100Mbps 镜像单连接约 1MB/s"的假设，长距离源站每条连接只有 8~46KB/s，15 秒后成批被杀。
推翻条件：`single_downloader` 的判死改成不依赖绝对速率之后，才允许它接新下载。

**D06 · 盘上已有字节时，重试梯子重新给满（`t.attempts_left = max_attempts`）**
判据：单文件模式的设计是"高速且持久"；写成 `max(attempts_left, 1)` 会让 82.9% 已落盘的一单在撞上一次 `curl 28` 后判 `Failed`。
附带：失败文案由 `_fail_reason()` 生成，必须带 `kept N/M bytes`。
推翻条件：无。

**D07 · 单次实测不得改参数**
判据：本网络的同 URL 同代码无重复性（同 URL 出现过 98s / 148s / 327s）；`20→6` 就是从一次观测里收出来的自创。
结论：一个观测只能提出问题，不能给结论。改数字要 ≥3 次独立样本方向一致，或用户显式给数。
推翻条件：无（这是过程规矩，不是技术判断）。

**D08 · `LOW_SPEED_LIMIT` / `LOW_SPEED_TIME` 不写死在 `fetch()` 里**
判据：`curl\lib\progress.c:130-169` `pgrs_speedcheck`，两参数任一为 0 直接返回——即 0 就是"关"，现在的 `stall_guard` 就在这个档位。
结论：打开它会让"慢但仍在推进"的传输被反复掐断，每次重连都要重新碰 TLS 握手（见 D01），形成 kill/retry 闭环。它属于模式层策略，不属于单文件主流程。
推翻条件：出现"无进展判定永不成立"的场合（如巨大文件对端恒速滴流），且用户给出两个数字。

**D09 · 凭证只从浏览器缓存搬，不启浏览器、不模拟指纹**
判据：用户定的设计（`AGENTS.md` 一节）；`cf_clearance` 与出口 IP + UA 成对绑定，缓存里过期的票注入也是 403。
推翻条件：用户明确要求换方案。

**D10 · 判定"谁慢/谁死"用文档原名，不自造词**
判据：`LOW_SPEED_LIMIT`、`CURLOPT_RESUME_FROM` + `Content-Range`、`CURLOPT_XFERINFOFUNCTION` 的 `dlnow`，均为 curl 文档原名。
推翻条件：无。

---

**D11 · "几路"由 libcurl 的 multi 级上限表达，不由 Python 的切段数兼职**
判据（三条，均源码/文档原文）：
- `docs\libcurl\opts\CURLOPT_CONNECTTIMEOUT.md`：连接阶段"includes the name resolve (DNS) and **all protocol handshakes and negotiations** until there is an established connection"——它是整个连接阶段的预算，不是 TCP 的预算。
- `lib\connect.c:125-133`：`ctimeleft_ms = ctimeout_ms - Curl_pgrs_since_ms(data, pnow, TIMER_STARTSINGLE)`，锚在这一趟的 START，且只在 `Curl_is_connecting(data)` 时计。
- `docs\libcurl\opts\CURLMOPT_MAX_HOST_CONNECTIONS.md:30-49`：单主机同时连接数的上限；并警告排队的传输"`CURLOPT_CONNECTTIMEOUT_MS` … might expire even before making a new connection is permitted"。
结论（按两轴，不共用阈值）：
- **单文件轴**（所有段同一主机）：约束是 `CURLMOPT_MAX_HOST_CONNECTIONS`，值 = 切段数（同源，不出现"切 32 段只放 8 条"）。不排队，于是 `CONNECT_TIMEOUT` 只需要覆盖"一次握手"，用项目已有的 `HEADER_TIMEOUT`(10) 口径；连不上靠 D06 的梯子（持久）。
- **批量轴**（多主机、每项一条）：约束是 `CURLMOPT_MAX_TOTAL_CONNECTIONS`，就是"全局连接预算"；拿不到连接即弃（无情），不重试。
- `SEGMENT_CONNECTIONS` 现在同时当"切几段"和"同时几条"，这两件事被一个变量承担，才有"8 还是 16"这种问。切段数按 Surge 公式（上限 16），同时条数交给 `M_MAX_HOST_CONNECTIONS`。
现状：`core\concurrent.py:143` 与 `core\single_downloader.py:676` 都只用 Python 侧的段数，libcurl 侧是默认 0（unlimited），没有任何一项设过 `M_MAX_HOST_CONNECTIONS` / `M_MAX_TOTAL_CONNECTIONS`。
推翻条件：出现"段数 = 同时连接数、libcurl 侧限额本来就没必要"的证据（例如全程单主机单段）。

---

**D12 · 工作树的基线是 `PycURL-DL-202612100255.zip`，只许留四条有锚点的修补**
判据：用户定的两条轴（批量 极速无情 / 单文件 极速持久）就是他 0255 里的形态；我的每一层都在这个形态上"绕路"，即为加码。
允许存在的四条，每条都有源码位置或用户原话：
1. Ctrl+C 能停 —— `pycurl/src/multi.c:1430`（`do_multi_select`）+ `:1407`（`info_read` 收尸）；用户原话"帮我添加支持CTRL+C取消功能"。
2. 3xx 的正文不写进文件 —— `curl/lib/http.c:2589-2600`（`ignorebody` 只在特定分支置位）。
3. 探针不在正文上白等 —— `docs/libcurl/opts/CURLOPT_WRITEFUNCTION.md`（返回字节数不符即中止）；否则服务器不理会 `Range: 0-0` 时探针会把整份收下。
4. 失败要说清盘上还剩多少、有字节就不消耗梯子 —— 用户原话"文件已经下载好了，这日志假的"。
其余（`fetch()` 进门处先上膛 cf 凭证、首包判定、把新下载改到 `single_downloader`、把 `CONNECT_TIMEOUT` 压到 6）全部不保留。
实测差异：`core/download.py` 由 +137/-35 降到 **+56/-11**；四个引擎文件都已回到 0255 原文再补这四条。
推翻条件：用户明确要求某一条回来，并给出它对应的现象。

**D13 · "握手没回应"这句话我拿不出证据，先前是越界**
判据：`docs\libcurl\opts\CURLINFO_APPCONNECT_TIME.md` 原文 "time until the SSL/SSH handshake is **completed**"——它只说握手**没完成**，不区分"服务器一个字节没回"与"服务器回了 TLS alert 拒绝握手"。`CURLINFO_STARTTRANSFER_TIME.md` 原文 "time to first byte received"——没完成握手时它停在超时值，也不证明"对端沉默"。
反证（用户自己的日志）：`c <booru 图>` 曾出现 `2.92KB 664.77 B/s` 后 `Failed: HTTP 403`——那次收下了 2.92KB 才判 HTTP 403，说明**有尝试走到了 HTTP 层**。
成立的说法只有这一句：这些尝试里，有的握手没有完成；没完成的那几次，原因是什么，现有字段分不开。
推翻条件：拿到能证明"对端是否发过任何字节"的证据（`--trace-ascii` 的 `Send SSL data`/`Recv SSL data` 配对，或出口侧抓包）。

**D14 · 名字解析不归系统解析器独占；与火狐一致走 DoH，但 DoH 不是那 20 秒的解**
判据：用户 profile `prefs.js` 两行原文 `network.trr.mode=2` + `network.trr.uri="https://mozilla.cloudflare-dns.com/dns-query"`；`docs\libcurl\opts\CURLOPT_DOH_URL.md` 原文 "curl sends POST requests to the given DNS-over-HTTPS URL"，同文另有 "To find the DoH server itself … libcurl uses the default name lookup function"。本机构建接受该选项（无 try/except 的 `setopt(pycurl.DOH_URL, …)` 返回 OK）。
实测（用户）：接上 DoH 后那 20 秒**没有消失**。若 DoH 服务器不可达会报解析失败（code 6）而非静默，故解析确实换了地址、TLS 仍停在未完成——**地址不是变量**。
结论：`config.DOH_URL` 默认置空保留开关；不留默认值，理由是多一个失败依赖（DoH 域名解析不到即整单失败）。
推翻条件：把 `DOH_URL` 打开后 `NAMELOOKUP 0.00` 且握手仍停在超时（同 D01 命令）。

**D15 · 浏览器能把字节拿到盘上，缓存条目可按文档解出正文**
判据：`netwerk\docs\cache2\doc.md:556-577`（数据在前、元数据块在尾、末尾 4 字节是元数据偏移且等于正文总长）、`:580`（`kChunkSize` = 256 KiB）、`:587-633`（元数据块：hash 4B + 每片 2B hash + 固定 header 8×uint32 + `key\0` + `name\0value\0` 元素 + 末尾偏移；全部大端）、`:635-647`（若 at-rest encryption 开启，块为 `[密文][tag 16B][nonce 12B]`，且 URL 不会以明文出现）。
实测（本次）：`cache2\entries` 15,967 个文件全量扫描 3.2 秒，命中 2 条含该图名的条目，两条末尾偏移都 = **134775** = 请求的总长；取前 134775 字节，SOI/EOI 完整、15 个段、段长自洽、尾部 `FFD9`、头部无 HTML——是完整可用的图。条目内 URL 为明文，即本机该 pref 未开加密。
推论（不是判决）：全量扫描 3.2 秒本身就是延迟；要做成通道只能按 mtime 倒序只扫最新若干条，命中即给、不命中照常走网。是否接线等用户拍板。
推翻条件：某条目 URL 明文不可见（at-rest encryption 打开），或末尾偏移与正文长度对不上（密文块使物理偏移大于逻辑长度）。

**D15 修正 · 上面那条"推论"是错的办法：扫目录根本不该存在**
判据：条目文件名不需要找，可以直接算。`netwerk/cache2/CacheEntry.cpp:298-324` 注释原文 "The hash key (which is also the filename) is: A[~B]:C"，`:314-322` 的组法就是 `storageID + ':' + URI 的 ascii spec`；`netwerk/cache2/CacheFileUtils.cpp:198-216` 定 storageID = `O` + OriginAttributes 后缀 + `,`（`:218-236` 的 `AppendTagWithValue` 补这个逗号）；`caps/OriginAttributes.cpp:221-279` 定后缀 = `^` + URLParams 百分号编码，形如 `^partitionKey=%28https%2C<站点>%29`，站点是 eTLD+1。
实测：`sha1("O^partitionKey=%28https%2Cborvar.art%29,:https://booru.borvar.art/data/sample/48/40/sample-...jpg")` = `3494D510A265D027BFCC16C9CFB8535ABE40F832`，与盘上文件名逐字相同；换成整机名 `booru.borvar.art` 或去掉分区后缀算出来的名字都对不上，说明候选必须含 eTLD+1 这一层。
落地：`utils/firefox_cache.py` 里站点按末尾 2 层 / 3 层 / 整机名穷举当候选，不查 PSL；每个候选一次 SHA1 加一次 `open()`。实取该图 **1.8 毫秒**，未命中返回 None、照旧走网络。`config.USE_FIREFOX_CACHE` 默认开，挂点 `core\download.py` 的 `fetch()`（在 `_already_have` 之后、分段之前）。
推翻条件：Firefox 改了 key 组法使算出的名字与盘上不符（验证方式：任意一条你刚访问过的 URL，用 `sha1` 对一遍文件名）。

**D16 · 握手这一层交给 curl_cffi 的指纹，pycurl 不再独自扛**
依据（用户本轮原话："我已经安装了……利用这个库，看看能否解决borvar，甚至未来未知网址"）：这推翻了本项目原先"不做 curl-impersonate"的那条，改为允许，但只做一件窄事。
判据用文档：`curl_cffi/docs/impersonate/fingerprint.rst:5-16`（指纹就是浏览器固定的扩展/套件组合及其摘要 JA3 / Akamai）、`targets.rst:4-7`（版本只在指纹变化时才新增目标，所以本机 162 用 `firefox160` 再报自己的 UA）、`targets.rst:107-108`（firefox160 无 HTTP/3 指纹，只走 HTTP/2）、`faq.rst:78-83`（不改 JavaScript 指纹）、`faq.rst:61-65`（多数站用白名单，随机指纹无效）。
落地：`core/impersonate_fetch.py` + `config.IMPERSONATE="firefox160"`，挂点 `core\download.py` 的 `fetch()`（缓存之后、分段之前）。规则三条：只在 IMPERSONATE 非空时启用；任何异常返回 None 交回 pycurl，盘上字节不动；已有字节用 Range 续，服务端回 200 就从头写。
明确不做：不随机指纹、不改 `ja3` 字符串、不指望它过 JS 校验页。
推翻条件：把 `IMPERSONATE` 置空后行为与现在完全一致（即这层确实只是外套）。
**D16 未判**：它是否真能过 booru 那 20 秒——这一步由用户实测，我不测。

**D18 · 基线对照：这不是我的改动造成的（技术债，记为对照基准）**
做法（用户指定）：把 `PycURL-DL-202612100255.zip`、`PycURL-DL-202612090301.zip` 解到项目内 `_lab\p0255`、`_lab\p0903`，与当前树跑同一个 booru URL，同一台机器、同一时段、同一个 venv，每次都在 **10 秒**处强制 Kill，输出各写各的目录。
结果：三份全都零字节。`p0255` 建出了 0 字节的目标文件；`p0903` 与当前树连目标文件都没建。
读法（按门位，不按秒）：`p0255` 已经走到"打开目标文件、准备收正文"那一步（门 7 之后），`p0903` 与当前树停在更前面（连接阶段，门 6 之内）。三者在 10 秒内都没有一个字节到盘。
结论：**booru 拿不到字节这件事不由本项目任何一版代码造成**——0255 与 0903 同样拿不到。所以它不是"我改坏了"，也不是 DNS（D14 已证），也不是超时/并发/分段这些门 7、8 的旋钮。位置仍在门 6：这条出口与这站的 TLS 握手不等价于浏览器。
技术债（这条对照的用途限定）：它只用来判"某个改动有没有引入回归"——若将来某版在同一 10 秒窗口里忽然有字节，那就是真的换了门；不得用它去反复比较速度，也不得用它去反推"再试一次会更好"。
推翻条件：同一 URL 在同一 10 秒窗口内，某一份稳定产出字节（不是偶发）。

**D19 · 批量轴单独一条连接预算，单文件轴不动**
现象（按门读，不按秒）：`hentaidad` 那组 20 张，10 秒窗口里 20 个文件已建、11 张拿到字节、9 张仍是 0 字节，收尾只记 2 个 OK。0 字节的那 9 条不是内容问题，是握手没过、位置被占住。
判据：`core\curl_session.py` 的 `stall_guard()` 只认 `dlnow` 停涨，docstring 原文"握手/连接阶段不算停滞"；`docs/libcurl/opts/CURLOPT_CONNECTTIMEOUT.md` 原文——连接阶段 "includes the name resolve (DNS) and all protocol handshakes and negotiations until there is an established connection"。所以这一段只能由连接预算管。
落地：`curl_session.configure(curl, connect_timeout=None)` 新增参数（None = 用 `config.CONNECT_TIMEOUT`，单文件轴一字未变）；`core\multi.py:_start()` 传 `config.CONNECT_TIMEOUT_BATCH`。新增 `config.CONNECT_TIMEOUT_BATCH = 10`。
第二道（**已撤销，见下**）：`CURLOPT_LOW_SPEED_LIMIT` + `CURLOPT_LOW_SPEED_TIME`。
撤销依据：同一站点、同一台机器、用户实测两版对照——不设低速判死 "7/20 OK:7 Fail:0"，设了之后 "20/20 OK:2 Fail:18 / 41.2s"。判死把"首包慢但活着"的连接当成死连接掐掉，是误杀，不是治理。结论：`hentaidad` 那组从来不是"挂死"，是"首包本来就慢"；我把它读成"停滞"是把观测当结论。
撤销后保留的只有连接预算那一道（`CONNECT_TIMEOUT_BATCH`）。若该站点连"建立连接"都超 10 秒，它还可能是下一个嫌疑，那时先把 `CONNECT_TIMEOUT_BATCH` 置 0 试一次，再谈别的。
关于 10：不是推出来的结论，唯一依据是"必须小于单文件轴的 20"，量级对齐 `concurrent.py` 的 `HEADER_TIMEOUT=10`。数字归用户，改 `config.py` 一行即可。
回归：本地服务 5 文件（各 300KB）批量 0.73 秒 5/5，字节数不变。
推翻条件：用户给的样本显示批量在该预算下误杀正常慢连接（即失败数上升而完成数下降）。

---
**D17 · 图片缓存通道整条撤掉（用户原话：图片缓存是没价值，它是唯一阻碍我重复测试的价值。）**
撤销对象：D15 与 D15 修正（`utils\firefox_cache.py`、`config.USE_FIREFOX_CACHE`、`fetch()` 里的缓存分支）。
理由不是它取不到字节（它取得到，1.8 毫秒、长度与 200 状态都对得上），而是它**让重复测试失真**：同一个 URL 第二次跑会从缓存秒回，用户拿不到真实的网络行为。
同时它也不是用户要的东西：他要的是"用缓存的 DNS"，而火狐的 DNS 缓存只在进程内存里（`netwerk\dns\nsHostResolver.cpp` 无任何落盘代码，profile 里没有对应文件，`network.dnsCacheExpiration` 默认 60 秒），没有文件可读；而 D14 已实测 DNS 答案不是变量。
保留的部分：D15 关于 cache2 文件布局的事实（`doc.md:556-633`）与"文件名 = SHA1(key)"的算法（`CacheEntry.cpp:298-324`）仍然是事实，只是不再用于下载路径。
推翻条件：用户明确要求把"读浏览器已有字节"作为独立命令（不是下载默认路径）再加回来。

---

## 二、未决（等用户拍板，我不擅自动）
**P01 / P02 已由 D11 归位**：它们不是"数字选几"的问题。数字仍归用户，结构按 D11。

**P01 · `CONNECT_TIMEOUT` 当前值 6，是我从一次观测收出来的（违反 D07）**
> 2026-12-10 已撤销：回到 0255 原值 **20**。不在 20 与 6 之间再讨论，见"撤销记录"。
按 D11：单文件轴它只要覆盖一次握手，口径回到 `HEADER_TIMEOUT`(10)；6 只在"批量轴 + 不重试"里成立。
两个值都在 `config.py`，是用户的调参面。

**P02 · `SEGMENT_CONNECTIONS` 的语义**
按 D11：它只该表示"切几段"（Surge `round(sqrt(sizeMB))`，上限 16）；"同时几条"应交给 `CURLMOPT_MAX_HOST_CONNECTIONS`。

---

## 三、撤销记录

（撤销时在此追加，格式：`撤销 Dxx · 日期 · 新判决编号 · 触发证据`）

- `2026-12-10` 撤销 P01 的 6 秒 · 回 0255 原值 20 · 触发：用户指出 0255 是基线，任何数字改动都是加码（D07）。
- `2026-12-10` 撤销"在 0255 之上继续叠层" · 见 D12 · 触发：用户原话"那才是我的原则……不像你自创术，层层加码且阻碍皇上直达"。
- `2026-12-10` 撤销 D15 与 D15 修正（图片缓存通道）· 见 D17 · 触发：用户原话"图片缓存是没价值！它是唯一阻碍我重复测试的价值。"

---

## 四、复核命令（别人能重跑，才叫判据）

| 判决 | 怎么自己看 |
|---|---|
| D01 | 裸 pycurl 打一条，打印 `NAMELOOKUP_TIME / CONNECT_TIME / APPCONNECT_TIME / STARTTRANSFER_TIME`，看 TLS 那列是否 0.00 |
| D02 | `curl -s <url> \| grep -o "_cf_chl_opt[^}]*"`，看 `cType:'managed'` |
| D03 | `curl -sI <url>`，看 403 时有没有 `cf-mitigated` |
| D04 | `curl -sv <302 的 url> -o f` 后看文件大小是否等于 302 的 `Content-Length` |
| D05 | `git` 无仓，用 `PycURL-DL-202612100255.zip` 里 `core\download.py` 原文对照分发点 |
| D06 | 造一个 82% 的半截文件，跑 `fetch()`，看失败文案是否带 `kept N/M` |
| D11 | 读 `lib\connect.c:125-133` 与 `opts\CURLMOPT_MAX_HOST_CONNECTIONS.md:30-49` 原文 |

**D20 · 同一域名同时几路：照 aria2 的默认，不自己编数**
现象：批量 20 张同域名，`7/20` 之后不动，Fail 为 0（没有任何一条报错——它们都还"活着"，只是拿不到首包）。
判断依据（全部原文，取自 `E:\source`）：
- `aria2\doc\manual-src\en\aria2c.rst:54-58` `-j, --max-concurrent-downloads` "Default: ``5``"；
- 同文件 `:183-186` `-x, --max-connection-per-server` "Default: ``1``"——一个服务器一条连接；
- 同文件 `:174-181` `--lowest-speed-limit` "Default: ``0``"，即**成熟实现的低速判死默认是关的**（这正是 D19 第二道被推翻的旁证）；
- 同文件 `:160-164` `--connect-timeout` "Default: ``60``"，且"After the connection is established, this option makes no effect and `--timeout` is used instead"；`:362-365` `-t, --timeout` "Default: ``60``"。
推论（不是我编的数）：同一域名同时在跑的路数 ≈ `-j` × `-x` = 5。0255 从来没设过 `CURLMOPT_MAX_HOST_CONNECTIONS`，libcurl 默认不限，于是 20 条一起排队。
落地：`core\multi.py:__init__` 里 `setopt(pycurl.M_MAX_HOST_CONNECTIONS, config.BATCH_MAX_HOST_CONNECTIONS)`（设 0 即关闭，回到 0255 行为）；新增 `config.BATCH_MAX_HOST_CONNECTIONS = 5`。
未落地（等用户点头）：连接建立后的总预算，照 aria2 `-t` 默认 60 的 `CURLOPT_TIMEOUT`。不加，就意味着"连上了但一个字节不来"的句柄仍可无限挂（D19 那个洞还在，只是被 5 路排队缩小了）。
回归：本地 5 文件 0.74 秒 5/5，字节数不变。
推翻条件：用户实测把 20 张跑完，完成数没有大于等于不设时的 7/20。

**D21 · 路数上限与"让位时间"必须成对；单给路数是自锁**
现象（用户实测）：只加 `BATCH_MAX_HOST_CONNECTIONS=5` 之后是 `6/20 OK:6 Fail:0`，比不加（`7/20`）更差，且"像每个文件都审查一样慢"。
机制（不是 GIL，不是 Python）：5 个句柄连上之后一个字节都不来，各自都没有任何预算到期（`CURLOPT_TIMEOUT=0`，`stall_guard` 只认首字节之后的 `dlnow`），于是 5 个路数位置被永久占满，第 6 张以后永远轮不到。**限路数却不给让位时间 = 自己把门锁上。**
落地：新增 `config.BATCH_NO_DATA_SECONDS = 60`；`curl_session.configure()` 在批量轴（有 `connect_timeout`）时设 `LOW_SPEED_LIMIT=1` + `LOW_SPEED_TIME=BATCH_NO_DATA_SECONDS`。`LOW_SPEED_LIMIT=1` 的语义就是"基本没有数据"，不是速度评分。
关于 60：aria2 `-t, --timeout` "Default: ``60``"（`aria2c.rst:362-365`），那个参数正是"连接建立之后的读写超时"（`:160-164` 原文说明连接建立后 connect-timeout 失效、由 timeout 接手）。这是整条链上唯一一个不是用户给的数，所以单独有一行可改。
与 D19 撤销那条的区别（防止被当成翻烧饼）：撤销的是 10 秒；10 秒小于该站点首包延迟，属误杀。60 秒取的是成熟实现的"连接后超时"默认值，且必须在限路数时存在，否则自锁。
回归：本地 5 文件 0.72 秒 5/5。
推翻条件：用户实测 `Fail` 上升而完成数不升（说明 60 也低于该站点首包延迟，那时该动的是这一行，不是再加一层）。

**D23 · 批量轴全部撤回：`core\multi.py` 与 0255 逐字节相同**
用户定调："批量模式不要排队、不要层层卡住加码"。做法：不再修补，直接 `Copy-Item _lab\p0255\core\multi.py` 覆盖回来。
证据：两份都是 11,859 字节，sha256 前 16 位均为 `FF23B0A0562C7CBE`（`Get-FileHash -Algorithm SHA256`）。
同时删掉我这轮新增的三个配置项（`CONNECT_TIMEOUT_BATCH`、`BATCH_MAX_HOST_CONNECTIONS`、`BATCH_NO_DATA_SECONDS`），
`curl_session.configure()` 里的低速判死块一并删掉（`connect_timeout` 参数留着，单文件轴路径一字未变）。
因此批量轴现在：无路数上限、无让位时间、无首字节判死、无连接预算差异 —— 0255 原样。
写入规则（防止再犯）：**批量轴不许再加"时间/速度/路数"类阈值**，除非先给出一个能区分"慢"与"死"的信号；现在没有这个信号，所以什么都不加。

**D22 · 批量轴这两层全部撤回 0（三次实测的走向）**
同一组 20 张、同一台机器、全是用户实测：
- 不限路数、无让位（0255 行为 + 连接预算 10）：`7/20 OK:7 Fail:0`
- 限 5 路、无让位：`6/20 OK:6 Fail:0`
- 限 5 路 + 60 秒让位：`1/20~3/20`，慢到"龟速"
结论：我这两层对这条链路都是负收益，已把 `BATCH_MAX_HOST_CONNECTIONS` 与 `BATCH_NO_DATA_SECONDS` 双双置 0，批量轴回到 0255 原样（代码留着，作为"设 0 即关"的开关）。
同时撤销一条方法论：本地 `127.0.0.1` 的回归跑（0.7 秒 5/5）对这条问题**零信息量** —— 本机没有 RTT、没有 TLS 握手、没有边缘排队，它只证明"代码不报错"。以后不许拿它当"看着不错"的证据。

**D24 · 中文路径的 URL 在交 libcurl 之前必须百分号编码（崩溃修复，不是加层）**
现象（用户实测）：`c https://raw.githubusercontent.com/.../测试资源imglist/[0001-0010].jpg aa` 在 `core\multi.py:87 curl.setopt(pycurl.URL, t.url)` 抛
`UnicodeEncodeError: 'ascii' codec can't encode characters in position 70-73`。
根因：pycurl 把 `setopt` 的 `str` 按 ascii 编成 C 字符串交给 libcurl，而 libcurl 的 `CURLOPT_URL` 只接受 ASCII URI。
这是 0255 就有的，与我之前的批量改动无关（同一行在 `_lab\p0255\core\multi.py:87`）。
落地：新增 `utils\url_utils.py: to_ascii()`（IRI→URI：路径/查询百分号编码，主机名走 IDNA，`%` 列入 safe 防二次编码，ASCII 输入原样返回即幂等）；
在 4 个下载入口的 `setopt(pycurl.URL, ...)` 前接上：`core\multi.py`、`core\download.py`（2 处）、`core\concurrent.py`（2 处）、`core\single_downloader.py`（2 处）。
复现与放行：原串 setopt 复现同一句错误（position 70-73 一致）；编码后 `setopt` 通过，且 `to_ascii` 对 ASCII URL 幂等。
`multi.py` 与 0255 的差异因此是 3 行（1 行 import + 1 行换 1 行），其余仍逐字相同 —— 这是修 bug，不是加层。
未动（不做多余扩散）：`scraper.py` / `media_downloader.py` / `bilibili.py` 的 URL 入口；需要时同一句照改。

**D25 · 批量主循环不是瓶颈（用户实测的两条对照）**
同一份代码、同一台机器、相隔不久的两次：
- `raw.githubusercontent.com` 100 张：`100/100 OK:100 Fail:0 Skip:0  Done in 4.011s`；
- `hentaidad.com` 20 张：`14/20 OK:10 Fail:0 Skip:4`，卡住，用户 Ctrl+C 中断。
结论一：并发派发、握手、多路复用、写盘、进度绘制这一整条在 4 秒内推完 100 个文件 —— 批量主循环不是瓶颈，"3.15t 无 GIL 被拖慢"不成立。
结论二：hentaidad 那 6 张拿不到字节，是**该站点或到它的这条路径**的问题，不是本项目代码的问题（同一程序同一时刻另一站点全通）。
结论三：`Fail:0` 是真的 —— 批量现在没有任何"连上之后不来字节"的判死（D23 撤干净了），所以它只会干等，不会报错。想要它不干等，就必须有窗口；窗口需要"慢/死"信号，而我们没有。这是取舍，不是缺陷。

**D26 · 批量收尾判据从"单条连接"换成"整批完成数"（`BATCH_QUIET_SECONDS`）**
现象（用户实测）：`supergirl-[1-242].webp` → `53/242 OK:53 Fail:0 Skip:0`，之后 3 分钟一动不动。
为什么 2 秒那条管不到：`stall_guard` 只在 `dlnow > 0` 之后才开表（`curl_session.py:118-138`，`state['active']` 初值 None），这 189 张一个字节都没来过，永远不开表。
为什么"把窗口前移"也不成立：那 53 张是秒成的、剩下的是"服务端收下请求却不回响应头"，两者不能用同一个窗口分开——一个 0.1 秒、一个无限。libcurl 只给"已下载字节数"与"时间"两个量（`CURLOPT_LOW_SPEED_LIMIT/TIME.md`、`lib/progress.c:130-169`），API 层没有"这条还有没有救"的信号。
所以判据换层级：**不判单条，判整批** —— 连续 N 秒没有任何文件完成，就收尾。批级判据只赌"这一批还有没有希望"，不误杀任何一条慢连接。
落地：`core\multi.py` `__init__` 读 `config.BATCH_QUIET_SECONDS`，`_finalize()` 刷新 `_last_progress`，主循环里 `time.time() - _last_progress > quiet` 就 break（`finally` 里原有的清理把句柄与文件关掉）。新增 `config.BATCH_QUIET_SECONDS = 60`（与 aria2 `-t` 默认 60 同值；设 0 = 关闭）。
收尾后：已落盘的字节保留，下一次同一条命令会把它们 `Skip` 掉继续，不需要重新下。
验证（本地、非站点测速）：不响应的本地端口 + 3 个 URL，判据临时设 2 秒 → 2.0 秒收尾；正常 5 文件批 0.71 秒 5/5，未被误伤。
推翻条件：用户实测出现"整批被提前收尾，但稍后同一命令能明显多完成"——那说明 N 小于该出口的恢复周期，改 `config.BATCH_QUIET_SECONDS` 一行。

**D27 · 批量=单条判死，每个文件只活 `STALL_TIMEOUT`（2 秒），从发出去那一刻开表**
用户定调（原话）："批量模式，每个文件都是小……每个文件只能活存活2秒，如果它的速率是死且超2秒直接判死。而不是单连接。你说那是管单连接，现在批量模式添加。"（这里的"单连接"指只有一个文件在跑的那种单文件轴）
落地：`curl_session.stall_guard(timeout, from_start=False)` 新增 `from_start` 参数；`True` 时 `state['active']` 初始就是创建时刻（不再等首个字节）；`core\multi.py:_start` 传 `from_start=True`。单文件轴（`download.py:426`）不传，仍是 0255 语义。
`config.BATCH_QUIET_SECONDS` 因此置 0 —— 单条判死已接管，整批空闲那一层不需要了。
代价（明确写下来）：首包超过 2 秒的文件会被中止并按 `MAX_RETRIES`（3）重试，三次都拿不到首包则记为 Fail。242 张这样的批，最坏约 `242/32 × (2×3+退避)` ≈ 45~60 秒收尾，不再无限干等。
验证（本地，三组）：
- 黑洞端口（接受连接、永不应答）3 个 → `Fail:3`，7.1 秒结束（2×3 次尝试 + 退避），不再挂；
- 滴流端口（每 300ms 一个字节，10 字节共 3 秒）→ `OK:1`，2.7 秒完成、落盘 10 字节，**慢但在动的不误杀**；
- 正常 5 文件（各 300KB）→ `OK:5`，0.3 秒。
推翻条件：用户实测"该拿到的文件因为 2 秒太短被记 Fail"——那时改 `config.STALL_TIMEOUT` 一行（批量与单文件共用这个值，单文件轴只在首字节之后计时，不受影响）。

**D28 · 同一批 242 张，窗口决定一切（用户实测的三个点）**
同一站点、同一台机器、同一批 URL，只改"判死窗口"：
- 无单条判死（0255 形态）：`53/242` 后 3 分钟不动，用户 Ctrl+C；
- 单条 2 秒（D27）：`242/242 OK:3 Fail:239  Done in 54.452s`，即全批被自己判死；
- 用户观感："一开始 2/242，等待延迟之后才通"——前 2 张是在 2 秒内就出字节的，其余的在服务端排队超过 2 秒。
结论：该站点对这台出口的**首字节延迟普遍大于 2 秒**，所以 2 秒窗口的"无情"在这条链路上等于全灭；而无限等又等于不结束。窗口是这个站唯一的杠杆，没有免费的第三条路。
（这也再次说明"速度"不是这里的变量：能出字节的那几张是秒成的，出不来的与快慢无关，只与服务端何时轮到有关。）

**D28 修正（同一天，用户第二次实测，推翻上一条的归因）**
同一份代码、同一个 2 秒窗口、同一批 242 张 URL，第二次跑：`242/242 OK:223 Fail:19  Done in 54.346s`。
两次对照：`OK:3` ↔ `OK:223`，相隔一次重跑，代码与配置一字未改。
所以上一条"该站点首字节延迟普遍大于 2 秒"是**错误的归因**——单次观测被当成了结论。真正的变量在服务端那一侧（哪台边缘应答、这一轮配额是否已满、连接被分到哪条路径），不在我们的窗口。
可复用的判断：2 秒窗口并没有系统性误杀，它只中止"那 2 秒里确实一个字节都没动"的连接；同一批里能出字节的照样出。剩下那 19 张属于"这一轮没轮到"，重跑同一条命令即可（已完成的会 Skip）。

**D29 · 增量重跑是这个链路的正解（三次收敛的实测）**
同一批 242 张，同一条命令连跑三次（代码与配置未变，只靠 `Skip` 累积已完成）：
`OK:3/Fail:239` → `OK:10/Fail:9/Skip:223` →（再跑之前是 `OK:223/Fail:19`）。
第三轮 `242/242 OK:10 Fail:9 Skip:223 Done in 19.519s`：`Skip:223` 证明前两轮成果全在盘上，第三轮只打剩下 19 张、拿到 10 张。
结论：在这条"服务端按连接排队/配额"的链路上，判死窗口不必大，**增量重跑**才是解法 —— 每轮只处理剩余，成本随剩余量下降，不浪费已落盘的字节。

**D30 · 一条命令跑到底：判死=这一趟没成（不是这个文件没救），批次内部自动多轮**
用户定调（原话）："再跑再跑，此产品会劝走玩家。"——把"重跑同一条命令"这种手工续跑推给用户，等于产品不成立。
查出两个真问题（都在 0255 里）：
1. `code == 1`（`CURLE_ABORTED_BY_CALLBACK`）在 `_reap` 里被当成终局 `_finalize(...'aborted')`，**扣都不扣尝试次数、也不重排队**。所以 `stall_guard` 一返回 1，这个文件就直接记 Fail —— 上一版 `OK:3 Fail:239` 有一大半是这么来的。
2. 批次没有"多轮"概念：`_finalize` 即终局，用户只能人工重跑。
落地（`core\multi.py`）：
- `_start()` 把 guard 包一层 `_guard`，返回 1 时把该 `Transfer` 记进 `self._stalled`（`Transfer` 有 `__slots__`，不能挂自定义属性，所以标记放在批次自己的集合里）。
- `_reap()` 里 `code == 1` 分两支：`in self._stalled` → 扣一次尝试、`last_reason='no data in 2s'`、`_requeue()`；否则仍按外部中止处理。
- 失败项进 `self._parked`；一轮走完（`not handles and not pending`）时，若 `self.ok > self._pass_ok`（这一轮比上一轮基线有新增），把 `_parked` 全部复活（重置 `attempts_left`、`offset` 取盘上字节数、`failed -= 1`）再来一轮；**一整轮零新增**才收尾。
  依据：判据来自这一批自己的推进量，不靠猜一个巨大的窗口；真死的文件不会让它无限转（零新增那轮就停）。
验证（本地）：2 个秒成 + 3 个"前 3 次收下请求不回"的混合批 → 一条命令 `OK:5 Fail:0`，9.2 秒（第一轮 2 个，第二轮补齐 3 个）；正常 5 文件 0.33 秒 `OK:5`；纯挂死（全零新增）→ 一轮后收尾，不无限转。
现象说明（避免误读进度行）：复活时 `failed` 会被扣回，所以中途 `Fail:` 会先涨后落，最终值才是真的。

**D31 · 基准结果：一条命令 242/242，22.306 秒（用户实测）**
`c .../supergirl-157632271-[1-242].webp 2026-12-supergirl` → `242/242 OK:242 Fail:0 Skip:0  Done in 22.306s`。
这是 D27+D30 之后第一次"全取"。三个要点缺一不可：单文件从发出那刻起只活 `STALL_TIMEOUT`（位置轮得快）；
被掐掉的算"这一趟没成"（扣一次尝试、重排队），不是判死；一轮走完若有新增就复活失败的再来一轮，零新增才收尾。
不再需要人工重跑，也不再需要用 Ctrl+C 结束。此后的回退判据：同一批要重跑超过一次，或出现"必须按 Ctrl+C 才结束"，说明这三条里有一条被改坏。

工作树与 0255 的差异，随时可复算（`zipfile` + `difflib` 逐文件比对 .py）：

```
config.py +55 -9 | core/cf_clearance.py +2 -1 | core/concurrent.py +24 -3
core/curl_session.py +40 -3 | core/download.py +137 -35 | main.py +9 -1
utils/console.py +13 -0 | utils/firefox_cookies.py +4 -1
```

`core/download.py` 的 +137/-35 就是"层层加码"的那一层，全部是我的字。

