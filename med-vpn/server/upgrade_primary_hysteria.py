#!/usr/bin/env python3
"""Roll the primary Hysteria binary forward and verify an authenticated tunnel."""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import shutil
import socket
from statistics import median
import subprocess
import sys
import tempfile
from threading import Thread
import time

BINARY = Path("/usr/local/bin/hysteria")
RELEASE = "v2.14.1"
URL = "https://github.com/HyNetworks/hysteria/releases/download/app/v2.14.1/hysteria-linux-amd64"
SHA256 = "365d2ad2c8c3c5318930ed85f9ed2c204154af4159da327d44253f66fc200115"
UNIT = "hysteria-server"
CHUNK = b"\0" * (64 * 1024)
N_CHUNKS = 64


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", str(N_CHUNKS * len(CHUNK)))
        self.end_headers()
        try:
            for _ in range(N_CHUNKS):
                self.wfile.write(CHUNK)
        except (BrokenPipeError, ConnectionResetError):
            return


def run(*args, **kwargs):
    return subprocess.run(args, check=True, timeout=30, **kwargs)


def test_tunnel(engine, profile, external=False):
    import json
    from contextlib import contextmanager

    @contextmanager
    def connect():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with tempfile.TemporaryDirectory() as work:
            conf = Path(work) / "client.json"
            conf.write_text(json.dumps({"server": profile, "socks5": {"listen": f"127.0.0.1:{port}"}}))
            proc = subprocess.Popen([str(engine), "client", "-c", str(conf)],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                for _ in range(30):
                    if proc.poll() is not None:
                        raise RuntimeError("Hysteria client exited before connecting")
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=.2):
                            break
                    except ConnectionRefusedError:
                        time.sleep(.2)
                else:
                    raise RuntimeError("Timed out connecting to Hysteria")
                yield f"socks5h://127.0.0.1:{port}"
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=3)

    def transfer(proxy, url):
        raw = run("curl", "--silent", "--fail", "--max-time", "10",
                  "--noproxy", "", "--proxy", proxy, "--output", "/dev/null",
                  "--write-out", "%{http_code} %{size_download} %{speed_download}", url,
                  text=True, capture_output=True).stdout.split()
        if raw[0] != "200":
            raise RuntimeError("Tunnel HTTP smoke test failed")
        return int(raw[1]), int(raw[2])

    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with connect() as proxy:
                samples = [transfer(proxy, f"http://127.0.0.1:{server.server_port}/") for _ in range(3)]
                if any(size != N_CHUNKS * len(CHUNK) for size, _ in samples):
                    raise RuntimeError("Incomplete transfer through the tunnel")
                if external:
                    transfer(proxy, "https://example.com/")
        finally:
            server.shutdown()
            worker.join(timeout=3)
    return median(speed for _, speed in samples)


def main():
    os.umask(0o077)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bot"))
    import config
    import db
    import hysteria_backend

    settings = config.settings
    if settings.hysteria_server_endpoint != "87.199.204.114:443":
        raise RuntimeError("Operation restricted to the Netherlands primary")
    if not hysteria_backend.uses_public_ca():
        raise RuntimeError("Verified public certificate required")
    if hashlib.sha256(BINARY.read_bytes()).hexdigest() == SHA256:
        print("ALREADY_CURRENT")
        return
    admin = next((c for i in sorted(settings.admin_ids) if (c := db.get_paid_client(i))), None)
    if not admin:
        raise RuntimeError("A paid administrator account is required for verification")
    profile = hysteria_backend.build_hysteria_uri(admin.username, admin.password, "Smoke test")

    with tempfile.TemporaryDirectory(dir=BINARY.parent, prefix=".med-vpn-engine-") as directory:
        candidate = Path(directory) / "hysteria"
        run("curl", "--fail", "--silent", "--show-error", "--location", "--proto", "=https", "--proto-redir", "=https", "--max-time", "25",
            "--output", str(candidate), URL)
        if hashlib.sha256(candidate.read_bytes()).hexdigest() != SHA256:
            raise RuntimeError("Release SHA-256 mismatch")
        candidate.chmod(0o755)
        version = run(str(candidate), "version", text=True, capture_output=True).stdout
        if RELEASE not in version:
            raise RuntimeError("Unexpected candidate version")
        print("OFFICIAL_RELEASE_VERIFIED", RELEASE, flush=True)
        old_speed = test_tunnel(candidate, profile, external=True)
        saved = Path(tempfile.mkdtemp(prefix="nl-engine-", dir="/root/med-vpn-backups")) / "hysteria"
        shutil.copy2(BINARY, saved)
        try:
            candidate.replace(BINARY)
            run("systemctl", "restart", UNIT)
            run("systemctl", "is-active", UNIT)
            new_speed = test_tunnel(BINARY, profile, external=True)
            print("SERVER_LOOPBACK_MEDIAN_BYTES_SEC", old_speed, new_speed, flush=True)
            print("NL_ENGINE_TUNNEL_OK", RELEASE, flush=True)
        except Exception as exc:
            rollback = Path(directory) / "rollback"
            shutil.copy2(saved, rollback)
            rollback.replace(BINARY)
            run("systemctl", "restart", UNIT)
            test_tunnel(BINARY, profile, external=True)
            raise RuntimeError(f"Upgrade failed and previous engine restored: {type(exc).__name__}") from None


if __name__ == "__main__":
    main()
