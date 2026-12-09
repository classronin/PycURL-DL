### PycURL-DL

基于 pycurl / libcurl 的下载器。一条下载路径、一个句柄、一个 `.part`，单文件与批量共用同一份规则，没有两套会各自漂移的实现。

```
c <URL>                          下载一个文件（默认行为）
c <URL> 文件名                    下载并改名
c <URL>[1-93].webp 目录           范围批量
c -p <页面URL> [目录]             抓页面里的图
c -m <URL>                        直链视频 / HLS
c https://github.com/.../x.zip    自动套镜像，失败再直连
```

选项：`-o 目录` 输出目录（优先级最高）、`-c N` 并发、`--no-resume` 关闭续传、`-N` 抓图时取 `<img> src` 而不是 `<a>` 原图。

---

## 结构

| 文件 | 职责 |
|---|---|
| `main.py` | 只做参数解析与路由（file / page / media / batch） |
| `core/download.py` | 唯一的下载引擎：续传、416、Range 被忽略、Content-Disposition、校验和、重试 |
| `core/concurrent.py` | 单文件多连接分段下载（Surge 式 Large chunks + HealthCheck），不可分段就回落 `download.py` |
| `core/batch_downloader.py` | 批量入口：调用 `core/multi.py` 的单线程 CurlMulti 事件驱动 |
| `core/multi.py` | 单线程 CurlMulti（perform+select+info_read）+ DNS 预解析 RESOLVE，一个 URL 一条 easy handle |
| `core/curl_session.py` | 句柄工厂：连接级选项、请求头、Cookie、CF 通行证注入 |
| `core/scraper.py` | 页面抓图（`<a>` 原图 > srcset 最大 > src） |
| `core/media_downloader.py` | 直链视频与 HLS（分片合并，有 ffmpeg 就转 mp4） |
| `core/cf_clearance.py` | 从 Firefox 的 cookies.sqlite 取 cf_clearance + 配套 UA |
| `utils/` | 账本、路径、格式化、终端输出、Cookie 库、请求头 |

账本（coreutils `SHA256SUMS` 格式）放在 `%LOCALAPPDATA%\PycURL-DL\ledger\<目录哈希>\`，**不落进下载目录**。重跑时先比 hash，一致就零请求跳过；没有记录的历史文件才退回容器标记 + 远端长度。

---

## 行为依据（不凭记忆）

| 行为 | 出处 |
|---|---|
| 续传只发 Range，服务器回 200 说明忽略 Range，必须作废 `.part` | `docs/libcurl/opts/CURLOPT_RESUME_FROM.md` |
| 416 = 请求起点超出资源长度，本地已不小于远端 | RFC 9110 §15.5.16 |
| 停滞判死：`dlnow` 停涨超 `STALL_TIMEOUT` 由 XFERINFOFUNCTION 返回 1 即时中止 | `docs/libcurl/opts/CURLOPT_XFERINFOFUNCTION.md` |
| 一线程一 easy handle 才允许并行，且必须 `NOSIGNAL=1` | `docs/libcurl/libcurl-thread.md` |
| 批量走 multi 单线程多传输，select 型写法 = perform + select + info_read | `docs/libcurl/libcurl-multi.md` |
| 无 c-ares/threaded-resolver 时 DNS 会阻塞 multi，用 RESOLVE 预填 DNS 缓存 | `docs/libcurl/libcurl-multi.md` BLOCKING、`CURLOPT_RESOLVE.md` |
| 单文件分段：chunk=size/conn 取大块，慢段 <0.3×均值重启，无数据达阈值即掐 | Surge `docs/OPTIMIZATIONS.md`、`strategy/concurrent/{downloader,health}.go` |
| Range 的 `X-Y` 是闭区间（`bytes=X-Y` 含两端） | `docs/libcurl/opts/CURLOPT_RANGE.md` |
| 校验和账本行格式 `<hash><空格><空格或*><文件名>` | coreutils `src/cksum.c` |

---

## 安装

```
git clone https://github.com/classronin/PycURL-DL
cd PycURL-DL
uv venv
uv pip install -r requirements.txt
```

## C.bat（放进 PATH）

```
@echo off
chcp 65001 >nul
uv run --project "%SCRIPTS%\PycURL-DL" "%SCRIPTS%\PycURL-DL\main.py" %*
```

---

## 输出

单文件：`44.35KB/131.62KB  33.7% 42.16 KB/s`，结束行 `Done in 2.052s`（绿）/ `Done in 1m52s (1 failed)`（黄）/ `Failed in 1m2s`（红）。

批量：`92/93  OK:92 Fail:1 Skip:0`，失败逐个一行 `Failed: <文件名>  (<原因>)`，原因来自 curl 错误码或 HTTP 状态。

时长格式：60 秒内保留毫秒，超过折成 `1m52s` / `1h2m5s` / `135d23h59m59s`。
