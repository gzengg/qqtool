#!/usr/bin/env python3
"""用 QQ 音乐 / 网易云匹配结果修正明显错误的本地标签（title / artist，必要时 album）。

触发条件（只处理本地标签与文件名/QQ 结果冲突的文件）：
  - 标题与文件名差异大（如 Track 01、敬请期待、繁简/错字），且 QQ 匹配结果与文件名一致
  - 歌手与文件名不一致（漏掉合唱歌手、旧艺名、多余前缀），且 QQ 匹配结果覆盖文件名歌手
  - 专辑为空，或专辑名=歌名且歌名被修正为 QQ 的写法

匹配规则沿用 fill_media.py：歌名相似度 + 歌手校验，QQ 与网易云都查、同分优先 QQ；
匹配不到或不够确定就跳过。
默认空跑，--apply 才写盘并记 journal，--rollback 可回滚。

用法：
  py app/media/sync_tags.py "C:\\Users\\Administrator\\Music\\flac"
  py app/media/sync_tags.py "C:\\Users\\Administrator\\Music\\flac" --apply
  py app/media/sync_tags.py --rollback "...\\.sync_tags.journal.jsonl"
"""
from __future__ import annotations

import argparse
import json
import sys
from difflib import SequenceMatcher
from pathlib import Path

from fill_media import (
    AUDIO_EXT,
    artist_ok,
    artist_tokens,
    filename_identity,
    find_candidates,
    identities,
    load_id3,
    local_album,
    local_singer,
    local_title,
    local_values,
    norm,
    title_score,
)
from mutagen.flac import FLAC
from mutagen.id3 import ID3, TALB, TIT2, TPE1, Encoding, TextFrame

FRAME = {"title": "TIT2", "artist": "TPE1", "album": "TALB"}
FRAME_CLS = {"TIT2": TIT2, "TPE1": TPE1, "TALB": TALB}


def snapshot_field(tags, field: str) -> list[str]:
    if isinstance(tags, ID3):
        return [str(t) for frame in tags.getall(FRAME[field]) for t in frame.text]
    return local_values(tags, field) or []


def covers_artists(candidate: str, filename_artist: str) -> bool:
    cand_tokens = set(artist_tokens(candidate))
    file_tokens = set(artist_tokens(filename_artist))
    if not cand_tokens or not file_tokens:
        return False
    return all(any(f in c or c in f for c in cand_tokens) for f in file_tokens)


def best_candidate(candidates: list[dict], filename_title: str, filename_artist: str) -> dict:
    file_tokens = set(artist_tokens(filename_artist))

    def rank(cand: dict):
        detail = cand["detail"]
        title = str(detail.get("name") or cand.get("name") or "")
        singers = cand["singer_joined"]
        cand_tokens = set(artist_tokens(singers))
        covered = sum(1 for f in file_tokens if any(f in c or c in f for c in cand_tokens))
        return (
            covered == len(file_tokens),
            covered,
            norm(title) == norm(filename_title),
            SequenceMatcher(None, title, filename_title).ratio(),
            cand["score"],
        )

    return max(candidates, key=rank)


def plan(path: Path) -> tuple[dict[str, list[str]], dict, dict[str, list[str]]] | None:
    is_flac = path.suffix.lower() == ".flac"
    tags = FLAC(path).tags if is_flac else load_id3(path)
    title = local_title(tags)
    artist = local_singer(tags)
    album = local_album(tags)
    pair = filename_identity(path)
    if not pair:
        return None
    file_title, file_artist = pair
    title_ratio = title_score(title, file_title)
    need = title_ratio < 0.95 or not artist_ok(artist, file_artist) or norm(artist) != norm(file_artist)
    if not need:
        return None

    candidates = find_candidates(identities(path, tags), album)
    if not candidates:
        return None
    cand = best_candidate(candidates, file_title, file_artist)
    detail = cand["detail"]
    remote_title = str(detail.get("name") or cand.get("name") or "")
    remote_artist = cand["singer_joined"]
    remote_album = cand["remote_album"]

    changes: dict[str, list[str]] = {}
    if (
        remote_title
        and title_ratio < 0.95
        and title_score(file_title, remote_title) >= 0.95
        and norm(remote_title) != norm(title)
    ):
        changes["title"] = [remote_title]
    if (
        remote_artist
        and norm(remote_artist) != norm(artist)
        and covers_artists(remote_artist, file_artist)
        and len(artist_tokens(remote_artist)) >= len(artist_tokens(file_artist))
    ):
        changes["artist"] = [remote_artist]
    if remote_album:
        if not album or (
            "title" in changes
            and norm(album) == norm(title)
            and norm(remote_album) == norm(remote_title)
        ):
            changes["album"] = [remote_album]

    if not changes:
        return None
    before = {field: snapshot_field(tags, field) for field in changes}
    return changes, cand, before


