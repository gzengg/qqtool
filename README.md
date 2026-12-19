# qqtool

本地音乐工具，两个功能、一个窗口：

- **解密**：把 QQ 音乐 / 酷狗 / 酷我 / 网易云等加密音频解开，按相对结构归档到输出目录。
- **标签**：规范化标签、补内嵌封面与歌词、纠错标题/歌手；先预览，确认后写入，可回滚。

拖入文件夹或文件即可处理，中途中断后可从上次进度续跑。界面简约、常驻内存小、万级文件不卡列表。

## 运行

```bash
npm install      # 首次
npm start
```

依赖（一次性）：

- Windows + Python 3.10+（`py` 启动器），并 `pip install mutagen requests`
- Node.js 20+（只用来跑 Electron）
- `bin/um.exe`：解密内核（已内置，来自 [unlock-music CLI](https://git.unlock-music.dev/um/cli) v0.2.0-beta.2）

## 两个功能的语义

### 解密

1. 递归扫描拖入的路径，挑出加密扩展名（`.mflac .mgg .qmc* .kgm .ncm .kwm .vpr .bkc*` …）。
2. 每条交给 `um.exe` 解到临时目录 → **校验产物文件头**（不是音频就算失败）→ 按源相对路径搬到输出目录。
3. 输出目录默认 `<源目录>_out`，可在选项里改；`专辑A/01.mflac` → `_out/专辑A/01.flac`。
4. 已有同名产物默认**跳过**（避免低音质覆盖高音质）；源文件默认**保留**，勾选后才删除。
5. 并发默认 4（瓶颈是磁盘 I/O，不是 CPU）。

### 标签

三个阶段，可各自勾选，逐文件顺序执行：

| 步骤 | 做什么 | 联网 |
| --- | --- | --- |
| 规范化 | 去空白、补缺失字段（从「歌手 - 歌名」文件名推断）、删写入器噪声标签、MP3 统一 ID3v2.3 | 否 |
| 补封面/歌词 | QQ 音乐 + 网易云匹配，写内嵌封面与 LRC 歌词 | 是 |
| 纠错 | 标题/歌手与匹配结果冲突时修正，缺专辑时补 | 是 |

流程是 **预览 → 写入**：预览只读地列出每个文件会改什么、匹配到哪首歌；点「写入」才落盘，写入记录 journal，「回滚本次」按 journal 反向恢复。

只处理 `.flac` / `.mp3`。

## 断点续跑

- 每个批次的状态落在 `%LOCALAPPDATA%\qqtool\batches\<id>.json`（原子写 + 1s 节流），条目粒度记录。
- 关窗口、崩溃、重启后重开：顶部出现「上次批次未完成，继续 / 删除」。
- 续跑只重排 `pending` 条目，已完成的不再碰；进行中被中断的那一条回到 `pending` 重做。

## 目录

```
main.js / preload.js     Electron 壳：窗口、Python 后端生命周期、IPC、目录选择
renderer/                界面（原生 HTML/CSS/JS，无构建步骤）
backend/main.py          stdio JSONL 协议 + 批次队列（同一时刻只跑一个批次）
backend/decrypt.py       um.exe 驱动 + 产物校验 + 归档
backend/tagging.py       预览 / 写入 / 回滚
backend/media/           标签三件套（原样来自 QQMusicDownload，只调用纯函数）
backend/store.py         批次状态落盘
backend/selftest.py      自检脚本
bin/um.exe               解密内核
```

## 打包

```bash
npm run build:exe   # → dist/out/qqtool-0.1.0.exe（免安装单文件，约 106 MB）
```

两步：`build:backend` 用 PyInstaller 把 Python 后端打成 `dist/backend/qqtool-backend.exe`（含 mutagen / requests / 三个标签模块），`electron-builder --win portable` 再把它和 `bin/um.exe` 打进 `resources/`。

打包产物在别人机器上**不需要 Python**：主进程检测到 `app.isPackaged` 就直接跑 `resources/backend/qqtool-backend.exe`，并通过 `QQTOOL_UM` 指向 `resources/bin/um.exe`。

## 自检

```bash
# 协议 + 解密 + 暂停/续跑 + 标签预览/写入/回滚（用一首加密样本和一首 flac 走完整链路）
py backend/selftest.py --sample "C:\...\某首.mflac" --flac "C:\...\某首.flac"

# 只跑 Electron 层（preload / IPC / 渲染层接上了没有），无需人工点界面
QQTOOL_SMOKE=1 npx electron .

# 叠加截图目检：先载入目录、可跑一遍、可指定主题，再截图退出
#   QQTOOL_SHOT=<png>			 截图路径
#   QQTOOL_SHOT_DIR=<目录>		 先载入这个目录
#   QQTOOL_SHOT_FEATURE=decrypt|tag	 哪个页签
#   QQTOOL_SHOT_RUN=1			 接着真的跑一遍
#   QQTOOL_SHOT_THEME=light|dark	 强制主题
```

## 不做的事

不下载、不登录、不转码、不云同步、不支持 m4a/ogg 写标签。标签联网使用 QQ 音乐与网易云的公开接口；请只对自己有权处理的文件使用。

## 来源

解密内核与三个标签脚本来自本机 `E:\QQMusicDownload`（`Tools/um.exe`、`app/media/*.py`），此处复制使用，未改动其行为。
