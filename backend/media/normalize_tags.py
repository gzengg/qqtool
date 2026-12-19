#!/usr/bin/env python3
"""批量规范化本地音乐标签（离线、幂等、可回滚）。

规则：
  - title / artist / album / genre 去掉首尾空白、合并连续空白、丢弃空值
  - 缺 title / artist / album 时，从文件名 "歌手 - 歌名" 推断（只补空，不覆盖已有值）
  - 删除写入器噪声标签：encoder / TSSE / TENC
  - MP3 统一重写为 ID3v2.3 + UTF-16
  - 保留封面、歌词、id、年份、音轨号等其余字段；不改文件名、不联网

用法：
  py app/media/normalize_tags.py "C:\\Users\\Administrator\\Music\\flac"          # 空跑，只打印
  py app/media/normalize_tags.py "C:\\Users\\Administrator\\Music\\flac" --apply  # 写入并记日志
  py app/media/normalize_tags.py --rollback "C:\\...\\flac\\.normalize_tags.journal.jsonl"

依赖：pip install mutagen
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from mutagen.flac import FLAC
from mutagen.id3 import ID3, TALB, TCON, TENC, TIT2, TPE1, TSSE, Encoding, TextFrame
from mutagen.id3._util import ID3NoHeaderError

AUDIO_EXT = {".flac", ".mp3"}
CORE = ("title", "artist", "album")
NOISE = {"encoder", "tsse", "tenc"}
FRAME = {"title": "TIT2", "artist": "TPE1", "album": "TALB", "genre": "TCON"}
FRAME_CLS = {"TIT2": TIT2, "TPE1": TPE1, "TALB": TALB, "TCON": TCON, "TSSE": TSSE, "TENC": TENC}
WS = re.compile(r"\s+")


def clean(value: str) -> str:
    return WS.sub(" ", value.replace("\x00", "")).strip()


def infer_from_name(stem: str) -> dict[str, str]:
    """文件名形如 "歌手 - 歌名"；两侧带空格的下划线视为被替换的非法分隔符。"""
    if " - " not in stem:
        return {}
    artist, title = stem.split(" - ", 1)
    return {"artist": artist.replace(" _ ", " / ").strip(), "title": title.strip()}


def load_id3(path: Path) -> ID3:
    try:
        return ID3(path)
    except ID3NoHeaderError:
        return ID3()


def flac_values(tags, name: str) -> list[str] | None:
    if tags is None:
        return None
    for key in list(tags.keys()):
        if key.lower() == name:
            return [str(x) for x in tags[key]]
    return None


def id3_values(tags: ID3, name: str) -> list[str] | None:
    frame = FRAME.get(name, name.upper())
    values = [str(x) for f in tags.getall(frame) for x in f.text]
    return values or None


def plan(path: Path) -> tuple[dict[str, list[str]], list[str], list[str]]:
    """返回 (要写入的字段, 要删除的原始键/帧, 仍未确定的字段)；键按标签写入器命名。"""
    is_flac = path.suffix.lower() == ".flac"
    tags = FLAC(path).tags if is_flac else load_id3(path)
    getter = flac_values if is_flac else id3_values
    to_add: dict[str, list[str]] = {}
    to_drop: list[str] = []

    if is_flac:
        to_drop = [k for k in (tags.keys() if tags is not None else []) if k.lower() in NOISE]
    else:
        to_drop = [f for f in ("TSSE", "TENC") if tags.getall(f)]

    current: dict[str, list[str]] = {}
    inferred = infer_from_name(path.stem)
    for name in (*CORE, "genre"):
        raw = getter(tags, name) or []
        cleaned = [c for c in (clean(x) for x in raw) if c]
        if cleaned:
            current[name] = cleaned
            if cleaned != raw:
                to_add[name] = cleaned
        elif raw and not (name in CORE and inferred.get(name)):
            if is_flac:
                to_drop += [k for k in (tags.keys() if tags is not None else []) if k.lower() == name]
            else:
                to_drop.append(FRAME[name])

    for name in CORE:
        if name not in current and inferred.get(name):
            current[name] = [inferred[name]]
            to_add[name] = list(current[name])

    unresolved = [name for name in CORE if name not in current]
    return to_add, to_drop, unresolved


def apply_flac(path: Path, add: dict[str, list[str]], drop: list[str]) -> None:
    audio = FLAC(path)
    if audio.tags is None:
        audio.add_tags()
    assert audio.tags is not None
    tags = audio.tags
    for name, values in add.items():
        for key in [k for k in list(tags.keys()) if k.lower() == name]:
            del tags[key]
        tags[name] = values
    for key in drop:
        for actual in [k for k in list(tags.keys()) if k.lower() == key.lower()]:
            del tags[actual]
    audio.save()


def apply_id3(path: Path, add: dict[str, list[str]], drop: list[str]) -> None:
    tags = load_id3(path)
    for name, values in add.items():
        frame = FRAME[name]
        tags.delall(frame)
        tags.add(FRAME_CLS[frame](encoding=Encoding.UTF16, text=list(values)))
    for frame in drop:
        tags.delall(frame.upper())
    for frame in tags.values():
        if isinstance(frame, TextFrame):
            frame.encoding = Encoding.UTF16
    tags.update_to_v23()
    tags.save(path, v2_version=3)


def writer_keys(path: Path, add: dict[str, list[str]], drop: list[str]) -> list[str]:
    if path.suffix.lower() == ".flac":
        return list(add) + drop
    return [FRAME[name] for name in add] + drop


def snapshot(path: Path, keys: list[str]) -> dict[str, list[str]]:
    if path.suffix.lower() == ".flac":
        tags = FLAC(path).tags
        values = {k: flac_values(tags, k.lower()) for k in keys}
    else:
        tags = load_id3(path)
        values = {k: id3_values(tags, k) for k in keys}
    return {k: v for k, v in values.items() if v}


def main() -> int:
    parser = argparse.ArgumentParser(description="批量规范化 FLAC/MP3 标签（默认空跑）")
    parser.add_argument("path", nargs="?", type=Path, help="音乐目录（递归处理）")
    parser.add_argument("--apply", action="store_true", help="真正写入；不加则只打印计划")
    parser.add_argument("--rollback", type=Path, help="按 journal 回滚文本标签")
    args = parser.parse_args()

    if args.rollback:
        return rollback(args.rollback)
    if not args.path or not args.path.is_dir():
        parser.error("需要音乐目录（或 --rollback <journal>）")

    files = sorted(p for p in args.path.rglob("*") if p.is_file() and p.suffix.lower() in AUDIO_EXT)
    journal_path = args.path / ".normalize_tags.journal.jsonl"
    changed = unresolved_files = verify_failed = errors = 0

    for path in files:
        try:
            add, drop, unresolved = plan(path)
        except Exception as exc:  # noqa: BLE001 - 单个坏文件不阻断整批
            errors += 1
            print(f"[ERR] {path.name}: {exc}")
            continue
        if unresolved:
            unresolved_files += 1
            print(f"[WARN] {path.name}: 无法确定 {', '.join(unresolved)}")
        if not add and not drop:
            continue

        rel = path.relative_to(args.path)
        changes = [f"+ {k}={v[0] if len(v) == 1 else v!r}" for k, v in add.items()]
        changes += [f"- {k}" for k in drop]
        print(f"[{'APPLY' if args.apply else 'PLAN'}] {rel}: " + "; ".join(changes))

        if not args.apply:
            changed += 1
            continue
        keys = writer_keys(path, add, drop)
        before = snapshot(path, keys)
        with journal_path.open("a", encoding="utf-8") as journal:
            journal.write(
                json.dumps(
                    {"path": str(path), "kind": path.suffix.lower()[1:], "touched": keys, "before": before},
                    ensure_ascii=False,
                )
                + "\n"
            )
        if path.suffix.lower() == ".flac":
            apply_flac(path, add, drop)
        else:
            apply_id3(path, add, drop)
        changed += 1

        if plan(path)[:2] != ({}, []):
            verify_failed += 1
            print(f"[FAIL] {rel}: 写入后仍有未收敛的标签")

    print(
        f"\n扫描 {len(files)} 个文件；"
        f"{'已修改' if args.apply else '待修改'} {changed} 个；"
        f"字段缺失 {unresolved_files} 个；校验失败 {verify_failed} 个；出错 {errors} 个"
    )
    if args.apply and changed:
        print(f"日志：{journal_path}（回滚：--rollback \"{journal_path}\"）")
    return 1 if errors or verify_failed else 0


def rollback(journal_path: Path) -> int:
    if not journal_path.exists():
        print(f"找不到日志：{journal_path}", file=sys.stderr)
        return 2
    try:
        lines = [json.loads(line) for line in journal_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError) as exc:
        print(f"日志读取失败：{exc}", file=sys.stderr)
        return 2

    for entry in reversed(lines):
        path = Path(entry["path"])
        before: dict[str, list[str]] = entry["before"]
        if entry["kind"] == "flac":
            audio = FLAC(path)
            if audio.tags is None:
                audio.add_tags()
            assert audio.tags is not None
            tags = audio.tags
            for key in entry["touched"]:
                for actual in [k for k in list(tags.keys()) if k.lower() == key.lower()]:
                    del tags[actual]
                if key in before:
                    tags[key] = before[key]
            audio.save()
        else:
            tags = load_id3(path)
            for frame in entry["touched"]:
                tags.delall(frame.upper())
                if frame in before:
                    tags.add(FRAME_CLS[frame.upper()](encoding=Encoding.UTF16, text=before[frame]))
            tags.update_to_v23()
            tags.save(path, v2_version=3)
        print(f"[ROLLBACK] {path.name}")
    print(f"\n已回滚 {len(lines)} 个文件（MP3 统一为 ID3v2.3 的差异不还原）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
