#!/usr/bin/env python3
"""标签：规范化 / 补封面歌词 / 纠错，三阶段逐文件执行，预览 → 写入 → 回滚。

复用 backend/media 下的三个脚本（原样拷贝自 QQMusicDownload），只调用其纯函数。
"""
from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "media"))

import fill_media as fm  # noqa: E402
import normalize_tags as nz  # noqa: E402
import sync_tags as sy  # noqa: E402
from mutagen.flac import FLAC  # noqa: E402
from mutagen.id3 import TALB, Encoding  # noqa: E402

AUDIO_EXT = {".flac", ".mp3"}
STEPS = ("normalize", "fetch", "sync")
JOURNAL_LOCK = threading.Lock()


def _steps(options: dict) -> list[str]:
    wanted = options.get("steps") or list(STEPS)
    return [s for s in STEPS if s in wanted]


def _labels(values: list[str] | None) -> str:
    if not values:
        return "（空）"
    return "/".join(values)


def preview(path: Path, options: dict) -> dict:
    """只读预演：返回 {summary: [将改动], match: 匹配来源, note: 说明}。"""
    res = {"summary": [], "match": "", "note": ""}
    steps = _steps(options)

    if "normalize" in steps:
        add, drop, unresolved = nz.plan(path)
        for name, values in add.items():
            res["summary"].append(f"{name}: {values[0] if len(values) == 1 else values!r}")
        for name in drop:
            res["summary"].append(f"- {name}")
        if unresolved:
            res["note"] = "无法确定 " + ", ".join(unresolved)

    if "fetch" in steps:
        report = fm.process(
            path,
            False,
            bool(options.get("cover", True)),
            bool(options.get("lyrics", True)),
            options.get("source", "auto"),
        )
        res["summary"] += report["added"]
        if report["match"]:
            res["match"] = report["match"]
        if report["reason"] and not report["added"]:
            res["note"] = report["reason"]

    if "sync" in steps:
        planned = sy.plan(path)
        if planned:
            changes, cand, before = planned
            for field, values in changes.items():
                res["summary"].append(f"{field}: {_labels(before.get(field))} → {_labels(values)}")
            detail = cand["detail"]
            res["match"] = res["match"] or f"{detail.get('name') or cand.get('name')} / {cand['singer_joined']}"

    return res


def apply_item(path: Path, options: dict, journal_path: Path) -> dict:
    """真正写盘，每个阶段写一条 journal，供回滚。"""
    res = {"summary": [], "match": "", "note": ""}
    steps = _steps(options)
    kind = path.suffix.lower()[1:]
    is_flac = path.suffix.lower() == ".flac"

    if "normalize" in steps:
        add, drop, unresolved = nz.plan(path)
        if unresolved:
            res["note"] = "无法确定 " + ", ".join(unresolved)
        if add or drop:
            keys = nz.writer_keys(path, add, drop)
            before = nz.snapshot(path, keys)
            _journal(journal_path, {"stage": "normalize", "path": str(path), "kind": kind,
                                    "touched": keys, "before": before})
            if is_flac:
                nz.apply_flac(path, add, drop)
            else:
                nz.apply_id3(path, add, drop)
            for name, values in add.items():
                res["summary"].append(f"{name}: {values[0] if len(values) == 1 else values!r}")
            for name in drop:
                res["summary"].append(f"- {name}")

    if "fetch" in steps:
        report = fm.process(
            path,
            True,
            bool(options.get("cover", True)),
            bool(options.get("lyrics", True)),
            options.get("source", "auto"),
        )
        res["summary"] += report["added"]
        if report["match"]:
            res["match"] = report["match"]
        if report["reason"] and not report["added"]:
            res["note"] = report["reason"]
        if report["added"]:
            _journal(journal_path, {"stage": "fetch", "path": str(path),
                                    "added": report["added"], "album_before": report["album_before"]})

    if "sync" in steps:
        planned = sy.plan(path)
        if planned:
            changes, cand, before = planned
            _journal(journal_path, {"stage": "sync", "path": str(path), "kind": kind, "before": before})
            sy.write_tags(path, changes)
            for field, values in changes.items():
                res["summary"].append(f"{field}: {_labels(before.get(field))} → {_labels(values)}")
            detail = cand["detail"]
            res["match"] = res["match"] or f"{detail.get('name') or cand.get('name')} / {cand['singer_joined']}"

    return res


