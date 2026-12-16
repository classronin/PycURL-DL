### PycURL-DL

基于 pycurl / libcurl 的下载器。两条轴各司其职：

- **单文件轴**：分段并行 + 16KiB bitfield + `.part.pcdl` 续传（高速且持久）
- **批量轴**：单线程 CurlMulti + 内存 16KiB 缺块表（无情且极速，不落 `.pcdl` / `.db` / `.claim`）

```
c <URL>                          下载一个文件（默认行为）
c <URL> 文件名                    下载并改名
c <URL>[1-93].webp 目录           范围批量
c -p <页面URL> [目录]             抓页面里的图
c -m <URL>                        直链视频 / HLS
c https://github.com/.../x.zip    直连优先，镜像并发探测后做故障转移
```

选项：`-o 目录` 输出目录（优先级最高）、`-c N` 并发、`--no-resume` 关闭续传、`-N` 抓图时取 `<img> src` 而不是 `<a>` 原图。

---

## 支持的站点/内容

### 专用渠道适配

| 站点 | 支持链接/内容 | 说明 |
|---|---|---|
| **Bilibili** | `bilibili.com` 视频 / 番剧（`/video/BV...`、`av...`、`/bangumi/play/ep...`/`ss...`）、`b23.tv` 短链、`bilibili.tv` | 通过 `channels/bilibili.py` 取流；DASH 音视频分离时需要 `ffmpeg` 合并；登录态/Cookie 自动读 Firefox 缓存 |
| **Bilibili CDN 直链** | `*.bilivideo.com`、`*.bilivideo.cn`、`*.hdslb.com`，以及猫抓等插件复制的 `/upgcxcode/.../*.m4s`、`*.mp4` | 自动带上 `Referer: https://www.bilibili.com/video/`，解决 403 |
| **微信视频号** | `weixin.qq.com/sph/...` 分享链接（或视频号短 ID） | 通过 `channels/wechat.py` 解析（公开接口 / 元宝线路），视频直链走统一 `fetch` |
| **小红书** | `xiaohongshu.com` 笔记链接、`xhslink.com` 分享短链 | 通过 `channels/xiaohongshu.py` 解析；无水印视频/原图，登录态自动读 Firefox 缓存 |
| **抖音** | `v.douyin.com` 分享短链、`douyin.com/video/...`、`iesdouyin.com/share/...` | 从 `DouYinChannelsParser` 复制为 `channels/douyin.py`：本地无头 Chromium+公开接口并发解析，选最高码率无水印 MP4；视频/图片下载统一走 `fetch` |

### 通用下载（不挑站点）

| 类型 | 说明 |
|---|---|
| **任意 HTTP/HTTPS 直链文件** | 默认 `c <URL>`；大文件自动分段、Range 续传、`.part.pcdl` 断点恢复；无后缀名按 `Content-Disposition` / `Content-Type` / 文件头魔数补扩展名（如 `<...>/download` → 真名 `.mp4`） |
| **范围批量** | `c <URL前缀>[1-110]<后缀> 目录` 或 `[001-012]`，同一页面的大量图片/分片直接并发下；内存拼图，2 秒超时只补缺块 |
| **网页抓图 `-p`** | 任意 HTML 页面：优先 `<a>` 原图，其次 `srcset` 最大图，最后 `<img> src`；可指定输出目录、格式过滤、`-N` 改取 `src`。已实测图库站（如 `hentaidad.com` 画廊页） |
| **直链视频 / HLS `-m`** | 直链视频（含 302 跳转到预签名 S3）与 `.m3u8` HLS 分片；支持主列表选最高码率、`EXT-X-BYTERANGE`/`EXT-X-MAP`（fMP4）、进度显示、断点停止与分片重试；HLS 合并后若本机有 `ffmpeg` 可转 mp4。已实测 `porntubeai.com` 的 `/api/videos/.../download` 直链 |

### 镜像/加速站点

| 站点 | 规则 |
|---|---|
| **GitHub** | `github.com` 直连优先，失败按 `config.GITHUB_MIRRORS` 并发探测后故障转移 |
| **HuggingFace** | `huggingface.co` 自动换成 `hf-mirror.com` 候选 |
| **Blender** | `download.blender.org/release/...` 自动走阿里云镜像候选 |

### 需要站点/Cookie 的情况

- Cloudflare 站点：自动从 Firefox 的 `cookies.sqlite` 取 `cf_clearance` + 配套 UA 注入；不会启动浏览器，也不会跑 JS 挑战。
- 需要登录的渠道（B 站高画质、小红书登录可见笔记等）：先在 Firefox 里登录，工具直接读缓存 Cookie。
- 站点自身不支持分段/忽略 `Range`：自动回落单连接，不会写坏文件。

---

## 安装

```
git clone https://github.com/classronin/PycURL-DL
cd PycURL-DL
uv venv
uv pip install -r requirements.txt
```

## C.cmd（放进 PATH）

```
@echo off
"%SCRIPTS%\PycURL-DL\.venv\Scripts\python.exe" "%SCRIPTS%\PycURL-DL\main.py" %*
```

---

