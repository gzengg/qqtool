#!/usr/bin/env python3
"""qqtool 后端：stdio JSONL 协议 + 批次队列（同一时刻只跑一个批次）。

Electron 主进程逐行写命令，本进程逐行写回回复与事件。
  命令 {"id": int, "cmd": str, "args": {...}}
  回复 {"id": int, "ok": bool, "data": ..., "error": ...}
  事件 {"event": str, ...}
"""
from __future__ import annotations

import json
import shutil
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import decrypt  # noqa: E402
import tagging  # noqa: E402
from store import Batch  # noqa: E402

OUT = sys.stdout
_LOCK = threading.Lock()


def emit(obj: dict) -> None:
    with _LOCK:
        OUT.write(json.dumps(obj, ensure_ascii=False) + "\n")
        OUT.flush()


class Token:
    def __init__(self) -> None:
        self.cancelled = threading.Event()
        self.paused = threading.Event()
        self.procs: set = set()

    def stop_procs(self) -> None:
        for proc in list(self.procs):
            try:
                proc.terminate()
            except OSError:
                pass


def default_out(paths: list[str]) -> str:
    first = Path(paths[0])
    if first.is_dir():
        return str(first.parent / f"{first.name}_out")
    return str(first.parent / "qqtool_out")


def scan(feature: str, paths: list[str]) -> dict:
    exts = decrypt.ENCRYPTED_EXT if feature == "decrypt" else tagging.AUDIO_EXT
    items: list[tuple[str, dict]] = []
    seen: set[str] = set()
    skipped = 0
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            for found in path.rglob("*"):
                if not found.is_file() or found.suffix.lower() not in exts:
                    continue
                key = str(found).lower()
                if key in seen:
                    continue
                seen.add(key)
                items.append((str(found.relative_to(path)), {"src": str(found), "rel": str(found.relative_to(path)),
                                                             "bytes": found.stat().st_size}))
        elif path.is_file():
            if path.suffix.lower() not in exts:
                skipped += 1
                continue
            key = str(path).lower()
            if key in seen:
                continue
            seen.add(key)
            items.append((path.name, {"src": str(path), "rel": path.name, "bytes": path.stat().st_size}))
        else:
            skipped += 1
    items.sort(key=lambda pair: pair[0])
    return {"items": [it for _, it in items], "out": default_out(paths) if paths else "", "skipped": skipped,
            "exts": sorted(exts)}


def make_items(scanned: list[dict]) -> list[dict]:
    return [
        {
            "i": index,
            "src": entry["src"],
            "rel": entry["rel"],
            "bytes": entry.get("bytes", 0),
            "state": "pending",
            "note": "",
            "ms": 0,
            "out": "",
            "summary": [],
            "match": "",
        }
        for index, entry in enumerate(scanned, 1)
    ]


