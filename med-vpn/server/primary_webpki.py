#!/usr/bin/env python3
"""Activate or refresh the trusted IP certificate on the Netherlands node."""
import argparse
import grp
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import urlopen

ACME = Path("/etc/med-vpn-nl-acme/live/med-vpn-nl")
CERT = Path("/etc/hysteria/webpki-cert.pem")
KEY = Path("/etc/hysteria/webpki-key.pem")
IP = "87.199.204.114"
VPN = "hysteria-server"
BOT = "med-vpn-bot"


def run(*args, **kwargs):
    return subprocess.run(args, check=True, timeout=25, **kwargs)


def replace(path, data, mode, gid=0):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        scratch = Path(handle.name)
        try:
            handle.write(data)
            handle.flush()
            os.fchmod(handle.fileno(), mode)
            os.fchown(handle.fileno(), 0, gid)
            os.fsync(handle.fileno())
            scratch.replace(path)
        finally:
            scratch.unlink(missing_ok=True)


def publish_certificates():
    run("openssl", "verify", "-verify_ip", IP, "-untrusted",
        str(ACME / "chain.pem"), str(ACME / "cert.pem"))
    cert, key = [ACME.joinpath(filename).read_bytes() for filename in ("fullchain.pem", "privkey.pem")]
    if all(p.is_file() and p.read_bytes() == data for p, data in [(CERT, cert), (KEY, key)]):
        return False
    gid = grp.getgrnam("hysteria").gr_gid
    replace(CERT, cert, 0o640, gid)
    replace(KEY, key, 0o640, gid)
    return True


def connect(uri):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    hysteria = shutil.which("hysteria") or "/usr/local/bin/hysteria"
    with tempfile.TemporaryDirectory() as folder:
        client = Path(folder) / "client.json"
        client.write_text(json.dumps({"server": uri, "socks5": {"listen": f"127.0.0.1:{port}"}}))
        with subprocess.Popen([hysteria, "client", "-c", str(client)],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
            try:
                for _ in range(24):
                    if proc.poll() is not None:
                        raise RuntimeError("VPN client failed to connect")
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=.2):
                            break
                    except OSError:
                        time.sleep(.25)
                response = run("curl", "--max-time", "7", "--fail", "--silent", "--output", "/dev/null",
                               "--write-out", "%{http_code}", "--proxy", f"socks5h://127.0.0.1:{port}",
                               "https://example.com/", capture_output=True, text=True)
                if response.stdout != "200":
                    raise RuntimeError("VPN HTTPS request did not return 200")
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()


def activate():
    import sys
    import yaml
    from dotenv import set_key

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bot"))
    import config
    import db
    import hysteria_backend
    import multinode
    import subscriptions

    settings = config.settings
    admin = next((c for i in sorted(settings.admin_ids) if (c := db.get_paid_client(i))), None)
    if not admin:
        raise RuntimeError("Paid admin account required for smoke test")
    if urlsplit("//" + settings.hysteria_server_endpoint).hostname != IP:
        raise RuntimeError("Unexpected primary endpoint")
    conf = Path(settings.hysteria_config_path)
    env = Path(config.__file__).with_name(".env")
    backup = Path(tempfile.mkdtemp(prefix="nl-before-webpki-", dir="/root/med-vpn-backups"))
    run("systemctl", "stop", BOT)
    try:
        shutil.copy2(conf, backup / "hysteria.yaml")
        shutil.copy2(env, backup / "env")
        conf_stat = conf.stat()
        cfg = yaml.safe_load(conf.read_text())
        cfg["tls"].update(cert=str(CERT), key=str(KEY))
        changed = yaml.safe_dump(cfg, sort_keys=False).encode()
        replace(conf, changed, conf_stat.st_mode & 0o777, conf_stat.st_gid)
        with tempfile.TemporaryDirectory() as tmp:
            new_env = Path(tmp) / "env"
            shutil.copyfile(env, new_env)
            set_key(new_env, "HYSTERIA_SNI", IP)
            set_key(new_env, "MED_VPN_HYSTERIA_TLS_MODE", "webpki")
            replace(env, new_env.read_bytes(), 0o600)
        os.environ["HYSTERIA_SNI"] = IP
        os.environ["MED_VPN_HYSTERIA_TLS_MODE"] = "webpki"
        from dataclasses import replace as dataclass_replace
        hysteria_backend.settings = dataclass_replace(settings, hysteria_sni=IP)

        run("systemctl", "restart", VPN)
        uri = hysteria_backend.build_hysteria_uri(admin.username, admin.password, "Amsterdam")
        connect(uri)
        print("NL_WEBPKI_HTTPS_OK")
        multinode.sync_once()
        with urlopen(subscriptions.personal_url(admin.telegram_id), timeout=7) as reply:
            routes = [line for line in reply.read(16384).decode().splitlines() if line.startswith("hysteria2://")]
        nl = [line for line in routes if urlsplit(line).hostname == IP]
        if len(nl) != 1 or "pinSHA256" in nl[0] or not any(urlsplit(line).hostname == "31.77.128.106" for line in routes):
            raise RuntimeError("Production feed did not contain both expected routes")
        print("TWO_NODE_FEED_UPDATED")
        run("systemctl", "start", BOT)
        run("systemctl", "is-active", BOT)
    except Exception as exc:
        for saved, dest in [("hysteria.yaml", conf), ("env", env)]:
            old = backup / saved
            if old.exists():
                shutil.copyfile(old, dest)
        run("systemctl", "restart", VPN, BOT)
        raise RuntimeError(f"Activation failed and settings restored ({type(exc).__name__})") from None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("activate", "refresh"))
    action = parser.parse_args().action
    os.umask(0o077)
    changed = publish_certificates()
    if action == "activate":
        activate()
    elif changed:
        run("systemctl", "restart", VPN)


if __name__ == "__main__":
    main()
