#!/usr/bin/env python3
"""Root-only Finland activation, preserving the existing owner credential."""
import grp
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

CONFIG = Path("/etc/med-vpn/edge.json")
STATE = Path("/var/lib/med-vpn-edge")
OBFS = Path("/etc/hysteria/obfs.json")

def migrate_owners(config, expiries):
    users = config.get("auth", {}).get("userpass")
    if config.get("auth", {}).get("type") != "userpass" or not isinstance(users, dict):
        raise ValueError("Expected initial static configuration")
    owners = {}
    for username, password in users.items():
        if username == "_placeholder":
            continue
        if not username.startswith("owner-fi-") or username not in expiries:
            raise ValueError("Unknown account requires explicit migration")
        if not isinstance(password, str) or not isinstance(expiries[username], (int, float)):
            raise ValueError("Invalid administrative account")
        owners[username] = {"password": password, "expires": expiries[username]}
    return owners

def write(path, value, gid):
    path = Path(path)
    temp = path.with_suffix(path.suffix + ".new")
    with temp.open("w") as stream:
        json.dump(value, stream, indent=2)
        stream.flush(); os.fsync(stream.fileno())
    os.chown(temp, 0, gid); os.chmod(temp, 0o640)
    os.replace(temp, path)

def prepare_directory(path, gid):
    path = Path(path)
    path.mkdir(mode=0o750, parents=True, exist_ok=True)
    os.chown(path, 0, gid)
    # mkdir modes are filtered by root's restrictive umask.
    os.chmod(path, 0o750)


def run(*args):
    subprocess.run(args, check=True, timeout=40, stdout=subprocess.DEVNULL)

