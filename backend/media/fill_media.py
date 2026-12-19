#!/usr/bin/env python3
"""给本地音乐批量补内嵌封面与歌词（QQ 音乐 + 网易云，多线程，无需登录）。

数据源（均实测可用、无需 cookie）：
  QQ     smartbox 搜索 / 单曲详情 / 歌词接口 / y.gtimg.cn 封面
  网易云 cloudsearch 搜索 / song/lyric 歌词接口 / 专辑 picUrl 封面

规则：
  - 按「歌手 + 歌名」搜索；歌名相似度与歌手双重校验，匹配不上就跳过，不猜
  - --source auto 默认 QQ 与网易云都查，同分优先 QQ；也可固定 qq / netease
  - 只补缺失项：已有封面/歌词不动；缺专辑时顺带补专辑名
  - 封面写 PICTURE/APIC（type 3），歌词写 LYRICS/USLT（LRC 原文）
  - 默认空跑，--apply 才写盘；写前记 journal，支持 --rollback
  - 幂等：已有封面/歌词的文件第二次运行不再请求
  - 多线程只做网络/文件 I/O，线程数用 --workers 控制（默认 6）

用法：
  py app/media/fill_media.py "C:\\Users\\Administrator\\Music\\flac" --source auto
  py app/media/fill_media.py "C:\\Users\\Administrator\\Music\\flac" --apply --workers 6
  py app/media/fill_media.py --rollback "...\\.fill_media.journal.jsonl"

依赖：pip install mutagen requests
"""
from __future__ import annotations

import argparse
import base64
import html
import json
import random
import re
import sys
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

import requests
from mutagen.flac import FLAC, Picture
from requests.adapters import HTTPAdapter
from mutagen.id3 import APIC, TALB, USLT, ID3, Encoding
from mutagen.id3._util import ID3NoHeaderError

AUDIO_EXT = {".flac", ".mp3"}
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
QQ_HEADERS = {"User-Agent": UA, "Referer": "https://y.qq.com/"}
NE_HEADERS = {"User-Agent": UA, "Referer": "https://music.163.com/"}
_SESSION = threading.local()
JOURNAL_LOCK = threading.Lock()
BRACKETS = re.compile(r"[\(（\[【].*?[\)）\]】]")
PUNCT = re.compile(r"[\W_]+", re.UNICODE)
TRACK_PREFIX = re.compile(r"^\d{1,3}[\s._-]+")
LYRIC_TIME = re.compile(r"\[\d{1,2}:\d{2}")
ARTIST_SPLIT = re.compile(r"[/、,;&]|\s+(?:feat|ft)\.?\s+", re.IGNORECASE)


def _session() -> requests.Session:
    session = getattr(_SESSION, "session", None)
    if session is None:
        session = requests.Session()
        adapter = HTTPAdapter(pool_connections=8, pool_maxsize=16)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        _SESSION.session = session
    return session


def http_json(url: str, tries: int = 3, headers: dict[str, str] | None = None) -> dict:
    h = headers or QQ_HEADERS
    last: Exception | None = None
    for attempt in range(tries):
        try:
            response = _session().get(url, headers=h, timeout=15)
            response.raise_for_status()
            return response.json()
        except Exception as exc:  # noqa: BLE001 - 网络抖动重试
            last = exc
            time.sleep(0.6 * (attempt + 1))
    raise RuntimeError(f"请求失败：{url[:80]}：{last}")


def http_bytes(url: str, tries: int = 3, headers: dict[str, str] | None = None) -> bytes:
    h = headers or QQ_HEADERS
    last: Exception | None = None
    for attempt in range(tries):
        try:
            response = _session().get(url, headers=h, timeout=20)
            response.raise_for_status()
            return response.content
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(0.6 * (attempt + 1))
    raise RuntimeError(f"封面下载失败：{url[:80]}：{last}")


@lru_cache(maxsize=4096)
def qq_search(query: str) -> tuple[dict, ...]:
    url = (
        "https://c.y.qq.com/splcloud/fcgi-bin/smartbox_new.fcg?"
        + urllib.parse.urlencode(
            {
                "key": query,
                "format": "json",
                "inCharset": "utf8",
                "outCharset": "utf-8",
                "notice": 0,
                "platform": "yqq.json",
                "needNewCode": 0,
            }
        )
    )
    data = http_json(url)
    items = (data.get("data") or {}).get("song", {}).get("itemlist") or []
    return tuple(items)


