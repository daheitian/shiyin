# 拾音（见室听写）

把录音、播客与长文安静地整理成稿。

- **本地离线转写**：TinyASR（WebAssembly）在浏览器内完成语音识别，本地音频文件不上传服务器。
- **麦克风录音转写**：口述、会议、访谈现场直接录，录完即转。
- **链接转写与剪藏**：音频 / 播客 / B站 / YouTube 链接转文字稿；普通网页与 X 链接剪藏正文（标题、作者、日期），正文提取不调用 AI。
- **时间轴与字幕**：默认保留逐词时间戳，支持导出 `.txt` 与 `.srt` 字幕。
- **对谈模式**：本地说话人分离 + 逐词时间戳，区分发言人整理对谈稿。
- **见室读本成册**：A5 版式 PDF（服务器排版、不留存）与 EPUB（本机生成，可直接导入微信读书）。
- **本机数据存储**：文稿与逐词时间戳保存在浏览器 IndexedDB，支持 JSON 备份导入导出、离线与缓存管理、同步到 Notion / ima。

## 隐私架构（可审计）

| 数据 | 去向 |
| --- | --- |
| 本地上传的音频 / 视频文件、麦克风录音 | 只在浏览器内解码与识别，**不上传服务器** |
| 链接音频 | 由 `server.py` 代为请求并流式转发给浏览器，**不落盘** |
| 网页 / X 正文剪藏 | 由 `server.py` 代为抓取（X 经第三方 fxtwitter），正文提取在本机离线完成 |
| 成册 PDF | 文本 POST 到 `/api/booklet` 用 ReportLab 生成 PDF，内存中生成、不保存 |
| 同步 Notion / ima | 文本与凭证经服务器转发给对应服务，服务器不保存 |

详细说明见应用内 `privacy.html`、`terms.html`、`licenses.html`。

## 本地运行

环境：Python 3.10+（仅服务端中转与成册需要 Python；模型推理全部在浏览器 WebAssembly 中完成）。

```bash
pip install -r requirements.txt
python server.py
# 默认监听 0.0.0.0:8000，可通过环境变量 PORT 修改
```

浏览器打开 `http://127.0.0.1:8000/` 即可使用。服务端依赖仅 `yt-dlp`（链接解析）与 `reportlab`（PDF 排版）；不装也能启动，但对应链接解析与 PDF 成册功能不可用。

## 目录结构

```text
index.html          主应用（UI + 识别调度 + 剪藏提取 + 存储 + 授权校验）
booklet.js          EPUB / 小册本机排版逻辑
server.py           本地/自托管 HTTP 服务（静态文件、链接解析、音频流式中转、成册 PDF、Notion/ima 转发）
booklet_pdf.py      ReportLab A5 版式 PDF 生成
sw.js               Service Worker（静态资源离线缓存）
fonts/              霞鹜新致宋字体
assets/web/         TinyASR WASM 与 RNNoise 降噪
assets/models/      声学模型、语言配置、VAD 与语种识别模型（压缩分发）
assets/diar/        对谈模式：ONNX Runtime、语音分段与声纹模型
assets/proof/       拼写检查词典与网页正文提取器 webxtract
assets/licenses/    GPL-3.0 许可证全文
licenses.html       第三方组件许可与 GPL 源码获取说明
privacy.html        隐私政策
terms.html          用户协议（含买断权益与退款规则）
```

## 第三方组件与许可证

语音识别核心 **TinyASR** 采用 **GPL-3.0**（`assets/web/tinyasr-relaxed.wasm` 为上游未修改构建）。本项目公开完整源码以符合 GPL-3.0 要求并便于审计。其余组件许可（Silero VAD、pyannote segmentation、CAM++、ONNX Runtime、RNNoise、Typo.js、webxtract、霞鹜字体等）见 `licenses.html`。

本仓库不包含授权码签发私钥；Pro 授权采用 ES256 非对称签名，私钥由作者离线保管，前端仅用内嵌公钥做本机校验。
