#!/usr/bin/env python3
"""解密：用 bin/um.exe 解开加密音频，产物按相对结构归档到输出目录。"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from store import Batch

ENCRYPTED_EXT = {
    # QQ 音乐
    ".mgg", ".mgg1", ".mggl", ".mflac", ".mflac0", ".mflach",
    ".qmc0", ".qmc2", ".qmc3", ".qmc4", ".qmc6", ".qmc8", ".qmcflac", ".qmcogg",
    # 酷狗 / 酷我 / 网易云 / 虾米 / 其他
    ".kgm", ".kgma", ".kwm", ".ncm", ".xm", ".x2m", ".x3m",
    ".tm0", ".tm2", ".tm3", ".tm6", ".vpr", ".tkm", ".mmp4",
    ".bkcmp3", ".bkcflac", ".bkcm4a", ".bkcogg", ".bkcwav", ".bkcwma", ".bkcape",
}
# 判断「产物已存在」时看的扩展名；也用于拒绝把非音频当成功
MEDIA_EXT = {".flac", ".mp3", ".ogg", ".m4a", ".aac", ".wav", ".ape", ".wma", ".opus"}

NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def um_exe() -> Path:
    """解密内核位置：优先 Electron 注入的 QQTOOL_UM，其次按开发态/打包态目录推断。"""
    override = os.environ.get("QQTOOL_UM")
    if override:
        return Path(override)
    here = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
    for candidate in (here / "um.exe", here.parent / "bin" / "um.exe"):
        if candidate.exists():
            return candidate
    return here.parent / "bin" / "um.exe"


def magic_ok(path: Path) -> bool:
    """产物头校验：确认真的解出了音频，避免把垃圾当成功再删源。"""
    try:
        with path.open("rb") as fh:
            buf = fh.read(12)
    except OSError:
        return False
    if len(buf) < 4:
        return False
    ext = path.suffix.lower()
    if ext == ".flac":
        return buf[:4] == b"fLaC"
    if ext == ".ogg":
        return buf[:4] == b"OggS"
    if ext == ".wav":
        return buf[:4] == b"RIFF"
    if ext == ".mp3":
        return buf[:3] == b"ID3" or (buf[0] == 0xFF and buf[1] & 0xE0 == 0xE0)
    if ext == ".m4a":
        return len(buf) >= 8 and buf[4:8] == b"ftyp"
    return True


def run_item(item: dict, options: dict, token, batch: Batch) -> dict:
    src = Path(item["src"])
    rel = Path(item["rel"])
    out_root = Path(options["out"])
    parent = out_root / rel.parent
    base = rel.stem

    if not src.exists():
        return {"state": "failed", "note": "源文件不存在"}

    # 已有同名产物就跳过：避免用新下载的低音质覆盖旧的高音质
    if not options.get("overwrite"):
        for ext in MEDIA_EXT:
            if (parent / f"{base}{ext}").exists():
                return {"state": "skipped", "note": "产物已存在"}

    tmp = batch.work / "tmp" / f'i{item["i"]}'
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)

    um = um_exe()
    if not um.exists():
        return {"state": "failed", "note": f"缺少解密内核：{um}"}

    proc = subprocess.Popen(
        [str(um), "-i", str(src), "-o", str(tmp)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        creationflags=NO_WINDOW,
    )
    token.procs.add(proc)
    try:
        try:
            code = proc.wait(timeout=900)
        except subprocess.TimeoutExpired:
            proc.kill()
            code = -1
            timed_out = True
        else:
            timed_out = False
        log = (proc.stdout.read() or b"").decode("utf-8", "replace") if proc.stdout else ""
    finally:
        token.procs.discard(proc)

    decoded = [p for p in tmp.rglob("*") if p.is_file() and magic_ok(p)]
    if timed_out:
        shutil.rmtree(tmp, ignore_errors=True)
        return {"state": "failed", "note": "解密超时（900s）"}
    if code != 0 or not decoded:
        shutil.rmtree(tmp, ignore_errors=True)
        tail = " ".join(log.split())[-300:]
        return {"state": "failed", "note": f"um 退出码 {code}{'：' + tail if tail else ''}"}

    produced = []
    for dec in decoded:
        dst = parent / f"{base}{dec.suffix.lower()}"
        parent.mkdir(parents=True, exist_ok=True)
        if dst.exists() and options.get("overwrite"):
            dst.unlink()
        shutil.move(str(dec), str(dst))
        produced.append(dst.name)
    shutil.rmtree(tmp, ignore_errors=True)

    if options.get("remove_source"):
        try:
            src.unlink()
        except OSError:
            return {"state": "done", "note": f"已产出 {' + '.join(produced)}，源文件被占用未能删除",
                    "out": str(parent)}
    return {"state": "done", "note": " + ".join(produced), "out": str(parent)}
