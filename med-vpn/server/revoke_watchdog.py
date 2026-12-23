#!/usr/bin/env python3
"""Root-only fallback for Hysteria's deferred kick semantics. No public listener."""
import json
import subprocess
import sys
import urllib.request
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bot"))
from edge_snapshot import Store

def enforce(store, online, restart):
    if not isinstance(online, dict):
        raise ValueError("Invalid online state")
    denied = [identity for identity, count in online.items()
              if isinstance(identity, str) and type(count) is int and count > 0
              and not store.authorized(identity)]
    # Recheck after reading state so a just-confirmed renewal avoids a restart.
    if denied and any(not store.authorized(identity) for identity in denied):
        restart()
        return True
    return False

def main():
    config = json.loads(Path("/etc/med-vpn/edge.json").read_text())
    if config["stats_url"] != "http://127.0.0.1:10000":
        raise ValueError("Loopback stats endpoint required")
    store = Store(config["snapshot"], config["owners"], config)
    request = urllib.request.Request(config["stats_url"] + "/online",
                                      headers={"Authorization": config["stats_secret"]})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=3) as response:
        raw = response.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("Oversized online state")
    def restart():
        subprocess.run(["systemctl", "restart", "med-vpn-obfs"], check=True, timeout=30)
    if enforce(store, json.loads(raw), restart):
        print("UNAUTHORIZED_TRANSPORT_SESSIONS_CLOSED")

if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("Revocation watchdog will retry", file=sys.stderr)
        raise SystemExit(1)
