# 0001 — Electron 界面 + Python 后端，走 stdio JSONL

- 状态：已采纳（2026-12-19）
- 影响面：整个应用的运行时形态，改动等于重写

## 背景

两个功能的能力都已在别处存在：解密是 `um.exe`（Go 单文件 CLI），标签是三个依赖 `mutagen` + `requests` 的 Python 脚本，合计 1200 行且已经过实战验证。界面要求拖入文件夹即处理、条目级进度、断点续跑、简约美观。

## 决定

- 界面用 **Electron**（原生 HTML/CSS/JS，无构建步骤）。
- 后端是**一个 Python 进程**，通过 stdin/stdout 的 **JSONL** 协议与 Electron 主进程通信，不监听端口、不引入 HTTP/token。
- 解密由 Python 侧 spawn `um.exe`；标签直接 import 现有脚本的纯函数，不重写。

## 备选与落选原因

| 方案 | 落选原因 |
| --- | --- |
| 纯 Python + PySide6 | 单运行时、体积更小，但"简约美观"要靠手写 QSS，成本高于 HTML/CSS |
| 纯 Electron/Node | 解密无非是 spawn CLI，但标签写入没有成熟的 TagLib 写库，等于重写 1200 行逻辑 |
| 本地 Web（FastAPI + 浏览器） | 浏览器拿不到拖入文件的绝对路径，写盘做不到 |
| Tauri | 本机无 Rust 工具链，换取的是这里并不需要的体积收益 |

## 代价

- 两个运行时：用户机器需要 Python 3.10+ 与 `mutagen`/`requests`；缺依赖时界面顶部直接显示缺什么。
- 协议是自建的：`backend/selftest.py` 与 `QQTOOL_SMOKE=1` 分别覆盖协议层与 Electron 接线，防止静默失配。
- 放弃用 HTTP 换来的是：没有端口占用、没有鉴权面、没有 CORS；后端唯一的客户就是 Electron 主进程。
