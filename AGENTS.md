# 执行前必读（本项目）

任何改动 `E:\Env\Scripts\PycURL-DL` 的动作之前，先读完本文件。
它记的是**已经犯过的错**和**用户已经定下的设计**，用来防止重复。

---

## 一、用户已经定下的设计（不许改，改之前必须先问）

1. **两个模式，不是分层**
   - 单文件模式：**高速且持久**
   - 批量模式：**无情且极速**
   - 并发单位也不同：单文件是段(range)，批量是文件。两轴绝不共享一套阈值。
2. **凭证全部来自浏览器缓存**，不启动浏览器、不模拟指纹
   - `utils/firefox_cookies.py` 读 `cookies.sqlite`（`CreateFileW` 带 `FILE_SHARE_READ|WRITE|DELETE`，浏览器开着也能读）
   - UA 先读 `prefs.js` 的 `general.useragent.override`，没有才用 `compatibility.ini` 的版本拼
   - `core/cf_clearance.py` 只做"cookie + 配套 UA 成对注入"，不弹浏览器
   - **不做** curl-impersonate / 浏览器模拟。理由：凭证整串从缓存搬来就不需要碰指纹。
3. **CLI 语义**
   - `c <URL>` = 下载文件（默认）
   - `-p` = 网页抓图，`-m` = 流媒体
   - 只有 `github.com` 套镜像；`huggingface.co` → `hf-mirror.com`
   - 输出全英文（`Done in Ns` / `Failed`），不出中文
4. **不做的事**
   - 不运行/调试任何 EXE（用户手动测）
   - 不生成调试 Log
   - 不用 `chcp 65001`
   - 不删用户自己的文件、不擅自删 `config.py` 里的调参项

---

## 二、已经犯过的低级错误（每条都别再犯）

| 错误 | 事实 / 正确做法 |
|---|---|
| 自造 `.pcdl.manifest.json` 存 URL | 凭证有寿命（签名 URL、SESSDATA、cf_clearance TTL），持久化**只能存"哪些字节已落盘"**，续传必须重走适配层 |
| 用 `RESUME_SPAN`、`STALL_TIMEOUT_LOW`、`SLOW_WORKER_THRESHOLD=0`、`_TAIL_FLOOR` 修单次现象 | 单事件补丁，用户明确否决。要按"模式"组织，判据用文档里已有的名字 |
| `_Segmented.__init__` 里 `_last_total_t = 0.0` | `time.monotonic()` 是开机秒数（数千），`now - 0 > 120` 恒真 → **分段从第 0 秒就整单回落单连接** |
| `_probe()` 里 `TIMEOUT=3` | gh-proxy 的 `Range:0-0` 头部往返 1.0~4.1s 抖动，3 秒会超时；用 `HEADER_TIMEOUT`(10) |
| 连接数硬写 24 | 超出镜像容忍度，6~8 条排队 25 秒拿不到字节。按 Surge `round(sqrt(sizeMB))`，上限 16 → 126.71MB 得 11 |
| 进度条挂在 multi 主循环里每 0.2 秒遍历所有段求和 | 那是第二条进度通路，占用了下载作业。`CURLOPT_XFERINFOFUNCTION.md` + `lib/progress.c:531-534`：libcurl 自带 1 秒节流；批量模式的进度必须**旁路、非阻塞、可丢帧** |
| 理解成"批量模式不该显示速度条" | 用户原话是**"进度条不干扰下载的作业"**，不是不显示 |
| 自造"两个敌人：误杀/重来" | 用户否决：那是凭记忆。用文档里的判据名：`LOW_SPEED_LIMIT`+`LOW_SPEED_TIME`、`CURLOPT_RANGE`/`CURLOPT_RESUME_FROM` + `Content-Range` |
| 用反复测速代替读源码 | 用户原话："测量是 AI 最喜欢的毒药"。单次测速在本网络无重复性（98s / 148s / 327s 同 URL 同代码） |
| **删掉 `core\concurrent.py`** | 那是用户自己 26KB 的实现。已从快照还原，默认路径仍走它 |
| 顺手删 `config.py` 里的 `SEGMENT_STALL_TIMEOUT` 等 5 项 | 那是用户的调参面，不该跟着重写一起消失 |
| 声称 "cf_clearance 绑 TLS 指纹" | 未从源码核实，已撤。真遇到"cookie 在、仍 403 challenge"再查 |
| `package.bat` 写中文 `rem` | cmd 按 GBK 读，报 `'??源码' is not recognized`。bat 注释一律英文 |
| `_dispatch` 只读 `holes()` 就派活 | `holes()` 只读 bitfield，**刚派出、还没写字节的区间仍是洞** → 所有连接被派到同一段，重复下载同一段。必须扣掉 in-flight |
| 只按"空出来的洞"派活 | 尾巴只剩 2~3 个洞时，只有 2~3 条连接在搬，其余空转。要 `StealWork`：偷正在跑那条的剩余一半，writer 用 `stop_at` 在中间收笔 |

