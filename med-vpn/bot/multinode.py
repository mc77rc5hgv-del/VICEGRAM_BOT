"""Publish paid-only, short-lived access snapshots to Finland over forced-command SSH."""
import fcntl
import hashlib
import json
import os
import secrets
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
import db
import hysteria_backend
from config import settings
from edge_snapshot import MAX_BYTES, validate

# A recent acknowledgement is safe only for the exact same access state.
# Renewals, revocations and transport changes all change this fingerprint.
ACK_REUSE_SECONDS = 25
_last_ack: tuple[bytes, float] | None = None


class SyncError(RuntimeError):
    pass

def enabled():
    return bool(os.environ.get("MED_VPN_EDGE_SSH_KEY"))

def snapshot(now=None):
    now = time.time() if now is None else now
    rows = []
    with db._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        clients = conn.execute("""SELECT c.* FROM clients c WHERE revoked_at IS NULL
            AND expires_at IS NOT NULL AND EXISTS(
              SELECT 1 FROM purchases p WHERE p.telegram_id=c.telegram_id AND p.amount>0)""").fetchall()
        for row in clients:
            try:
                expiry = datetime.fromisoformat(row["expires_at"])
                if expiry.tzinfo is None or expiry.timestamp() <= now:
                    continue
            except ValueError:
                continue
            token = conn.execute("SELECT token FROM subscription_tokens WHERE telegram_id=?", (row["telegram_id"],)).fetchone()
            if token is None:
                value = secrets.token_urlsafe(32)
                conn.execute("INSERT INTO subscription_tokens VALUES(?,?)", (row["telegram_id"], value))
            else:
                value = token["token"]
            rows.append({"username": row["username"], "password": row["password"], "token": value,
                         "expires": expiry.timestamp(), "primary_uri": hysteria_backend.build_hysteria_uri(
                             row["username"], row["password"], "Netherlands")})
    data = {"version": 1, "issued_at": now, "support": settings.support_username.lstrip("@"), "users": rows}
    validate(data)
    raw = json.dumps(data, ensure_ascii=True, allow_nan=False).encode()
    if len(raw) > MAX_BYTES:
        raise SyncError("Snapshot capacity exceeded")
    return raw

def _sync_once(*, reuse_recent=False):
    global _last_ack
    if not enabled():
        return
    key = Path(os.environ["MED_VPN_EDGE_SSH_KEY"])
    if not key.is_absolute() or not key.is_file() or key.stat().st_mode & 0o077:
        raise SyncError("Dedicated private SSH key required")
    lock_path = Path(settings.db_path).parent / ".finland-sync.lock"
    with lock_path.open("a") as lock:
        deadline = time.monotonic() + 5
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise SyncError("Sync is busy")
                time.sleep(.05)
        raw = snapshot()
        content = json.loads(raw)
        del content["issued_at"]
        key_stat = key.stat()
        fingerprint = hashlib.sha256(json.dumps(
            [str(key), key_stat.st_ino, key_stat.st_mtime_ns, content],
            sort_keys=True, separators=(",", ":"), ensure_ascii=True
        ).encode()).digest()
        started = time.monotonic()
        if reuse_recent and _last_ack:
            previous, sent_at = _last_ack
            if previous == fingerprint and started - sent_at < ACK_REUSE_SECONDS:
                return
        # A failed SSH attempt may have reached the edge before its reply was lost.
        _last_ack = None
        try:
            result = subprocess.run(
                ["ssh", "-i", str(key), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
                 "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=5",
                 "root@31.77.128.106"],
                input=raw, capture_output=True, timeout=15)
            if result.returncode or result.stdout.strip() != b"SNAPSHOT_OK":
                raise SyncError("Finland has not confirmed access")
            _last_ack = fingerprint, started
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SyncError("Finland sync unavailable") from None

def sync_once(*, reuse_recent=False):
    try:
        return _sync_once(reuse_recent=reuse_recent)
    except SyncError:
        raise
    except Exception:
        # Keep retries alive on transient database/file/validation failures.
        # Do not expose subprocess arguments, snapshot data or OS exception contents.
        raise SyncError("Finland synchronization unavailable") from None


def ensure_synced():
    """Issue a link without reconnecting over SSH when the same state is acknowledged."""
    return sync_once(reuse_recent=True)
