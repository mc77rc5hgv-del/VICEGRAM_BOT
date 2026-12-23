#!/usr/bin/env python3
"""Root-only forced SSH command. Never echo snapshot data or exception contents."""
import fcntl
import json
import os
import sys
import time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bot"))
from edge_snapshot import MAX_BYTES, atomic_write, decode

def apply(config, raw, now=None):
    now = time.time() if now is None else now
    data = decode(raw)
    if not now - 60 <= data["issued_at"] <= now + 10:
        raise ValueError("Snapshot clock outside bounds")
    path = Path(config["snapshot"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            previous = decode(path.read_bytes())
        except FileNotFoundError:
            previous = None
        if previous is not None and previous["issued_at"] > data["issued_at"]:
            raise ValueError("Older snapshot rejected")
        atomic_write(path, raw, config["gid"])

if __name__ == "__main__":
    try:
        if os.geteuid() != 0:
            raise ValueError("Root required")
        config = json.loads(Path("/etc/med-vpn/edge.json").read_text())
        apply(config, sys.stdin.buffer.read(MAX_BYTES + 1))
        print("SNAPSHOT_OK")
    except Exception:
        print("SNAPSHOT_REJECTED", file=sys.stderr)
        raise SystemExit(1)