| 用 `fdset()` + `socket_action(fd,ev)` 自己驱动 multi | 违反两份官方文档：`docs/libcurl/curl_multi_fdset.md` 原文“The curl_multi_perform(3) function should be called as soon as one of them is ready”——fdset 的搭档是 perform()，不是 socket_action；`docs/libcurl/curl_multi_socket_action.md` 的 TYPICAL USAGE 第 2、3 步要求**先**设 `CURLMOPT_SOCKETFUNCTION` + `CURLMOPT_TIMERFUNCTION`，正文：“informs the application about updates in the socket status by doing none, one, or multiple calls to the socket callback function”。没有 socket 回调就没人告诉你等哪个 fd，实测表现是 fdset 反复吐同一个可写 fd、连接挂到 CONNECTTIMEOUT（curl 28） |

| 解压 `PycURL-DL-202612090301.zip` 后 B 站不工作 | 那个包**没有** `bilibili.py`，而 `main.py`/`download.py` 里的分发点也一并丢了，`c <b站链接>` 会走到单文件路径报 “looks like a web page”。`bilibili.py` 在 12-10 快照里，需要重新接：`main.py` 里单链接且 `is_bilibili()` 就先走 `bilibili.download(..., progress_factory=ProgressLine)`。另 `curl_session` 必须提供 `set_site_headers/set_site_cookies`（站点级 Referer/Cookie 覆盖全局头），否则 `_ensure_context()` 直接 AttributeError |

---

## 三、源码地图（`E:\source`，只读，禁止修改/Linking）

| 仓 | 管什么 | 关键位置 |
|---|---|---|
| `github.com/curl/curl` | 机制：什么算慢/算超时、续传凭什么合法 | `lib/progress.c:130-169` `pgrs_speedcheck`（两参数任一为 0 直接返回；paused 豁免；回升清零；满 `low_speed_time` 给 `CURLE_OPERATION_TIMEDOUT`；每 1000ms 重挂 `EXPIRE_SPEEDCHECK`）；`lib/multi.c:266` `multi->multiplexing = TRUE` 默认；`docs/libcurl/opts/CURLMOPT_PIPELINING.md` |
| `github.com/pycurl/pycurl` | 驱动纪律：循环怎么走 | `src/multi.c:1430-1479` `do_multi_select`（`max_fd < 0` → `n = 0` 不睡；`Py_BEGIN_ALLOW_THREADS`）；方法表无 `poll`/`wait`，只有 `perform`/`select`/`timeout` |
| `github.com/SurgeDM/Surge` | 策略：几路、怎么分、判死豁免 | `internal/strategy/concurrent/downloader.go:82-137` `InitialConnectionCount`；`worker.go` `StealWork`/`clampWriteToStopAt`/`LastActivity`；`health.go` paused/grace 豁免 |
| `github.com/aria2/aria2` | 层级分工 + 持久化单位 | `doc/manual-src/en/aria2c.rst:60-64`（`-j` 限项、`-s`/`-k` 限项内）；`doc/manual-src/en/technical-notes.rst` control file 是**两级**：整文件 BITFIELD 按 `PIECE LENGTH` 分片，另有 `NUM IN-FLIGHT PIECE` + 每片子 bitfield，`line 96` "each bit represents 16KiB chunk" |
| `github.com/yt-dlp/yt-dlp` | 项间轴的预算口径 | `yt_dlp/options.py:1014-1016` `-N` 默认 1；`downloader/fragment.py:485-486` `max_workers = ceil(N / max_progress)` —— `-N` 是**总预算**，不是每项 |
| `github.com/lexiforest/curl_cffi` | 指纹那一层（本项目**不用**） | `requests/utils.py:247-476` 依赖 `TLS_EXTENSION_ORDER`/`TLS_GREASE`/`HTTP2_SETTINGS` 等补丁选项；本机 pycurl 只有 `SSL_CIPHER_LIST`/`SSL_EC_CURVES`/`TLS13_CIPHERS` |
| `github.com/nilaoda/BBDown\BBDown-1.6.3` | B 站适配（不是 git 仓，是解压的 release） | `README.md:99` `-c/--cookie`；`json-api-doc.md` server 模式 `/add-task`，一个视频=一个任务 |

