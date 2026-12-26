import sqlite3
import math
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from config import settings

_SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    telegram_id   INTEGER PRIMARY KEY,
    telegram_name TEXT,
    username      TEXT NOT NULL UNIQUE,
    password      TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    revoked_at    TEXT,
    expires_at    TEXT
);

CREATE TABLE IF NOT EXISTS users (
    telegram_id   INTEGER PRIMARY KEY,
    telegram_name TEXT,
    referred_by   INTEGER,
    balance       REAL NOT NULL DEFAULT 0,
    joined_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS purchases (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_id  INTEGER NOT NULL,
    amount       REAL NOT NULL,
    currency     TEXT NOT NULL,
    commission   REAL NOT NULL,
    referrer_id  INTEGER,
    created_at   TEXT NOT NULL
);
"""


@contextmanager
def _connect():
    Path(settings.db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.db_path)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    with _connect() as conn:
        conn.executescript(_SCHEMA)
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(clients)").fetchall()}
        if "expires_at" not in cols:
            conn.execute("ALTER TABLE clients ADD COLUMN expires_at TEXT")
        conn.executescript(_RECEIPTS_SCHEMA)
        conn.executescript(_SUBSCRIPTION_SCHEMA)


@dataclass
class Client:
    telegram_id: int
    telegram_name: str | None
    username: str
    password: str
    created_at: str
    revoked_at: str | None
    expires_at: str | None = None

    @property
    def is_active(self) -> bool:
        return self.revoked_at is None


def _row_to_client(row: sqlite3.Row) -> Client:
    return Client(**dict(row))


def get_active_client(telegram_id: int) -> Client | None:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM clients WHERE telegram_id = ? AND revoked_at IS NULL",
            (telegram_id,),
        ).fetchone()
        return _row_to_client(row) if row else None


def create_client(telegram_id: int, telegram_name: str | None, username: str, password: str) -> Client:
    """Free/unlimited access (/getconfig) — clears any prior subscription expiry."""
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        conn.execute(
            """INSERT INTO clients (telegram_id, telegram_name, username, password, created_at, revoked_at, expires_at)
               VALUES (?, ?, ?, ?, ?, NULL, NULL)
               ON CONFLICT(telegram_id) DO UPDATE SET
                 telegram_name=excluded.telegram_name,
                 username=excluded.username,
                 password=excluded.password,
                 created_at=excluded.created_at,
                 revoked_at=NULL,
                 expires_at=NULL""",
            (telegram_id, telegram_name, username, password, now),
        )
    client = get_active_client(telegram_id)
    assert client is not None
    return client


def revoke_client(telegram_id: int) -> Client | None:
    client = get_active_client(telegram_id)
    if client is None:
        return None
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        conn.execute(
            "UPDATE clients SET revoked_at = ? WHERE telegram_id = ?",
            (now, telegram_id),
        )
        conn.execute("DELETE FROM subscription_tokens WHERE telegram_id=?",(telegram_id,))
        conn.execute("DELETE FROM subscription_routes WHERE telegram_id=?",(telegram_id,))
    return client


def extend_expiry(telegram_id: int, months: int) -> str:
    """Extends (or starts) a client's paid subscription. Assumes the client row already exists."""
    client = get_active_client(telegram_id)
    now = datetime.now(timezone.utc)
    base = now
    if client and client.expires_at:
        try:
            current = datetime.fromisoformat(client.expires_at)
            if current.tzinfo is not None and current > now:
                base = current
        except ValueError:
            pass
    new_expiry = (base + timedelta(days=30 * months)).isoformat()
    with _connect() as conn:
        conn.execute("UPDATE clients SET expires_at = ? WHERE telegram_id = ?", (new_expiry, telegram_id))
    return new_expiry


def list_free_unlimited_clients() -> list[Client]:
    """Active clients with no subscription expiry — i.e. the free /getconfig path."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM clients WHERE revoked_at IS NULL AND expires_at IS NULL"
        ).fetchall()
        return [_row_to_client(r) for r in rows]


def list_expired_clients() -> list[Client]:
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM clients WHERE revoked_at IS NULL AND expires_at IS NOT NULL AND expires_at < ?",
            (now,),
        ).fetchall()
        return [_row_to_client(r) for r in rows]


def find_by_username(username: str) -> int | None:
    username = username.lstrip("@")
    with _connect() as conn:
        row = conn.execute(
            """SELECT telegram_id FROM users WHERE telegram_name = ? COLLATE NOCASE
               UNION
               SELECT telegram_id FROM clients WHERE telegram_name = ? COLLATE NOCASE""",
            (username, username),
        ).fetchone()
        return row["telegram_id"] if row else None


def stats() -> dict:
    with _connect() as conn:
        active = conn.execute("SELECT COUNT(*) FROM clients WHERE revoked_at IS NULL").fetchone()[0]
        revoked = conn.execute("SELECT COUNT(*) FROM clients WHERE revoked_at IS NOT NULL").fetchone()[0]
        with_subscription = conn.execute(
            "SELECT COUNT(*) FROM clients WHERE revoked_at IS NULL AND expires_at IS NOT NULL"
        ).fetchone()[0]
        total_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        purchases_count = conn.execute("SELECT COUNT(*) FROM purchases").fetchone()[0]
        revenue_rows = conn.execute(
            "SELECT currency, SUM(amount) AS total FROM purchases GROUP BY currency"
        ).fetchall()
        commission_total = conn.execute("SELECT COALESCE(SUM(commission), 0) FROM purchases").fetchone()[0]
        balance_owed = conn.execute("SELECT COALESCE(SUM(balance), 0) FROM users").fetchone()[0]
    return {
        "active": active,
        "revoked": revoked,
        "with_subscription": with_subscription,
        "free_unlimited": active - with_subscription,
        "total_users": total_users,
        "purchases_count": purchases_count,
        "revenue": {r["currency"]: r["total"] for r in revenue_rows},
        "commission_total": commission_total,
        "balance_owed": balance_owed,
    }


def list_active_clients(limit: int = 50, offset: int = 0) -> list[Client]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM clients WHERE revoked_at IS NULL ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        return [_row_to_client(r) for r in rows]


@dataclass
class User:
    telegram_id: int
    telegram_name: str | None
    referred_by: int | None
    balance: float
    joined_at: str


def _row_to_user(row: sqlite3.Row) -> User:
    return User(**dict(row))


def get_user(telegram_id: int) -> User | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)).fetchone()
        return _row_to_user(row) if row else None


def get_or_create_user(telegram_id: int, telegram_name: str | None, referred_by: int | None = None) -> User:
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        conn.execute(
            """INSERT INTO users (telegram_id, telegram_name, referred_by, balance, joined_at)
               VALUES (?, ?, ?, 0, ?)
               ON CONFLICT(telegram_id) DO UPDATE SET telegram_name=excluded.telegram_name""",
            (telegram_id, telegram_name, referred_by, now),
        )
    user = get_user(telegram_id)
    assert user is not None
    return user


def referral_stats(telegram_id: int) -> dict:
    with _connect() as conn:
        invited = conn.execute(
            "SELECT COUNT(*) FROM users WHERE referred_by = ?", (telegram_id,)
        ).fetchone()[0]
        row = conn.execute("SELECT balance FROM users WHERE telegram_id = ?", (telegram_id,)).fetchone()
    return {"invited": invited, "balance": row["balance"] if row else 0.0}


def record_purchase(telegram_id: int, amount: float, currency: str) -> dict:
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError("Purchase amount must be positive and finite")
    if currency not in ("RUB", "XTR"):
        raise ValueError("Unsupported purchase currency")
    if currency == "XTR" and amount != int(amount):
        raise ValueError("Stars amount must be integral")
    user = get_user(telegram_id)
    referrer_id = user.referred_by if user else None
    commission = round(amount * settings.referral_commission_rate, 2) if referrer_id else 0.0
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        conn.execute(
            """INSERT INTO purchases (telegram_id, amount, currency, commission, referrer_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (telegram_id, amount, currency, commission, referrer_id, now),
        )
        if referrer_id and commission > 0:
            conn.execute(
                """INSERT INTO users (telegram_id, telegram_name, referred_by, balance, joined_at)
                   VALUES (?, NULL, NULL, ?, ?)
                   ON CONFLICT(telegram_id) DO UPDATE SET balance = balance + ?""",
                (referrer_id, commission, now, commission),
            )
    return {"referrer_id": referrer_id, "commission": commission}


def payout_balance(telegram_id: int) -> float:
    user = get_user(telegram_id)
    amount = user.balance if user else 0.0
    with _connect() as conn:
        conn.execute("UPDATE users SET balance = 0 WHERE telegram_id = ?", (telegram_id,))
    return amount

def get_paid_client(telegram_id: int) -> Client | None:
    client = get_active_client(telegram_id)
    if client is None or not client.expires_at:
        return None
    try:
        expiry = datetime.fromisoformat(client.expires_at)
        if expiry.tzinfo is None or expiry <= datetime.now(timezone.utc):
            return None
    except ValueError:
        return None
    with _connect() as conn:
        payment = conn.execute(
            "SELECT 1 FROM purchases WHERE telegram_id = ? AND amount > 0 LIMIT 1",
            (telegram_id,)).fetchone()
    return client if payment else None

def purchase_history(telegram_id: int) -> list[dict]:
    with _connect() as conn:
        return [dict(row) for row in conn.execute(
            "SELECT amount,currency,created_at FROM purchases WHERE telegram_id = ? ORDER BY id DESC LIMIT 5",
            (telegram_id,))]

def paying_referrals(telegram_id: int) -> int:
    with _connect() as conn:
        return conn.execute(
            "SELECT COUNT(DISTINCT telegram_id) FROM purchases WHERE referrer_id = ? AND amount > 0",
            (telegram_id,)).fetchone()[0]

def referral_earnings(telegram_id: int) -> dict[str, float]:
    """Lifetime accrual per currency; never sum RUB and XTR into a withdrawable amount."""
    with _connect() as conn:
        return {row["currency"]: row["total"] for row in conn.execute(
            "SELECT currency,SUM(commission) AS total FROM purchases WHERE referrer_id = ? GROUP BY currency",
            (telegram_id,))}

_RECEIPTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS payment_receipts (
 charge_id TEXT PRIMARY KEY, telegram_id INTEGER NOT NULL, plan_key TEXT NOT NULL,
 amount INTEGER NOT NULL, currency TEXT NOT NULL, received_at TEXT NOT NULL, applied_at TEXT
);
"""
def register_receipt(charge_id,telegram_id,plan_key,amount,currency):
    if not charge_id or len(charge_id)>512 or not (currency=="XTR" or (currency=="RUB" and charge_id.startswith("codeepay:"))) or type(amount) is not int or amount<=0:
        raise ValueError("Invalid payment receipt")
    now=datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row=conn.execute("SELECT * FROM payment_receipts WHERE charge_id=?",(charge_id,)).fetchone()
        if row:
            if (row["telegram_id"],row["plan_key"],row["amount"],row["currency"])!=(telegram_id,plan_key,amount,currency):
                raise ValueError("Receipt does not match payment")
            return bool(row["applied_at"])
        conn.execute("INSERT INTO payment_receipts VALUES(?,?,?,?,?,?,NULL)",
                     (charge_id,telegram_id,plan_key,amount,currency,now))
    return False

def apply_subscription(telegram_id,months,amount,currency,charge_id=None):
    if months not in (1,3,6,12) or not math.isfinite(amount) or amount<=0:
        raise ValueError("Invalid subscription")
    if currency not in ("RUB","XTR") or (currency=="XTR" and amount!=int(amount)):
        raise ValueError("Invalid currency or Stars amount")
    now=datetime.now(timezone.utc)
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if charge_id:
            receipt=conn.execute("SELECT * FROM payment_receipts WHERE charge_id=?",(charge_id,)).fetchone()
            if receipt is None or (receipt["telegram_id"],receipt["amount"],receipt["currency"])!=(telegram_id,amount,currency):
                raise ValueError("Missing or mismatched receipt")
            if receipt["applied_at"]:
                return False
            if receipt["plan_key"]!=str(months)+"m":
                raise ValueError("Receipt plan mismatch")
        client=conn.execute("SELECT * FROM clients WHERE telegram_id=? AND revoked_at IS NULL",(telegram_id,)).fetchone()
        if client is None:
            raise ValueError("Provisioned active client required")
        base=now
        if client["expires_at"]:
            try:
                current=datetime.fromisoformat(client["expires_at"])
                if current.tzinfo is not None and current>now: base=current
            except ValueError:
                pass
        user=conn.execute("SELECT referred_by FROM users WHERE telegram_id=?",(telegram_id,)).fetchone()
        referrer=user["referred_by"] if user else None
        commission=round(amount*settings.referral_commission_rate,2) if referrer else 0
        stamp=now.isoformat()
        conn.execute("UPDATE clients SET expires_at=? WHERE telegram_id=?",
                     ((base+timedelta(days=30*months)).isoformat(),telegram_id))
        conn.execute("""INSERT INTO purchases(telegram_id,amount,currency,commission,referrer_id,created_at)
                     VALUES(?,?,?,?,?,?)""",(telegram_id,amount,currency,commission,referrer,stamp))
        if referrer and commission>0:
            conn.execute("""INSERT INTO users(telegram_id,balance,joined_at) VALUES(?,?,?)
                ON CONFLICT(telegram_id) DO UPDATE SET balance=users.balance+excluded.balance""",
                (referrer,commission,stamp))
        if charge_id:
            conn.execute("UPDATE payment_receipts SET applied_at=? WHERE charge_id=?",(stamp,charge_id))
    return True

def receipt_applied(charge_id):
    with _connect() as conn:
        row=conn.execute("SELECT applied_at FROM payment_receipts WHERE charge_id=?",(charge_id,)).fetchone()
    return bool(row and row["applied_at"])

def pending_receipts(telegram_id=None):
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM payment_receipts WHERE applied_at IS NULL"+
            (" AND telegram_id=?" if telegram_id is not None else "")+
            " ORDER BY received_at LIMIT 20",
            (telegram_id,) if telegram_id is not None else ())]

_SUBSCRIPTION_SCHEMA = """
CREATE TABLE IF NOT EXISTS subscription_tokens (
 telegram_id INTEGER PRIMARY KEY, token TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS subscription_routes (
 telegram_id INTEGER NOT NULL,node_id TEXT NOT NULL,uri TEXT NOT NULL,
 PRIMARY KEY(telegram_id,node_id)
);
"""
def subscription_token(telegram_id):
    import secrets
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row=conn.execute("SELECT token FROM subscription_tokens WHERE telegram_id=?",(telegram_id,)).fetchone()
        if row: return row[0]
        token=secrets.token_urlsafe(32)
        conn.execute("INSERT INTO subscription_tokens VALUES(?,?)",(telegram_id,token))
    return token

def subscription_owner(token):
    with _connect() as conn:
        row=conn.execute("SELECT telegram_id FROM subscription_tokens WHERE token=?",(token,)).fetchone()
    return row[0] if row else None

def subscription_routes(telegram_id):
    with _connect() as conn:
        return {r["node_id"]:r["uri"] for r in conn.execute(
            "SELECT node_id,uri FROM subscription_routes WHERE telegram_id=?",(telegram_id,))}
