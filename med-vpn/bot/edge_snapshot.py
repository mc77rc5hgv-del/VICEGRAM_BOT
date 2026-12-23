"""Bounded snapshots transported over authenticated SSH; no public write endpoint."""
import base64
import hashlib
import hmac
import json
import math
import os
import re
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit, urlunsplit

MAX_BYTES = 4 * 1024 * 1024
LEASE_SECONDS = 300
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
USERNAME = re.compile(r"tg[1-9][0-9]{0,18}")
NL_TITLE = "🇳🇱 Нидерланды · Амстердам"
FI_TITLE = "🇫🇮 Финляндия · Хельсинки"

def connection_id(username, password):
    # Version the stats identity so a queued kick cannot target a replacement key.
    generation = hashlib.sha256((username + ":" + password).encode()).hexdigest()[:16]
    return username + "." + generation


def number(value):
    return type(value) in (int, float) and math.isfinite(value)

def safe_uri(uri):
    if not isinstance(uri, str) or len(uri) > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in uri):
        raise ValueError("Invalid VPN URI")
    p = urlsplit(uri)
    if p.scheme not in ("hysteria2", "hy2") or not p.hostname or not p.username or not p.password:
        raise ValueError("Authenticated Hysteria URI required")
    if not p.port:
        raise ValueError("Explicit port required")
    q = parse_qs(p.query, keep_blank_values=True)
    if any(k.lower() in ("insecure", "allowinsecure", "allow_insecure") for k in q):
        raise ValueError("TLS bypass flags forbidden")
    if "pinSHA256" in q and (len(q["pinSHA256"]) != 1 or not re.fullmatch(r"[a-fA-F0-9]{64}", q["pinSHA256"][0].replace(":", ""))):
        raise ValueError("Invalid certificate fingerprint")
    return p

def validate(data):
    if not isinstance(data, dict) or set(data) != {"version", "issued_at", "support", "users"} or type(data["version"]) is not int or data["version"] != 1:
        raise ValueError("Invalid snapshot")
    if not number(data["issued_at"]) or not re.fullmatch(r"[A-Za-z0-9_]{5,32}", data["support"]):
        raise ValueError("Invalid metadata")
    rows = data["users"]
    if not isinstance(rows, list) or len(rows) > 10000:
        raise ValueError("Invalid user count")
    names, tokens = set(), set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"username", "password", "token", "expires", "primary_uri"}:
            raise ValueError("Invalid user")
        u, password, token = row["username"], row["password"], row["token"]
        if not isinstance(u, str) or not USERNAME.fullmatch(u) or u in names:
            raise ValueError("Invalid identity")
        if not isinstance(password, str) or not 16 <= len(password) <= 256 or not password.isascii() or any(ord(c) <= 32 or ord(c) >= 127 for c in password):
            raise ValueError("Invalid credential")
        if not isinstance(token, str) or not TOKEN.fullmatch(token) or token in tokens:
            raise ValueError("Invalid token")
        if not number(row["expires"]) or not data["issued_at"] < row["expires"] <= 253402300799:
            raise ValueError("Invalid expiry")
        p = safe_uri(row["primary_uri"])
        from urllib.parse import unquote
        if unquote(p.username) != u or unquote(p.password) != password:
            raise ValueError("URI identity mismatch")
        names.add(u)
        tokens.add(token)
    return data

def decode(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError("Snapshot too large")
    return validate(json.loads(raw))

def atomic_write(path, data, gid):
    path = Path(path)
    fd, name = tempfile.mkstemp(prefix=".snapshot-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chown(name, 0, gid)
        os.chmod(name, 0o640)
        os.replace(name, path)
        directory = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(name):
            os.unlink(name)

class Store:
    def __init__(self, path, owner_path, node, clock=time.time):
        self.path, self.owner_path, self.node, self.clock = Path(path), Path(owner_path), node, clock
        self._stamp, self.data, self.by_name, self.by_token = None, None, {}, {}

    def refresh(self):
        try:
            stat = self.path.stat()
            stamp = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
            if stamp == self._stamp:
                return
            if stat.st_size > MAX_BYTES:
                raise ValueError("Oversized state")
            data = decode(self.path.read_bytes())
            by_name = {r["username"]: r for r in data["users"]}
            by_token = {r["token"]: r for r in data["users"]}
            self.data, self.by_name, self.by_token, self._stamp = data, by_name, by_token, stamp
        except (OSError, ValueError, TypeError, KeyError):
            self.data, self.by_name, self.by_token, self._stamp = None, {}, {}, None

    def current(self):
        self.refresh()
        now = self.clock()
        return self.data is not None and self.data["issued_at"] - 10 <= now < self.data["issued_at"] + LEASE_SECONDS

    def owner(self, username):
        try:
            owners = json.loads(self.owner_path.read_text())
            row = owners.get(username)
            return row if row and number(row["expires"]) and row["expires"] > self.clock() else None
        except (OSError, ValueError, TypeError, KeyError):
            return None

    def row(self, username):
        if self.current():
            row = self.by_name.get(username)
            if row and row["expires"] > self.clock():
                return row
        return self.owner(username)

    def authorized(self, identity):
        if not isinstance(identity, str) or "." not in identity:
            return False
        username = identity.rsplit(".", 1)[0]
        row = self.row(username)
        return bool(row and hmac.compare_digest(identity, connection_id(username, row["password"])))

    def authenticate(self, auth):
        if not isinstance(auth, str) or len(auth) > 512 or not auth.isascii() or ":" not in auth:
            return None
        username, password = auth.split(":", 1)
        row = self.row(username)
        return connection_id(username, password) if row and hmac.compare_digest(row["password"], password) else None

    def render(self, token):
        if not isinstance(token, str) or not TOKEN.fullmatch(token) or not self.current():
            return None
        row = self.by_token.get(token)
        if not row or row["expires"] <= self.clock():
            return None
        p = safe_uri(row["primary_uri"])
        nl = urlunsplit(p._replace(fragment=quote(NL_TITLE, safe="")))
        n = self.node
        q = urlencode({"sni": n["host"], "obfs": "salamander", "obfs-password": n["obfs_password"]})
        fi = "hysteria2://" + quote(row["username"], safe="") + ":" + quote(row["password"], safe="") + "@" + n["host"] + ":8443/?" + q + "#" + quote(FI_TITLE, safe="")
        return "\n".join([
            "#profile-title: base64:" + base64.b64encode(b"MED VPN").decode(),
            "#profile-update-interval: 1",
            "#subscription-userinfo: expire=" + str(int(row["expires"])),
            "#support-url: https://t.me/" + self.data["support"],
            nl, fi, ""
        ])
