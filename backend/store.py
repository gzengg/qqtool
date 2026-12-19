#!/usr/bin/env python3
"""批次状态落盘（%LOCALAPPDATA%\\qqtool），节流写入，崩溃后从 pending 续跑。"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path


def base_dir() -> Path:
    root = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(root) / "qqtool"


BASE = base_dir()
STATE_DIR = BASE / "batches"
JOURNAL_DIR = BASE / "journals"
WORK_DIR = BASE / "work"

def count(items: list[dict]) -> dict:
    c = {"total": len(items), "pending": 0, "running": 0, "done": 0, "skipped": 0, "failed": 0, "cancelled": 0}
    for it in items:
        c[it["state"]] = c.get(it["state"], 0) + 1
    return c


class Batch:
    def __init__(self, raw: dict):
        self.raw = raw
        self.lock = threading.RLock()
        self.path = STATE_DIR / f'{raw["id"]}.json'
        self.work = WORK_DIR / raw["id"]
        self.journal = JOURNAL_DIR / f'{raw["id"]}.jsonl'
        self._dirty = False
        self._last = 0.0

    @classmethod
    def create(cls, feature: str, mode: str, items: list[dict], options: dict) -> "Batch":
        now = time.time()
        raw = {
            "id": time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6],
            "feature": feature,
            "mode": mode,
            "created": now,
            "updated": now,
            "state": "idle",
            "options": options,
            "items": items,
            "counts": count(items),
        }
        batch = cls(raw)
        batch.save(force=True)
        return batch

    @classmethod
    def load(cls, batch_id: str) -> "Batch | None":
        path = STATE_DIR / f"{batch_id}.json"
        if not path.exists():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        for it in raw["items"]:
            if it["state"] == "running":
                it["state"] = "pending"
        return cls(raw)

    @classmethod
    def all(cls) -> list["Batch"]:
        out = []
        for path in sorted(STATE_DIR.glob("*.json")):
            try:
                out.append(cls.load(path.stem))
            except (OSError, ValueError, KeyError):
                continue
        return [b for b in out if b is not None]

    # ---- 变更与落盘 -------------------------------------------------------
    def set_state(self, state: str) -> None:
        self.raw["state"] = state
        self.save(force=True)

    def item_changed(self, item: dict) -> None:
        with self.lock:
            self.raw["counts"] = count(self.raw["items"])
            self.raw["updated"] = time.time()
            self._dirty = True
            self.save()

    def reset_states(self, state: str = "pending") -> None:
        for it in self.raw["items"]:
            it["state"] = state
            it["note"] = ""
            it["ms"] = 0
            it["summary"] = []
            it["match"] = ""
        self.raw["counts"] = count(self.raw["items"])
        self.save(force=True)

    def save(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._last < 1.0:
            self._dirty = True
            return
        self._last = now
        self._dirty = False
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(self.raw, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass

    def delete(self) -> None:
        for p in (self.path, self.journal):
            try:
                p.unlink()
            except OSError:
                pass

    def summary(self) -> dict:
        counts = count(self.raw["items"])
        return {
            "id": self.raw["id"],
            "feature": self.raw["feature"],
            "mode": self.raw["mode"],
            "created": self.raw["created"],
            "state": self.raw["state"],
            "counts": counts,
            "resumable": counts["pending"] + counts["running"] > 0,
        }
