# qqtool

本地音乐工具，两个功能、一个窗口：**解密**加密音频、**整理**音乐标签。拖入文件夹或文件即可处理，中断后从上次进度续跑。

![解密（亮色）](docs/shots/decrypt-light.png)

![标签（深色）](docs/shots/tag-dark.png)

## 下载

从 [Releases](../../releases) 下载 `qqtool-<版本>.exe`（免安装单文件，约 106 MB），双击即用；**不需要装 Python**、不需要解压、不写注册表。

> 未做代码签名，Windows 可能提示「未知发布者」。用 U 盘 / 局域网 / 聊天工具传过去的文件一般不会有提示；从浏览器下载被拦时点「更多信息 → 仍要运行」，或在文件属性里勾「解除锁定」。

## 托盘

关闭窗口只是隐藏到系统托盘，正在跑的批次继续在后台跑：

- 单击 / 双击托盘图标：恢复主窗口
- 右键：显示主窗口 / 退出 qqtool（只有这个才是真正的退出）
- 首次关窗口会弹一条系统通知提醒还在后台运行

## 两个功能

### 解密

把 QQ 音乐 / 酷狗 / 酷我 / 网易云等加密音频解开，产物按源目录结构归档。

1. 递归扫描拖入的路径，挑出加密扩展名（`.mflac .mgg .qmc* .kgm .ncm .kwm .vpr .bkc*` …）。
2. 每条交给 `um.exe` 解到临时目录 → **校验产物文件头**（不是音频就算失败，绝不拿垃圾当成功）→ 按相对路径搬进输出目录。
3. 输出目录默认 `<源目录>_out`，可改：`专辑A/01.mflac` → `_out/专辑A/01.flac`。
4. 已有同名产物默认**跳过**（避免低音质覆盖高音质）；源文件默认**保留**，勾选后才删除。
5. 并发默认 4 —— 瓶颈是磁盘 I/O 而不是 CPU。

### 标签

三个阶段可各自勾选，逐文件顺序执行：

| 步骤 | 做什么 | 联网 |
| --- | --- | --- |
| 规范化 | 去空白、补缺失字段（从「歌手 - 歌名」文件名推断）、删写入器噪声标签、MP3 统一 ID3v2.3 | 否 |
| 补封面/歌词 | QQ 音乐 + 网易云匹配，写内嵌封面与 LRC 歌词 | 是 |
| 纠错 | 标题/歌手与匹配结果冲突时修正，缺专辑时补 | 是 |

流程是 **预览 → 写入**：预览只读地列出每个文件会改什么、匹配到哪首歌；点「写入」才落盘，写入记 journal，`回滚本次` 按 journal 反向恢复。去重、置信度校验沿用原脚本规则（歌名相似度 + 歌手双重校验，匹配不上就跳过，不猜）。

只处理 `.flac` / `.mp3`。

## 断点续跑

- 批次状态落在 `%LOCALAPPDATA%\qqtool\batches\<id>.json`（原子写 + 1 秒节流），条目粒度记录。
- 关窗口、崩溃、重启后重开：顶部出现「上次批次未完成，继续 / 删除」。
- 续跑只重排 `pending` 条目，已完成的不再碰；中断时正在跑的那条回到 `pending` 重做。
- 同一时刻只跑一个批次（避免两个作业抢磁盘）。

## 从源码运行

需要 Windows + Python 3.10+（`py` 启动器）+ Node.js 20+。

```bat
npm install
pip install -r backend\requirements.txt
npm start
```

也可以直接用 `scripts\run.cmd`（自动装依赖并启动）。

## 打包

```bat
npm run build:exe
```

两步：PyInstaller 按 `backend/qqtool-backend.spec` 把 Python 后端打成 `dist/backend/qqtool-backend.exe`（内置 mutagen / requests / 三个标签模块），electron-builder 再把它和 `bin/um.exe` 塞进 `resources/`，产出 `dist/out/qqtool-<版本>.exe`。

> 首次安装 Electron 二进制时如果卡在 GitHub，设置镜像：`set ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/`

### 自动发布（GitHub Actions）

`.github/workflows/release.yml`：

- 推 `v*` tag → Windows runner 上构建后端 exe + 便携 exe，生成 `SHA256SUMS.txt`，上传到同名 Release（已存在则覆盖附件）
- 手动 `workflow_dispatch` → 只构建并把 exe 作为 Actions artifact 留档，不动 Release

发版流程：改 `package.json` 版本号并提交 → `git tag vX.Y.Z && git push origin vX.Y.Z`。

## 自检

```bash
# 协议 + 解密 + 暂停/续跑 + 标签预览/写入/回滚（用一首加密样本和一首 flac 走完整链路）
py backend/selftest.py --sample "C:\...\某首.mflac" --flac "C:\...\某首.flac"

# Electron 层：preload / IPC / 页签行为（含主题按钮不切页签的回归）
QQTOOL_SMOKE=1 npx electron .
```

`QQTOOL_SMOKE=1` 时还可叠加截图目检，参数见 `electron-smoke.js` 顶部注释（`QQTOOL_SHOT*`）。

## 目录

```
main.js / preload.js      Electron 壳：窗口、托盘、后端生命周期、IPC、目录选择
electron-smoke.js         渲染层自检（仅 QQTOOL_SMOKE 时加载）
renderer/                 界面：原生 HTML/CSS/JS，无构建步骤
backend/main.py           stdio JSONL 协议 + 批次队列
backend/decrypt.py        um.exe 驱动、产物校验、归档
backend/tagging.py        标签预览 / 写入 / 回滚
backend/media/            标签三件套（来自 QQMusicDownload，只调用纯函数）
backend/store.py          批次状态落盘
backend/selftest.py       后端自检
backend/qqtool-backend.spec  PyInstaller 打包配置
bin/um.exe                解密内核（unlock-music CLI v0.2.0-beta.2）
build/                    应用图标（icon.html 是图形源）
scripts/run.cmd           开发态一键启动 / 自检 / 打包
docs/                     ADR、术语表、图标说明、截图
.github/workflows/        release.yml（tag 触发构建 + 发布）
```

设计取舍见 [`docs/adr/0001-electron-python-split.md`](docs/adr/0001-electron-python-split.md)，领域术语见 [`GLOSSARY.md`](GLOSSARY.md)。

## 不做的事

不下载、不登录、不转码、不云同步、不写 m4a/ogg 标签。标签联网仅使用 QQ 音乐与网易云的公开接口。

## 免责声明

仅供个人对自己有权处理的音频文件使用。使用前请遵守相关服务条款与著作权法律：不得用于破解付费内容、不得对外分发处理结果。解密内核 `bin/um.exe` 来自 [unlock-music](https://git.unlock-music.dev/um/cli)（MIT）；图标图形来自 [lucide](https://lucide.dev)（ISC）。