def install():
    if os.geteuid() != 0:
        raise ValueError("Root required")
    if CONFIG.exists():
        print("EDGE_ALREADY_CONFIGURED")
        return
    root = Path(__file__).resolve().parents[2]
    version = root.name
    if not re.fullmatch(r"[a-f0-9]{40}", version):
        raise ValueError("An immutable reviewed release is required")
    if not (root / "med-vpn/bot/edge_agent.py").is_file():
        raise ValueError("Incomplete release")
    sys.path.insert(0, str(root / "med-vpn/bot"))
    from edge_snapshot import connection_id
    gid = grp.getgrnam("hysteria").gr_gid
    old = OBFS.read_bytes()
    cfg = json.loads(old)
    owners = migrate_owners(cfg, json.loads(Path("/root/med-vpn-ops/accounts.json").read_text()))
    import secrets
    secret = secrets.token_urlsafe(32)
    config = {"host": "31.77.128.106", "obfs_password": cfg["obfs"]["salamander"]["password"],
              "snapshot": str(STATE / "snapshot.json"), "owners": str(STATE / "owners.json"),
              "gid": gid, "cert": "/etc/hysteria/cert.pem", "key": "/etc/hysteria/key.pem",
              "stats_url": "http://127.0.0.1:10000", "stats_secret": secret}
    public_key = Path("/root/med-vpn-ops/sync.pub").read_text().split()
    if len(public_key) < 2 or public_key[0] != "ssh-ed25519" or not re.fullmatch(r"[A-Za-z0-9+/=]+", public_key[1]):
        raise ValueError("Invalid publishing public key")
    backup = Path("/root/med-vpn-ops/before-multinode")
    backup.mkdir(mode=0o700, exist_ok=True)
    (backup / "obfs.json").write_bytes(old)
    os.chmod(backup / "obfs.json", 0o600)
    prepare_directory(STATE, gid)
    prepare_directory(CONFIG.parent, gid)
    write(config["owners"], owners, gid)
    write(config["snapshot"], {"version": 1, "issued_at": time.time(), "support": "vmeda_helper", "users": []}, gid)
    write(CONFIG, config, gid)
    link = Path("/opt/med-vpn-edge-release")
    if link.exists() or link.is_symlink():
        raise ValueError("Release link already exists")
    link.symlink_to(root)
    shutil.copyfile(root / "med-vpn/server/med-vpn-edge.service", "/etc/systemd/system/med-vpn-edge.service")
    for name in ("med-vpn-revoke-watchdog.service", "med-vpn-revoke-watchdog.timer"):
        shutil.copyfile(root / "med-vpn/server" / name, Path("/etc/systemd/system") / name)
    timer_was_active = subprocess.run(["systemctl", "is-active", "--quiet", "med-vpn-expiry.timer"]).returncode == 0
    try:
        run("systemctl", "daemon-reload")
        run("systemctl", "enable", "--now", "med-vpn-edge")
        for attempt in range(15):
            try:
                request = urllib.request.Request("http://127.0.0.1:8788/auth",
                    data=json.dumps({"auth": "invalid:wrong"}).encode(),
                    headers={"Content-Type": "application/json"})
                result = json.load(urllib.request.urlopen(request, timeout=2))
                if result != {"ok": False, "id": ""}:
                    raise ValueError("Unexpected local auth response")
                break
            except OSError:
                if attempt == 14:
                    raise
                time.sleep(.5)
        run("systemctl", "stop", "med-vpn-expiry.timer")
        cfg["auth"] = {"type": "http", "http": {"url": "http://127.0.0.1:8788/auth"}}
        cfg["trafficStats"] = {"listen": "127.0.0.1:10000", "secret": secret}
        write(OBFS, cfg, gid)
        run("systemctl", "restart", "med-vpn-obfs")
        run("systemctl", "is-active", "--quiet", "med-vpn-obfs")
        for username, row in owners.items():
            if row["expires"] <= time.time():
                continue
            request = urllib.request.Request("http://127.0.0.1:8788/auth",
                data=json.dumps({"auth": username + ":" + row["password"]}).encode(),
                headers={"Content-Type": "application/json"})
            result = json.load(urllib.request.urlopen(request, timeout=3))
            if result != {"ok": True, "id": connection_id(username, row["password"])}:
                raise ValueError("Administrative access migration failed")
        run("systemctl", "disable", "med-vpn-expiry.timer")
        wrapper = Path("/usr/local/sbin/med-vpn-apply-snapshot")
        wrapper.write_text("#!/bin/sh\nexec /usr/bin/python3 " + str(root / "med-vpn/server/apply_snapshot.py") + "\n")
        os.chmod(wrapper, 0o700)
        auth = Path("/root/.ssh/authorized_keys")
        existing = auth.read_text() if auth.exists() else ""
        entry = 'restrict,command="/usr/local/sbin/med-vpn-apply-snapshot" ' + " ".join(public_key[:2])
        matches = [line for line in existing.splitlines() if public_key[1] in line.split()]
        if matches and matches != [entry]:
            raise ValueError("Publishing key already present with unexpected permissions")
        if not matches:
            with auth.open("a") as out:
                out.write(("\n" if existing and not existing.endswith("\n") else "") + entry + "\n")
        os.chmod(auth, 0o600)
        run("systemctl", "enable", "--now", "med-vpn-revoke-watchdog.timer")
    except Exception:
        subprocess.run(["systemctl", "disable", "--now", "med-vpn-revoke-watchdog.timer"], check=False)
        subprocess.run(["systemctl", "stop", "med-vpn-revoke-watchdog.service"], check=False)
        subprocess.run(["systemctl", "disable", "--now", "med-vpn-edge"], check=False)
        restore = OBFS.with_suffix(".restore")
        restore.write_bytes(old); os.chown(restore, 0, gid); os.chmod(restore, 0o640)
        os.replace(restore, OBFS)
        subprocess.run(["systemctl", "restart", "med-vpn-obfs"], check=False)
        if timer_was_active:
            subprocess.run(["systemctl", "enable", "--now", "med-vpn-expiry.timer"], check=False)
        CONFIG.unlink(missing_ok=True)
        link.unlink(missing_ok=True)
        raise
    print("FINLAND_EDGE_AGENT_READY")

if __name__ == "__main__":
    os.umask(0o077)
    try:
        install()
    except Exception:
        print("EDGE_ACTIVATION_FAILED: previous VPN configuration retained or restored", file=sys.stderr)
        raise SystemExit(1)