@lru_cache(maxsize=4096)
def qq_detail(mid: str) -> dict | None:
    url = (
        "https://c.y.qq.com/v8/fcg-bin/fcg_play_single_song.fcg?"
        + urllib.parse.urlencode(
            {
                "songmid": mid,
                "format": "json",
                "inCharset": "utf8",
                "outCharset": "utf-8",
                "platform": "yqq.json",
                "needNewCode": 0,
            }
        )
    )
    data = http_json(url)
    rows = data.get("data") or []
    return rows[0] if rows else None


@lru_cache(maxsize=4096)
def qq_lyric(mid: str) -> str:
    url = (
        "https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg?"
        + urllib.parse.urlencode({"songmid": mid, "format": "json", "nobase64": 1, "g_tk": 5381})
    )
    data = http_json(url)
    text = data.get("lyric") or ""
    if text and "[" not in text:
        try:
            text = base64.b64decode(text).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001 - 少数接口仍回 base64
            pass
    return html.unescape(text).replace("\\n", "\n").strip()


@lru_cache(maxsize=4096)
def ne_search(query: str) -> tuple[dict, ...]:
    url = "https://music.163.com/api/cloudsearch/pc?" + urllib.parse.urlencode(
        {"s": query, "type": 1, "limit": 15, "offset": 0}
    )
    data = http_json(url, headers=NE_HEADERS)
    return tuple((data.get("result") or {}).get("songs") or [])


@lru_cache(maxsize=4096)
def ne_lyric(song_id: str) -> str:
    url = "https://music.163.com/api/song/lyric?" + urllib.parse.urlencode(
        {"id": song_id, "lv": 1, "kv": 1, "tv": -1}
    )
    data = http_json(url, headers=NE_HEADERS)
    return html.unescape(str((data.get("lrc") or {}).get("lyric") or "")).strip()


def norm(value: str) -> str:
    text = TRACK_PREFIX.sub("", BRACKETS.sub("", value).strip())
    return PUNCT.sub("", text.lower())


def strip_brackets(value: str) -> str:
    return " ".join(BRACKETS.sub("", value).split())


def artist_tokens(value: str) -> list[str]:
    parts = ARTIST_SPLIT.split(BRACKETS.sub("", value))
    return [norm(p) for p in parts if norm(p)]


def artist_ok(local: str, remote: str) -> bool:
    return any(a and b and (a in b or b in a) for a in artist_tokens(local) for b in artist_tokens(remote))


def title_score(local: str, remote: str) -> float:
    return SequenceMatcher(None, norm(local), norm(remote)).ratio()


def local_values(tags, name: str) -> list[str] | None:
    if tags is None:
        return None
    for key in list(tags.keys()):
        if key.lower() == name:
            return [str(x) for x in tags[key]]
    return None


def local_singer(tags) -> str:
    if isinstance(tags, ID3):
        frames = tags.getall("TPE1")
        return "/".join(str(t) for f in frames for t in f.text)
    return "/".join(local_values(tags, "artist") or [])


def local_title(tags) -> str:
    if isinstance(tags, ID3):
        frames = tags.getall("TIT2")
        return "".join(str(t) for f in frames for t in f.text)
    return "".join(local_values(tags, "title") or [])


def local_album(tags) -> str:
    if isinstance(tags, ID3):
        frames = tags.getall("TALB")
        return "".join(str(t) for f in frames for t in f.text)
    return "".join(local_values(tags, "album") or [])


def has_cover(path: Path) -> bool:
    if path.suffix.lower() == ".flac":
        return bool(FLAC(path).pictures)
    return bool(load_id3(path).getall("APIC"))


def has_lyrics(path: Path) -> bool:
    if path.suffix.lower() == ".flac":
        tags = FLAC(path).tags
        return bool(tags and (local_values(tags, "lyrics") or local_values(tags, "unsyncedlyrics")))
    return bool(load_id3(path).getall("USLT") or load_id3(path).getall("SYLT"))


def load_id3(path: Path) -> ID3:
    try:
        return ID3(path)
    except ID3NoHeaderError:
        return ID3()


def filename_identity(path: Path) -> tuple[str, str] | None:
    if " - " not in path.stem:
        return None
    artist, title = path.stem.split(" - ", 1)
    return title.strip(), artist.replace(" _ ", " / ").strip()


def identities(path: Path, tags) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    tag_pair = (local_title(tags), local_singer(tags))
    if tag_pair[0] and tag_pair[1]:
        pairs.append(tag_pair)
    file_pair = filename_identity(path)
    if file_pair and file_pair not in pairs:
        pairs.append(file_pair)
    return pairs


