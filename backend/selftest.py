#!/usr/bin/env python3
"""自检：直接驱动 backend/main.py 走一遍协议，以及「解密 → 标签预览/写入/回滚」。

用法：
  py backend/selftest.py --sample "C:\\...\\某首.mflac" --flac "C:\\...\\某首.flac"

两个参数都可省；都省略时只校验握手与协议层。
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def server_dir() -> Path:
    root = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(root) / "qqtool"


class Backend:
    def __init__(self) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, str(HERE / "main.py")],
            cwd=str(HERE),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
        )
        self.events: queue.Queue = queue.Queue()
        self.seq = 0
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                self.events.put(json.loads(line))
            except ValueError:
                continue

    def call(self, cmd: str, args: dict | None = None, timeout: float = 120) -> dict:
        self.seq += 1
        req_id = self.seq
        self.proc.stdin.write(json.dumps({"id": req_id, "cmd": cmd, "args": args or {}}, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        deadline = time.time() + timeout
        while time.time() < deadline:
            msg = self.events.get(timeout=max(0.1, deadline - time.time()))
            if msg.get("id") == req_id:
                if not msg.get("ok"):
                    raise AssertionError(f"{cmd} 失败：{msg.get('error')}")
                return msg["data"]
        raise AssertionError(f"{cmd} 超时")

    def wait_ready(self, timeout: float = 30) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            msg = self.events.get(timeout=max(0.1, deadline - time.time()))
            if msg.get("event") == "ready":
                return msg["caps"]
        raise AssertionError("后端未就绪")

    def wait_batch(self, batch_id: str, timeout: float = 300) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            msg = self.events.get(timeout=max(0.1, deadline - time.time()))
            if msg.get("event") == "progress" and msg.get("batch") == batch_id and msg["state"] != "running":
                return msg
        raise AssertionError("批次超时")

    def run_batch(self, batch_id: str, timeout: float = 300) -> dict:
        self.call("start", {"id": batch_id})
        return self.wait_batch(batch_id, timeout)

    def close(self) -> None:
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        self.proc.terminate()


def arg(name: str) -> Path | None:
    if name in sys.argv:
        return Path(sys.argv[sys.argv.index(name) + 1])
    return None


def test_decrypt(backend: Backend, sample: Path, root: Path) -> None:
    incoming = root / "in" / "album"
    incoming.mkdir(parents=True)
    copied = incoming / sample.name
    shutil.copy2(sample, copied)

    scanned = backend.call("scan", {"feature": "decrypt", "paths": [str(root / "in")]})
    assert len(scanned["items"]) == 1, scanned
    assert scanned["out"].endswith("in_out"), scanned["out"]
    out_dir = scanned["out"]
    created = backend.call("create", {
        "feature": "decrypt",
        "mode": "run",
        "items": scanned["items"],
        "options": {"workers": 2, "out": out_dir, "overwrite": False, "remove_source": False},
    })
    backend.run_batch(created["id"])
    batch = backend.call("load", {"id": created["id"]})["batch"]
    item = batch["items"][0]
    print("解密：", item["state"], item["note"])
    assert item["state"] == "done", item
    produced = [p for p in Path(out_dir).rglob("*") if p.is_file()]
    assert produced and produced[0].stat().st_size > 0, produced
    assert copied.exists(), "默认应保留源文件"
    # 第二次启动同一批次：应无 pending，直接 done，不重做
    backend.call("drop", {"id": created["id"]})


def test_pause_resume(backend: Backend, sample: Path, root: Path) -> None:
    work = root / "pause"
    work.mkdir()
    for index in range(4):
        shutil.copy2(sample, work / f"{index}.mgg")
    scanned = backend.call("scan", {"feature": "decrypt", "paths": [str(work)]})
    created = backend.call("create", {
        "feature": "decrypt",
        "mode": "run",
        "items": scanned["items"],
        "options": {"workers": 1, "out": str(root / "pause_out"),
                    "overwrite": False, "remove_source": False},
    })
    batch_id = created["id"]
    backend.call("start", {"id": batch_id})
    time.sleep(0.3)
    backend.call("pause", {"id": batch_id})
    msg = backend.wait_batch(batch_id, timeout=120)
    print("暂停：", msg["state"], msg["counts"])
    if msg["state"] == "paused":
        assert msg["counts"]["pending"] >= 1, msg
        backend.call("start", {"id": batch_id})
        backend.wait_batch(batch_id, timeout=300)
    counts = backend.call("load", {"id": batch_id})["batch"]["counts"]
    assert counts["total"] == 4 and counts["done"] == 4, counts
    backend.call("drop", {"id": batch_id})


def test_tags(backend: Backend, flac: Path, root: Path) -> None:
    from mutagen.flac import FLAC

    work = root / "tag"
    work.mkdir(parents=True)
    target = work / "某人 - 某歌.flac"
    shutil.copy2(flac, target)
    audio = FLAC(target)
    audio.clear_pictures()
    audio["title"] = "  某歌  "
    audio["encoder"] = "noise"
    for key in ("artist", "album", "lyrics"):
        if key in audio:
            del audio[key]
    audio.save()

    scanned = backend.call("scan", {"feature": "tag", "paths": [str(work)]})
    assert len(scanned["items"]) == 1, scanned

    options = {"workers": 1, "steps": ["normalize"], "source": "auto"}
    preview = backend.call("create", {"feature": "tag", "mode": "preview",
                                      "items": scanned["items"], "options": options})
    backend.run_batch(preview["id"])
    pitem = backend.call("load", {"id": preview["id"]})["batch"]["items"][0]
    print("预览：", pitem["state"], pitem["summary"])
    assert pitem["state"] == "done" and pitem["summary"], pitem
    assert not (server_dir() / "journals" / f'{preview["id"]}.jsonl').exists(), "预览不应写 journal"

    # 写入
    backend.call("prepare", {"id": preview["id"], "mode": "apply", "options": options, "reset": True})
    backend.run_batch(preview["id"])
    aitem = backend.call("load", {"id": preview["id"]})["batch"]["items"][0]
    print("写入：", aitem["state"], aitem["summary"])
    assert aitem["state"] == "done", aitem
    journal = server_dir() / "journals" / f'{preview["id"]}.jsonl'
    assert journal.exists(), f"缺少 journal：{journal}"
    after = FLAC(target)
    assert after.get("title") == ["某歌"], after.get("title")
    assert after.get("artist") == ["某人"], after.get("artist")
    assert "encoder" not in after, after.keys()

    # 回滚
    rolled = backend.call("rollback", {"id": preview["id"]})
    print("回滚：", rolled)
    assert rolled["ok"] and rolled["restored"] >= 1, rolled
    assert not journal.exists(), "回滚后应清掉 journal"
    restored = FLAC(target)
    assert restored.get("title") == ["  某歌  "], restored.get("title")
    assert restored.get("encoder") == ["noise"], restored.get("encoder")

    # 联网阶段（fetch + sync）：只要不抛异常即可（离线时表现为无需处理 + note）
    net = {"workers": 2, "steps": ["normalize", "fetch", "sync"], "source": "auto", "cover": True, "lyrics": True}
    backend.call("prepare", {"id": preview["id"], "mode": "preview", "options": net, "reset": True})
    backend.run_batch(preview["id"], timeout=180)
    nitem = backend.call("load", {"id": preview["id"]})["batch"]["items"][0]
    print("联网预览：", nitem["state"], nitem["match"], nitem["summary"], nitem["note"])
    assert nitem["state"] in ("done", "skipped"), nitem
    backend.call("drop", {"id": preview["id"]})


def main() -> int:
    sample = arg("--sample")
    flac = arg("--flac")
    backend = Backend()
    caps = backend.wait_ready()
    print("caps:", caps)
    assert caps["um"], "缺少 bin/um.exe"
    assert caps["mutagen"] and caps["requests"], "缺少 Python 依赖 mutagen/requests"
    assert backend.call("ping")["pong"] > 0
    assert "batches" in backend.call("list")

    root = Path(tempfile.mkdtemp(prefix="qqtool-selftest-"))
    try:
        if sample:
            test_decrypt(backend, sample, root)
            test_pause_resume(backend, sample, root)
        if flac:
            test_tags(backend, flac, root)
        print("自检通过")
        return 0
    finally:
        backend.close()
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