def _journal(path: Path, entry: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with JOURNAL_LOCK, path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def run_item(item: dict, options: dict, token, batch) -> dict:
    """预览或写入一个文件；完全无改动记 skipped。"""
    path = Path(item["src"])
    if not path.exists():
        return {"state": "failed", "note": "文件不存在"}
    apply = batch.raw["mode"] == "apply"
    try:
        result = apply_item(path, options, batch.journal) if apply else preview(path, options)
    except Exception as exc:  # noqa: BLE001 - 单个坏文件不阻断整批
        return {"state": "failed", "note": f"{type(exc).__name__}: {exc}"}
    changed = bool(result["summary"])
    if not changed:
        return {"state": "skipped", "note": result["note"] or "无需处理", "match": result["match"]}
    return {"state": "done", "summary": result["summary"], "match": result["match"],
            "note": result["note"]}


# ---- 回滚 -------------------------------------------------------------------
def rollback(journal_path: Path) -> dict:
    if not journal_path.exists():
        return {"ok": False, "error": "没有可回滚的记录"}
    entries = []
    for line in journal_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            entries.append(json.loads(line))

    restored = failed = 0
    for entry in reversed(entries):
        path = Path(entry["path"])
        try:
            if entry["stage"] == "normalize":
                _undo_normalize(path, entry)
            elif entry["stage"] == "fetch":
                _undo_fetch(path, entry)
            else:
                sy.write_tags(path, entry["before"])
            restored += 1
        except Exception:  # noqa: BLE001 - 单个文件回滚失败继续
            failed += 1
    try:
        journal_path.unlink()
    except OSError:
        pass
    return {"ok": True, "restored": restored, "failed": failed}


def _undo_normalize(path: Path, entry: dict) -> None:
    if entry["kind"] == "flac":
        audio = FLAC(path)
        if audio.tags is None:
            audio.add_tags()
        tags = audio.tags
        for key in entry["touched"]:
            for actual in [k for k in list(tags.keys()) if k.lower() == key.lower()]:
                del tags[actual]
            if key in entry["before"]:
                tags[key] = entry["before"][key]
        audio.save()
        return
    tags = nz.load_id3(path)
    for frame in entry["touched"]:
        tags.delall(frame.upper())
        if frame in entry["before"]:
            tags.add(nz.FRAME_CLS[frame.upper()](encoding=Encoding.UTF16, text=entry["before"][frame]))
    tags.update_to_v23()
    tags.save(path, v2_version=3)


def _undo_fetch(path: Path, entry: dict) -> None:
    added = entry["added"]
    if path.suffix.lower() == ".flac":
        audio = FLAC(path)
        if "封面" in added:
            audio.clear_pictures()
        if "歌词" in added and audio.tags is not None:
            for key in [k for k in list(audio.tags.keys()) if k.lower() in ("lyrics", "unsyncedlyrics")]:
                del audio.tags[key]
        if "专辑" in added:
            audio["ALBUM"] = entry["album_before"] or ""
        audio.save()
        return
    tags = nz.load_id3(path)
    if "封面" in added:
        tags.delall("APIC")
    if "歌词" in added:
        tags.delall("USLT")
        tags.delall("SYLT")
    if "专辑" in added:
        tags.delall("TALB")
        if entry["album_before"]:
            tags.add(TALB(encoding=Encoding.UTF16, text=[entry["album_before"]]))
    tags.update_to_v23()
    tags.save(path, v2_version=3)