---

## 四、当前状态

- 单文件模式落在 `core/single_downloader.py`（唯一一处）：
  Surge 式 `round(sqrt(sizeMB))` 起步连接数、block 对齐切分、`StealWork` 偷尾部（writer 用 `stop_at` 收笔）、
  判死交给 libcurl `LOW_SPEED_LIMIT`/`LOW_SPEED_TIME`；持久化是 `.part.pcdl` 的 16KiB bitfield，只存"哪些已落盘"。
- `core/concurrent.py` 保留在盘上（你的原实现），**不再被 `download.py` 调用**；`download.py` 只认 `single_downloader`。
- `config.py`、`core/download.py` 已回退到 `PycURL-DL_src_20261210_000953.zip` 的快照内容（除 `download.py` 那三行调用点）。
- 快照：`PycURL-DL_src_20261210_000953.zip`（干净源码，27 文件）、`PycURL-DL-202612090301.zip`（你的工作目录整包，51 条，含 `single_downloader`/`cf_edge` 的 .pyc）。
- 打包：`package.bat` → `package.ps1`（时间戳到秒）。
- `.part` 是稀疏文件：`st_size` **不能当进度**；进度只认 bitfield（或 `sum(seg.offset - seg.start)`）。
- 进度回调由 `curl_session.configure()` 统一兜底：默认挂 `_noop_progress` 占住 `XFERINFOFUNCTION`，所以不会漏 libcurl 自带进度表；要自己的进度/停滞判死就覆盖它。**不要**用 `NOPROGRESS=1` 图省事——`CURLOPT_NOPROGRESS.md` 写明它会把 `XFERINFOFUNCTION` 一并停掉，`stall_guard` 就失效。
- 镜像跳转只吃一次：`concurrent._probe()` 与 `download.remote_probe()` 都返回 `EFFECTIVE_URL`，分段引擎拿跳转后的真实地址（ex: hf-mirror.com → cas-bridge.xethub.hf.co），不再每条连接各走一次 302。签名地址有寿命，只在本轮复用；`single_downloader` 续传时重探一次拿新地址，总长仍以本地 `.pcdl` 为准。


---

## 五、待办

1. 项间轴按 `fragment.py:485` 的口径改：**全局连接预算 ÷ 同时在跑的项数**，不再是每项各开 N 条
2. 批量侧（`core/multi.py`）也落到同一套 16KiB bitfield
3. `utils/cf_edge.py` 只剩 `.pyc`（`utils\__pycache__\cf_edge.cpython-315.pyc`，15,738 字节），`.py` 全盘找不到
4. README 第 3 行"`_probe` 用 3 秒"与代码（`HEADER_TIMEOUT`=10）不一致

---

## 六、动手前的五个自问

1. 这条改动是在改**模式**，还是在补**这一次的现象**？
2. 我引用的判据，是源码/文档里的原名，还是我自己编的词？
3. 我要改/删的文件，是不是用户自己写的那份？快照里有吗？
4. 我是不是又在用"跑一次看数字"代替读源码？
5. 改完写进 `CHANGELOG.md` 了吗？

## 七、批量轴的完成通知（已实施，`config.BATCH_NOTIFY`）

`curl/docs/libcurl/opts/CURLMOPT_NOTIFYFUNCTION.md`（Added-in 8.17.0，本机 libcurl 8.23 有）：
原文“This can eliminate the need to constantly interrogate the multi handle to observe such changes”，
通知类型 `CURLMNOTIFY_INFO_READ`（有新消息可 `info_read`）、`CURLMNOTIFY_EASY_DONE`（某 easy 完成）。
pycurl 侧对应 `CurlMulti.notify_enable/notify_disable`（`doc/curlmultiobject.rst:42-44`）。

实现：`core/multi.py _Batch.__init__` 里 `setopt(M_NOTIFYFUNCTION, self._on_notify)` + `notify_enable(M_NOTIFY_INFO_READ)`，
必须在 add_handle 之前调（`pycurl/src/multi.c:878` `PYCURL_REQUIRE_NOT_RUNNING`）；回调签名 `(notification, easy)`
（`multi.c:561-620`，`Py_BuildValue("(IO)")`）。回调里只置 `_msg_ready` 标志，收尸在主循环做。
主循环只在 `_msg_ready` 或 `running != len(self.handles)` 时 `info_read`——后者是兜底，判据是
`curl_multi_perform.md` 的 “number of still running transfers”。
`_draw` 有 0.2 秒节流，收尾必须强制刷一次，否则最后几个完成数停在旧行。