def query_list(pairs: list[tuple[str, str]]) -> list[str]:
    queries: list[str] = []
    for title, artist in pairs:
        queries += [f"{artist} {title}", f"{strip_brackets(artist)} {title}", f"{artist} {strip_brackets(title)}"]
        first_artist = ARTIST_SPLIT.split(artist)[0].strip()
        if first_artist and first_artist != artist:
            queries.append(f"{first_artist} {title}")
        queries.append(title)
        queries.append(strip_brackets(title))
    return list(dict.fromkeys(" ".join(q.split()) for q in queries if q.strip()))


def qq_search_items(pairs: list[tuple[str, str]]) -> list[dict]:
    seen: set[str] = set()
    items: list[dict] = []
    for query in query_list(pairs):
        try:
            for item in qq_search(query):
                mid = item.get("mid")
                if mid and mid not in seen:
                    seen.add(mid)
                    items.append(item)
        except RuntimeError as exc:
            print(f"  [WARN] QQ 搜索失败 {query!r}: {exc}")
        if len(items) >= 16:
            break
    return items


def ne_search_items(pairs: list[tuple[str, str]]) -> list[dict]:
    seen: set[str] = set()
    items: list[dict] = []
    for query in query_list(pairs):
        try:
            for item in ne_search(query):
                mid = str(item.get("id") or "")
                if mid and mid not in seen:
                    seen.add(mid)
                    items.append(item)
        except RuntimeError as exc:
            print(f"  [WARN] 网易云搜索失败 {query!r}: {exc}")
        if len(items) >= 16:
            break
    return items


def pair_score(pairs: list[tuple[str, str]], title: str, singers: str) -> float:
    scores = [title_score(t, title) for t, a in pairs if artist_ok(a, singers)]
    return max(scores, default=0.0)


def find_candidates(pairs: list[tuple[str, str]], album: str, source: str = "auto") -> list[dict]:
    candidates: list[dict] = []
    if source in ("auto", "qq"):
        for item in qq_search_items(pairs):
            remote_title = str(item.get("name") or "")
            remote_singer = str(item.get("singer") or "")
            if pair_score(pairs, remote_title, remote_singer) < 0.78:
                continue
            detail = qq_detail(item["mid"]) or {}
            detail_title = str(detail.get("name") or remote_title)
            singers = "/".join(str(s.get("name", "")) for s in detail.get("singer") or []) or remote_singer
            score = pair_score(pairs, detail_title, singers)
            if score < 0.85:
                continue
            remote_album = str((detail.get("album") or {}).get("name") or "")
            if album and norm(album) == norm(remote_album):
                score += 0.02
            candidates.append(
                {
                    **item,
                    "source": "qq",
                    "cover_url": "",
                    "detail": detail,
                    "singer_joined": singers,
                    "score": score,
                    "remote_album": remote_album,
                }
            )

    if source in ("auto", "netease"):
        for item in ne_search_items(pairs):
            remote_title = str(item.get("name") or "")
            singers = "/".join(str(a.get("name") or "") for a in item.get("ar") or [])
            score = pair_score(pairs, remote_title, singers)
            if score < 0.85:
                continue
            album_info = item.get("al") or {}
            remote_album = str(album_info.get("name") or "")
            if album and norm(album) == norm(remote_album):
                score += 0.02
            pic = str(album_info.get("picUrl") or "")
            cover_url = f"{pic}{'&' if '?' in pic else '?'}param=800y800" if pic else ""
            candidates.append(
                {
                    "mid": str(item.get("id") or ""),
                    "name": remote_title,
                    "source": "netease",
                    "cover_url": cover_url,
                    "detail": {"name": remote_title},
                    "singer_joined": singers,
                    "score": score,
                    "remote_album": remote_album,
                }
            )

    candidates.sort(key=lambda c: (-c["score"], 0 if c["source"] == "qq" else 1))
    return candidates


def lyric_ok(text: str) -> bool:
    return bool(text) and len(text) >= 40 and bool(LYRIC_TIME.search(text))


def image_size(data: bytes) -> tuple[int, int]:
    if data[:2] == b"\xff\xd8":
        i = 2
        while i < len(data) - 9:
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                return int.from_bytes(data[i + 7 : i + 9], "big"), int.from_bytes(data[i + 5 : i + 7], "big")
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            i += 2 + int.from_bytes(data[i + 2 : i + 4], "big")
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    return 0, 0