def write_tags(path: Path, values: dict[str, list[str]]) -> None:
    if path.suffix.lower() == ".flac":
        audio = FLAC(path)
        if audio.tags is None:
            audio.add_tags()
        assert audio.tags is not None
        tags = audio.tags
        for field, vals in values.items():
            for key in [k for k in list(tags.keys()) if k.lower() == field]:
                del tags[key]
            if vals:
                tags[field] = vals
        audio.save()
        return
    tags = load_id3(path)
    for field, vals in values.items():
        frame = FRAME[field]
        tags.delall(frame)
        if vals:
            tags.add(FRAME_CLS[frame](encoding=Encoding.UTF16, text=list(vals)))
    for frame in tags.values():
        if isinstance(frame, TextFrame):
            frame.encoding = Encoding.UTF16
    tags.update_to_v23()
    tags.save(path, v2_version=3)


def main() -> int:
    parser = argparse.ArgumentParser(description="用 QQ 匹配结果修正局部错误标签（默认空跑）")
    parser.add_argument("path", nargs="?", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--rollback", type=Path)
    args = parser.parse_args()

    if args.rollback:
        return rollback(args.rollback)
    if not args.path or not args.path.is_dir():
        parser.error("需要音乐目录（或 --rollback <journal>）")

    files = sorted(p for p in args.path.rglob("*") if p.is_file() and p.suffix.lower() in AUDIO_EXT)
    if args.limit:
        files = files[: args.limit]
    journal_path = args.path / ".sync_tags.journal.jsonl"
    changed = skipped = errors = 0

    for index, path in enumerate(files, 1):
        try:
            result = plan(path)
        except Exception as exc:  # noqa: BLE001 - 单个文件失败不阻断整批
            errors += 1
            print(f"[{index}/{len(files)}] [ERR] {path.name}: {exc}")
            continue
        if result is None:
            skipped += 1
            continue
        changes, cand, before = result
        detail = cand["detail"]
        desc = f"{detail.get('name') or cand.get('name')} / {cand['singer_joined']} / {cand['remote_album']}"
        summary = "; ".join(f"{field}: {before[field]} -> {vals}" for field, vals in changes.items())
        print(f"[{index}/{len(files)}] [{'APPLY' if args.apply else 'PLAN'}] {path.name}: {summary} | {desc}")
        if not args.apply:
            changed += 1
            continue
        with journal_path.open("a", encoding="utf-8") as journal:
            journal.write(
                json.dumps(
                    {"path": str(path), "kind": path.suffix.lower()[1:], "before": before},
                    ensure_ascii=False,
                )
                + "\n"
            )
        write_tags(path, changes)
        changed += 1

    print(
        f"\n扫描 {len(files)} 个文件；"
        f"{'已修正' if args.apply else '待修正'} {changed} 个；无需处理 {skipped} 个；出错 {errors} 个"
    )
    if args.apply and changed:
        print(f"日志：{journal_path}（回滚：--rollback \"{journal_path}\"）")
    return 1 if errors else 0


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
        write_tags(path, entry["before"])
        print(f"[ROLLBACK] {path.name}")
    print(f"\n已回滚 {len(lines)} 个文件")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
