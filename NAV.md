# 导航（先读这一页）

改动任何文件之前，按这个顺序进门：

**本页 → `DECISIONS.md`（已判决，不许翻）→ `AGENTS.md`（踩过的坑）→ 代码**

三份文件不许互相抄：
- 本页：**从哪进门、现在长什么样**。不写结论。
- `DECISIONS.md`：**已经判过的事**。一个结论只有一处原文，只增不改。
- `AGENTS.md`：**犯过的错**，一行一条，防复发。

---

## 一、一条命令怎么走

`c <URL>` → `E:\Env\Scripts\C.cmd` → `main.py: main()`

| 环节 | 位置 |
|---|---|
| 来源预筛 / 分派 | `main.py: pick_channel()`（按域名懒加载渠道）；其余模式懒加载 `fetch`/`media`/`scraper`/`batch` |
| 镜像候选 | `mirror/__init__.py: candidates()` → `mirror/github.py` / `huggingface.py` / `blender.py` |
| 单文件入口 | `fetch/download.py: download_file()` → `fetch()` |
| 候选探测 | `transport/probe.py: probe_candidates()`（每候选 5s 并发；全灭哨兵交回单连接） |
| 分段引擎 | `engine/segmented.py: try_segment()` → `Engine.run()`（新下载与 `.pcdl` 续传同一套） |
| 单连接回落 | `fetch/download.py: _fetch_single()`（同 handle `RESUME_FROM` 重试） |
| 判定下一步 | `fetch/transfer.py: judge()` → `done` / `retry` / `retry_clearance` / `fail` |
| 失败文案 | `fetch/transfer.py: fail_reason()`（带 `kept N/M`） |
| 收尾/成品判定 | `delivery.py: already_have()` / `finish()` / `resolve_paths()`；无后缀时调 `naming.ensure_suffix()` |
| 来源规则 | `sources.py: apply(url)`（`fetch()` 进门调用；`batch/engine.py: download_many()` 也调用） |
| 后缀推断 | `naming.py: suffix_for_ctype()` / `sniff_suffix()` / `ensure_suffix()` |
| 换握手外套 | `transport/impersonate_fetch.py: try_download()`（D16） |
| 驱动（含 Ctrl+C） | `transport/curl_session.py: drive()` = `CurlMulti` + `perform()` + `select(0.2)` |
| 停滞判死 | `transport/curl_session.py: stall_guard()`（只认零字节） |
| 凭证 | `transport/cf_clearance.py: ensure_clearance()` |
| 读浏览器缓存 | `utils/firefox_cookies.py`（`cookies.sqlite`，共享读） |
| 渠道 | `channels/bilibili.py` / `wechat.py` / `xiaohongshu.py`，各自 `download()` 返回 `result.Result`，媒体走 `fetch` |
| 批量轴 | `batch/downloader.py: run_batch_downloads()` → `batch/engine.py: download_many()`；缺块表/写入器 `batch/blocks.py` |
| 页面抓图 | `scraper/scraper.py: scrape_images()` → `batch/downloader.py` |
| 流媒体 | `media/downloader.py: sniff()` / `download_media()` |
| 旧分段实现 | `legacy/concurrent.py`（保留在盘上，不再被调用） |

## 二、当前分工（两轴，不共享阈值）

| 轴 | 引擎 | 并发单位 | 谁限"几路" | 判死 |
|---|---|---|---|---|
| 单文件 | `engine/segmented.py`（新下载与续传同一套；不可分段回落 `fetch/download.py: _fetch_single`） | 段(range) | 候选并发探测；分段连接数 `conn_count()` | libcurl `LOW_SPEED_LIMIT`/`LOW_SPEED_TIME` + `stall_guard` |
| 批量 | `batch/engine.py` | 文件 | `CURLMOPT_MAX_TOTAL_CONNECTIONS` = 全局预算（D11） | 连接阶段按 `CONNECT_TIMEOUT_BATCH`（10）到期即弃；拿到字节后不再由 stall_guard 判（D19） |

## 三、文件职责

