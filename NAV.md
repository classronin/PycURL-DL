# 导航（先读这一页）

改动任何文件之前，按这个顺序进门：

**本页 → `DECISIONS.md`（已判决，不许翻）→ `AGENTS.md`（踩过的坑）→ 代码**

三份文件不许互相抄：
- 本页：**从哪进门、现在长什么样**。不写结论。
- `DECISIONS.md`：**已经判过的事**。一个结论只有一处原文，只增不改。
- `AGENTS.md`：**犯过的错**，一行一条，防复发。

---

## 一、一条命令怎么走

`c <URL>` → `E:\Env\Scripts\C.bat` → `main.py` → `core\download.py: fetch()`

| 环节 | 位置 |
|---|---|
| 判定下一步 | `core\download.py: judge()` → `done` / `retry` / `retry_clearance` / `fail` |
| 失败文案 | `core\download.py: _fail_reason()`（必须带 `kept N/M`） |
| 换握手外套再连 | `core\impersonate_fetch.py: try_download()`（curl_cffi `firefox160`；失败返回 None 交回 pycurl；D16） |
| 新下载的分段 | `core\concurrent.py: try_segment()` → `_Segmented` |
| 有 `.pcdl` 的续传 | `core\single_downloader.py: try_segment()`（16KiB bitfield） |
| 驱动（含 Ctrl+C） | `core\curl_session.py: drive()` = `CurlMulti` + `perform()` + `select(0.2)` |
| 停滞判死 | `core\curl_session.py: stall_guard()`（只认零字节） |
| 凭证 | `core\cf_clearance.py: ensure_clearance()`，入口在 `fetch()` 第一行之前 |
| 读浏览器缓存 | `utils\firefox_cookies.py`（`cookies.sqlite`，共享读） |

## 二、当前分工（两轴，不共享阈值）

| 轴 | 引擎 | 并发单位 | 谁限"几路" | 判死 |
|---|---|---|---|---|
| 单文件 | 新下载 → `concurrent`；有 `.pcdl` → `single_downloader` | 段(range) | `CURLMOPT_MAX_HOST_CONNECTIONS` = 段数（D11） | 字节不涨才算死 |
| 批量 | `core\multi.py` | 文件 | `CURLMOPT_MAX_TOTAL_CONNECTIONS` = 全局预算（D11） | 连接阶段按 `CONNECT_TIMEOUT_BATCH`（10）到期即弃；拿到字节后不再由 stall_guard 判（D19） |

<!-- 基线：`PycURL-DL-202612100255.zip` 原文 + 四条修补（DECISIONS.md D12）；两个引擎都还没设 multi 级上限（D11） -->

## 三、文件职责

- `main.py` — CLI 分发：默认下载文件，`-p` 抓图（`core\scraper.py`），`-m` 流媒体（`core\media_downloader.py`），B 站走 `core\bilibili.py`
- `config.py` — **唯一的调参面，全部是用户的**。改值前先读 `DECISIONS.md`
- `core\download.py` — 单文件主流程、首包判定、`judge()`、收尾改名
- `core\impersonate_fetch.py` — curl_cffi 握手外套：单文件模式先在 `config.IMPERSONATE` 下试一趟指纹连接，失败即返回 None（D16）
- `core\concurrent.py` — 分段引擎（用户原实现，非我重写）
- `core\single_downloader.py` — 续传引擎，持久化只存"哪些字节已落盘"
- `core\multi.py` — 批量轴
- `core\curl_session.py` — 句柄配置、`prepare()`、`drive()`、`stall_guard()`
- `core\cf_clearance.py` — 只做 cookie + 配套 UA 成对注入，不启浏览器
- `utils\` — 文件、cookie、进度行、manifest、UA
- `package.bat` → `package.ps1` — 打包（bat 注释一律英文）

## 四、查机制去哪（`E:\source`，只读）

| 问题 | 位置 |
|---|---|
| 什么算慢 / 算超时 | `curl\lib\progress.c:130-169`（`pgrs_speedcheck`）、`docs\libcurl\opts\CURLOPT_LOW_SPEED_LIMIT.md` |
| 续传凭什么合法 | `docs\libcurl\opts\CURLOPT_RESUME_FROM.md`、`lib\http.c` 的 416 分支 |
| 3xx 的正文 | `curl\lib\http.c:2589-2600`（`ignorebody`） |
| multi 怎么驱动 | `pycurl\src\multi.c:1407`（`info_read` 三元组）、`:1430`（`do_multi_select`） |
| 几路连接 | `Surge\internal\strategy\concurrent\downloader.go:82-137` |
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
- `utils\cf_edge.py` 只剩 `.pyc`
- `README.md` 第 3 行与代码不一致