def embed_flac(path: Path, cover: bytes | None, lyric: str | None, album: str | None) -> None:
    audio = FLAC(path)
    if cover:
        picture = Picture()
        picture.type = 3
        picture.mime = "image/png" if cover[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
        picture.desc = "Cover"
        picture.width, picture.height = image_size(cover)
        picture.data = cover
        audio.add_picture(picture)
    if audio.tags is None:
        audio.add_tags()
    if lyric:
        audio.tags["LYRICS"] = lyric
    if album and not local_album(audio.tags):
        audio.tags["ALBUM"] = album
    audio.save()


def embed_mp3(path: Path, cover: bytes | None, lyric: str | None, album: str | None) -> None:
    tags = load_id3(path)
    if cover:
        tags.add(
            APIC(
                encoding=Encoding.LATIN1,
                mime="image/png" if cover[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg",
                type=3,
                desc="Cover",
                data=cover,
            )
        )
    if lyric:
        tags.add(USLT(encoding=Encoding.UTF16, lang="chi", desc="", text=lyric))
    if album and not tags.getall("TALB"):
        tags.add(TALB(encoding=Encoding.UTF16, text=[album]))
    tags.update_to_v23()
    tags.save(path, v2_version=3)


def process(path: Path, apply: bool, want_cover: bool, want_lyrics: bool, source: str = "auto") -> dict:
    is_flac = path.suffix.lower() == ".flac"
    tags = FLAC(path).tags if is_flac else load_id3(path)
    album = local_album(tags)
    need_cover = want_cover and not has_cover(path)
    need_lyrics = want_lyrics and not has_lyrics(path)
    report = {"path": str(path), "added": [], "match": None, "reason": "", "album_before": album}
    if not need_cover and not need_lyrics:
        report["reason"] = "已有封面和歌词"
        return report
    pairs = identities(path, tags)
    if not pairs:
        report["reason"] = "缺歌名或歌手，跳过"
        return report

    candidates = find_candidates(pairs, album, source)
    if not candidates:
        report["reason"] = "未匹配到可靠结果"
        return report
    top = candidates[0]
    source_label = "QQ" if top["source"] == "qq" else "网易云"
    report["match"] = (
        f"[{source_label}] {top['detail'].get('name') or top.get('name')} / "
        f"{top['singer_joined']} / {top['remote_album']}"
    )

    cover: bytes | None = None
    lyric: str | None = None
    album_fill: str | None = None
    used: dict | None = None
    for cand in candidates:
        detail = cand["detail"]
        remote_album = cand["remote_album"]
        if not album and remote_album and not album_fill:
            album_fill = remote_album
        if need_cover and cover is None:
            cover_url = cand.get("cover_url") or ""
            if not cover_url:
                album_mid = str((detail.get("album") or {}).get("mid") or "")
                if album_mid:
                    cover_url = f"https://y.gtimg.cn/music/photo_new/T002R800x800M000{album_mid}.jpg"
            if cover_url:
                if not apply:
                    cover = b"plan"
                else:
                    headers = NE_HEADERS if cand["source"] == "netease" else QQ_HEADERS
                    try:
                        data = http_bytes(cover_url, headers=headers)
                        if (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n") and len(data) > 4096:
                            cover = data
                    except RuntimeError as exc:
                        report["reason"] = str(exc)
        if need_lyrics and lyric is None:
            try:
                text = ne_lyric(cand["mid"]) if cand["source"] == "netease" else qq_lyric(cand["mid"])
            except RuntimeError as exc:
                report["reason"] = str(exc)
                text = ""
            if lyric_ok(text):
                lyric = text
        if (cover is not None or lyric is not None or album_fill is not None) and used is None:
            used = cand
        if (not need_cover or cover is not None) and (not need_lyrics or lyric is not None):
            break

    if used is not None:
        src_label = "QQ" if used["source"] == "qq" else "网易云"
        report["match"] = (
            f"[{src_label}] {used['detail'].get('name') or used.get('name')} / "
            f"{used['singer_joined']} / {used['remote_album']}"
        )

    if not apply:
        if cover is not None:
            report["added"].append("封面(待下载)")
        if lyric is not None:
            report["added"].append(f"歌词 {len(lyric)} 字")
        if album_fill is not None:
            report["added"].append("专辑")
        if need_cover and cover is None:
            report["reason"] = report["reason"] or "无可用封面"
        if need_lyrics and lyric is None:
            report["reason"] = report["reason"] or "无有效歌词"
        return report

    if cover is None and lyric is None and album_fill is None:
        report["reason"] = report["reason"] or "无可用封面/歌词"
        return report
    if is_flac:
        embed_flac(path, cover, lyric, album_fill)
    else:
        embed_mp3(path, cover, lyric, album_fill)
    if cover is not None:
        report["added"].append("封面")
    if lyric is not None:
        report["added"].append("歌词")
    if album_fill is not None:
        report["added"].append("专辑")
    if (cover is not None and not has_cover(path)) or (lyric is not None and not has_lyrics(path)):
        report["reason"] = "写入后校验失败"
    if need_cover and cover is None:
        report["reason"] = report["reason"] or "无可用封面"
    if need_lyrics and lyric is None:
        report["reason"] = report["reason"] or "无有效歌词"
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="给 FLAC/MP3 补内嵌封面与歌词（QQ/网易云，多线程，默认空跑）")
    parser.add_argument("path", nargs="?", type=Path)
    parser.add_argument("--apply", action="store_true", help="真正下载并写入；不加则只打印计划")
    parser.add_argument("--limit", type=int, default=0, help="只处理前 N 个文件（调试用）")
    parser.add_argument("--workers", type=int, default=6, help="并发数，默认 6")
    parser.add_argument("--source", choices=("auto", "qq", "netease"), default="auto", help="匹配源，默认 auto")
    parser.add_argument("--cover", action="store_true", help="只补封面")
    parser.add_argument("--lyrics", action="store_true", help="只补歌词")
    parser.add_argument("--rollback", type=Path, help="按 journal 回滚")
    args = parser.parse_args()

    if args.rollback:
        return rollback(args.rollback)
    if not args.path or not args.path.is_dir():
        parser.error("需要音乐目录（或 --rollback <journal>）")

    want_cover = not args.lyrics or args.cover
    want_lyrics = not args.cover or args.lyrics
    files = sorted(p for p in args.path.rglob("*") if p.is_file() and p.suffix.lower() in AUDIO_EXT)
    if args.limit:
        files = files[: args.limit]
    journal_path = args.path / ".fill_media.journal.jsonl"
    done = added = skipped = failed = 0

    def run(index: int, path: Path) -> None:
        nonlocal done, added, skipped, failed
        try:
            report = process(path, args.apply, want_cover, want_lyrics, args.source)
        except Exception as exc:  # noqa: BLE001 - 单个坏文件不阻断整批
            failed += 1
            print(f"[{index}/{len(files)}] [ERR] {path.name}: {exc}")
            return
        done += 1
        if report["added"]:
            if args.apply:
                with JOURNAL_LOCK, journal_path.open("a", encoding="utf-8") as journal:
                    journal.write(
                        json.dumps(
                            {
                                "path": report["path"],
                                "added": report["added"],
                                "album_before": report["album_before"],
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
            added += 1
            print(f"[{index}/{len(files)}] [{'APPLY' if args.apply else 'PLAN'}] {path.name}: {', '.join(report['added'])} | {report['match']}")
            if report["reason"]:
                print(f"    note: {report['reason']}")
        else:
            skipped += 1
            print(f"[{index}/{len(files)}] [SKIP] {path.name}: {report['reason']}")
        time.sleep(0.1 + random.random() * 0.1)

    if args.workers <= 1:
        for i, path in enumerate(files, 1):
            run(i, path)
    else:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            list(pool.map(lambda pair: run(*pair), enumerate(files, 1)))

    print(
        f"\n扫描 {len(files)} 个文件；"
        f"{'已补' if args.apply else '待补'} {added} 个；跳过 {skipped} 个；出错 {failed} 个"
    )
    if args.apply and added:
        print(f"日志：{journal_path}（回滚：--rollback \"{journal_path}\"）")
    return 1 if failed else 0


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
        added = entry["added"]
        if path.suffix.lower() == ".flac":
            audio = FLAC(path)
            if "封面" in added:
                audio.clear_pictures()
            if "歌词" in added and audio.tags is not None:
                for key in [k for k in list(audio.tags.keys()) if k.lower() in ("lyrics", "unsyncedlyrics")]:
                    del audio.tags[key]
            if "专辑" in added:
                audio["ALBUM"] = entry["album_before"]
            audio.save()
        else:
            tags = load_id3(path)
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
        print(f"[ROLLBACK] {path.name}")
    print(f"\n已回滚 {len(lines)} 个文件")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