- `main.py` — 唯一入口：参数解析、网址来源预筛、按需懒加载分派（渠道 / 默认文件 / `-p` / `-m` / 范围批量）
- `config.py` — **唯一的调参面，全部是用户的**。改值前先读 `DECISIONS.md`
- `result.py` — 统一 `Result(ok, reason, skipped)`
- `naming.py` — 文件名后缀推断：Content-Type + 文件头魔数（`/download` 这类无后缀名收尾补 `.mp4`）
- `sources.py` — 来源规则：按 URL 形状登记插件/第三方直链需要的请求头（B站 CDN `/upgcxcode/*.m4s` → `Referer: https://www.bilibili.com/video/`）
- `delivery.py` — 本地路径、成品判定、原子收尾、manifest
- `mirror/` — 纯候选地址解析（github 直连优先+镜像、huggingface 换 hf-mirror、blender 走阿里云）
- `channels/` — 站点解析与入口（bilibili、wechat、xiaohongshu）；下载统一走 `fetch`
- `fetch/` — `download.py` 单文件协调层 + `transfer.py` 状态/判定（LazyWriter/Transfer/judge）
- `engine/segmented.py` — 单文件分段引擎（StealWork/HedgeWork/HealthCheck/16KiB bitfield）
- `batch/` — `downloader.py` 批量入口 + `engine.py` 单线程 CurlMulti 批量轴
- `scraper/scraper.py` — 页面抓图（`<a>` 原图 > srcset 最大 > src）
- `media/downloader.py` — 直链视频与 HLS
- `transport/` — `curl_session.py` 句柄/驱动、`cf_clearance.py` 凭证、`impersonate_fetch.py` 握手外套、`probe.py` 远端探测
- `legacy/concurrent.py` — 旧分段实现，保留不调用
- `utils/` — 文件、cookie、进度行、manifest、UA
- `_lab/` — 本地验证脚本（range_srv / verify_*）
- `package.bat` → `package.ps1` — 打包（bat 注释一律英文）

## 四、查机制去哪（`E:\source`，只读）

| 问题 | 位置 |
|---|---|
| 什么算慢 / 算超时 | `curl\lib\progress.c:130-169`（`pgrs_speedcheck`）、`docs\libcurl\opts\CURLOPT_LOW_SPEED_LIMIT.md` |
| 续传凭什么合法 | `docs\libcurl\opts\CURLOPT_RESUME_FROM.md`、`lib\http.c` 的 416 分支 |
| 3xx 的正文 | `curl\lib\http.c:2589-2600`（`ignorebody`） |
| multi 怎么驱动 | `pycurl\src\multi.c:1407`（`info_read` 三元组）、`:1430`（`do_multi_select`） |
| 几路连接 | `Surge\internal\engine\concurrent\downloader.go:63-106` |
| 持久化单位 | `aria2\doc\manual-src\en\technical-notes.rst` |
| 项间预算 | `yt-dlp\yt_dlp\downloader\fragment.py:485` |

## 五、维护规则

1. 改结构（分工、引擎归属、持久化单位）→ **同一次**就改本页。过期导航比没有导航更坏。
2. 本页不写结论。结论只进 `DECISIONS.md`，一件事只有一处原文。
3. 每条都要指到可执行位置（`文件:函数` / `源码:行`），不写"某处"。
4. 判决必须带可复核锚点（`DECISIONS.md` 规矩 5），并能在"四、复核命令"里重跑出来。

## 六、待办

- 项间轴：全局连接预算 ÷ 在跑项数（`fragment.py:485`），不是每项各开 N 条
- 批量侧也落同一套 16KiB bitfield
- 小红书适配需要用户实测真实链接（解析与 fetch 已接入，网络行为未测）
- README 第 3 行已同步为当前结构

## 七、文件名与占位（2026-12-16 D54）

- 定名规则：`delivery.py: target_for()`（真名 > URL 名，无后缀按 Content-Type 补；纯函数在 `naming.py`）
- 写前占名：`delivery.py: claim_target()` / `release_claim()`（进程内内存 set + 锁，不落 `.claim`，冲突 `name-2.ext`；D61）
- 调用点：`fetch/download.py: fetch()`（无后缀预探）/`_fetch_single()`（响应头后占名）、`engine/segmented.py: try_segment()`、`batch/engine.py: _Batch.on_header/_finalize`