class Server:
    def __init__(self) -> None:
        self.token: Token | None = None
        self.running: str | None = None
        self.lock = threading.RLock()

    def _batch(self, batch_id: str) -> Batch:
        batch = Batch.load(batch_id)
        if batch is None:
            raise KeyError("批次不存在")
        return batch

    def handle(self, cmd: str, args: dict):
        if cmd == "ping":
            return {"pong": time.time()}
        if cmd == "scan":
            return scan(args["feature"], args["paths"])
        if cmd == "create":
            return self.create(args)
        if cmd == "list":
            return {"batches": [b.summary() for b in Batch.all()]}
        if cmd == "load":
            return {"batch": self._batch(args["id"]).raw}
        if cmd == "drop":
            self._batch(args["id"]).delete()
            if self.running == args["id"]:
                self.cancel(args["id"])
            return {"ok": True}
        if cmd == "prepare":
            return self.prepare(args)
        if cmd == "start":
            return self.start(args["id"])
        if cmd == "pause":
            self.pause(args["id"])
            return {"ok": True}
        if cmd == "cancel":
            self.cancel(args["id"])
            return {"ok": True}
        if cmd == "rollback":
            return tagging.rollback(self._batch(args["id"]).journal)
        raise KeyError(f"未知命令：{cmd}")

    # ---- 批次与运行控制 -------------------------------------------------
    def create(self, args: dict) -> dict:
        feature, mode = args["feature"], args.get("mode", "run")
        items = make_items(args["items"])
        options = dict(args.get("options") or {})
        options.setdefault("workers", 4 if feature == "decrypt" else 6)
        if feature == "decrypt":
            options.setdefault("out", default_out([it["src"] for it in items[:1]]))
        batch = Batch.create(feature, mode, items, options)
        return {"batch": batch.raw, "id": batch.raw["id"]}

    def prepare(self, args: dict) -> dict:
        batch = self._batch(args["id"])
        if self.running == batch.raw["id"]:
            raise RuntimeError("批次正在运行")
        batch.raw["mode"] = args.get("mode", batch.raw["mode"])
        batch.raw["options"].update(args.get("options") or {})
        if args.get("reset"):
            batch.reset_states()
        batch.save(force=True)
        return {"batch": batch.raw}

    def start(self, batch_id: str) -> dict:
        with self.lock:
            if self.running:
                raise RuntimeError("已有批次在运行，先暂停或取消它")
            batch = self._batch(batch_id)
            self.running = batch_id
            self.token = Token()
            threading.Thread(target=self._run, args=(batch, self.token), daemon=True).start()
        return {"ok": True}

    def pause(self, batch_id: str) -> None:
        batch = self._batch(batch_id)
        if batch.raw["state"] == "running":
            batch.set_state("paused")
        if self.running == batch_id and self.token is not None:
            self.token.paused.set()

    def cancel(self, batch_id: str) -> None:
        if self.running == batch_id and self.token is not None:
            self.token.cancelled.set()
            self.token.stop_procs()

    def _run(self, batch: Batch, token: Token) -> None:
        feature = batch.raw["feature"]
        options = dict(batch.raw["options"])
        if feature == "decrypt" and not options.get("out"):
            options["out"] = default_out([it["src"] for it in batch.raw["items"][:1]])
        module = decrypt if feature == "decrypt" else tagging
        workers = max(1, min(int(options.get("workers") or 4), 32))
        pending = [it for it in batch.raw["items"] if it["state"] == "pending"]

        batch.set_state("running")
        emit({"event": "progress", "batch": batch.raw["id"], "state": batch.raw["state"],
              "counts": batch.raw["counts"]})

        def work(item: dict) -> None:
            if token.cancelled.is_set() or token.paused.is_set():
                return
            item["state"] = "running"
            batch.item_changed(item)
            emit({"event": "item", "batch": batch.raw["id"], "item": item})
            started = time.time()
            try:
                update = module.run_item(item, options, token, batch)
            except Exception as exc:  # noqa: BLE001 - 单条失败不阻断整批
                update = {"state": "failed", "note": f"{type(exc).__name__}: {exc}"}
            item.update(update)
            item["ms"] = int((time.time() - started) * 1000)
            batch.item_changed(item)
            emit({"event": "item", "batch": batch.raw["id"], "item": item})

        try:
            if workers == 1:
                for entry in pending:
                    work(entry)
            else:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    list(pool.map(work, pending))
        except Exception:  # noqa: BLE001 - 队列自身异常也要落进事件流
            emit({"event": "log", "line": traceback.format_exc()})

        if token.cancelled.is_set():
            batch.set_state("cancelled")
        elif token.paused.is_set():
            batch.set_state("paused")
        else:
            batch.set_state("done")
        shutil.rmtree(batch.work, ignore_errors=True)
        emit({"event": "progress", "batch": batch.raw["id"], "state": batch.raw["state"],
              "counts": batch.raw["counts"]})
        with self.lock:
            self.running = None
            self.token = None


def capabilities() -> dict:
    caps = {"um": decrypt.um_exe().exists(), "python": sys.version.split()[0], "mutagen": False, "requests": False}
    try:
        import mutagen  # noqa: F401
        import requests  # noqa: F401
        caps["mutagen"] = caps["requests"] = True
    except ImportError as exc:
        caps["missing"] = str(exc)
    return caps


def main() -> int:
    # 库里（fill_media 等）的 print 不能污染协议通道
    real = sys.stdout
    globals()["OUT"] = real
    sys.stdout = sys.stderr
    try:
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        real.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

    emit({"event": "ready", "caps": capabilities()})
    server = Server()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            emit({"event": "log", "line": f"非法 JSON：{line[:200]}"})
            continue
        req_id = msg.get("id")
        try:
            data = server.handle(msg.get("cmd", ""), msg.get("args") or {})
            emit({"id": req_id, "ok": True, "data": data})
        except Exception as exc:  # noqa: BLE001 - 命令失败回给前端
            emit({"id": req_id, "ok": False, "error": f"{type(exc).__name__}: {exc}"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
