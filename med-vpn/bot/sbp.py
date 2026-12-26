"""MED VPN invoices paid through the merchant's authenticated codeePay API."""
import asyncio
import json
import logging
import os
import secrets
from decimal import Decimal
from time import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import db

API = "https://codeepay.xyz"
log = logging.getLogger(__name__)
CHECK_INTERVAL = 30
MAX_RESPONSE = 65536


class ProviderError(Exception):
    pass


class CheckoutRejected(ProviderError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def enabled():
    return bool(os.environ.get("CODEEPAY_API_KEY", "").strip())


def _post(path, payload):
    if not enabled():
        raise ProviderError("Merchant key unavailable")
    req = Request(API + path, json.dumps(payload).encode(),
                  {"X-Api-Key": os.environ["CODEEPAY_API_KEY"].strip(),
                   "Content-Type": "application/json"}, method="POST")
    try:
        with build_opener(NoRedirect()).open(req, timeout=15) as result:
            if result.status != 200:
                raise ProviderError("Provider response not OK")
            raw = result.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise ValueError()
            value = json.loads(raw, parse_float=Decimal)
            if not isinstance(value, dict):
                raise ValueError()
            return value
    except HTTPError as exc:
        if path == "/initiate_payment" and exc.code in (401, 403, 422):
            raise CheckoutRejected("Checkout rejected") from None
        raise ProviderError("Provider response not OK") from None
    except (URLError, OSError, ValueError):
        raise ProviderError("Provider unavailable") from None


def minor(value):
    try:
        amount = Decimal(str(value)) * 100
        if not amount.is_finite() or not (0 <= amount <= 10**12) or amount != int(amount):
            raise ValueError()
        return int(amount)
    except (ArithmeticError, ValueError):
        raise ProviderError("Invalid payment amount") from None


def checkout_url(url):
    try:
        p = urlsplit(url)
        if (p.scheme != "https" or p.hostname not in {"codeepay.xyz", "payment.codeepay.xyz", "codeepay.ru"}
                or p.username or p.password or p.port not in (443, None)
                or not p.path.startswith(("/transfer/", "/payment/"))):
            raise ValueError()
        return p._replace(netloc="payment.codeepay.xyz").geturl() if p.hostname == "codeepay.xyz" else url
    except (TypeError, ValueError, AttributeError):
        raise ProviderError("Invalid checkout link") from None


def init():
    with db._connect() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS sbp_orders (
            id TEXT PRIMARY KEY, proof TEXT NOT NULL, user_id INTEGER NOT NULL,
            plan_key TEXT NOT NULL, amount INTEGER NOT NULL, created REAL NOT NULL,
            state TEXT NOT NULL, provider_id TEXT UNIQUE, url TEXT, charge TEXT UNIQUE,
            next_check REAL NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS sbp_due ON sbp_orders(state, next_check);
        CREATE TABLE IF NOT EXISTS sbp_notices (
            order_id TEXT NOT NULL, chat_id INTEGER NOT NULL, text TEXT NOT NULL,
            next_attempt REAL NOT NULL DEFAULT 0, delivered INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(order_id, chat_id)
        );
        """)


def _reserve(user_id, plan):
    now = time()
    with db._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("""SELECT * FROM sbp_orders
            WHERE user_id=? AND plan_key=? AND amount=? AND
              ((state='pending' AND created>?) OR (state='creating' AND created>?))
            ORDER BY created DESC LIMIT 1""",
            (user_id, plan.key, plan.price_rub, now-1800, now-600)).fetchone()
        if row:
            return dict(row), False
        key = secrets.token_hex(16)
        conn.execute("""INSERT INTO sbp_orders(id, proof, user_id, plan_key, amount, created, state)
            VALUES(?,?,?,?,?,?,'creating')""",
            (key, secrets.token_hex(24), user_id, plan.key, plan.price_rub, now))
        return dict(conn.execute("SELECT * FROM sbp_orders WHERE id=?", (key,)).fetchone()), True


async def create(user_id, plan):
    order, fresh = _reserve(user_id, plan)
    if not fresh:
        return order
    try:
        data = await asyncio.to_thread(_post, "/initiate_payment", {
            "method_slug": "sbp", "amount": order["amount"], "shop_name": "MED VPN",
            "description": f"MED VPN · {plan.label}",
            "metadata": {"medvpn_order": order["id"], "medvpn_proof": order["proof"]},
        })
        url = checkout_url(data.get("url"))
        provider_id = data.get("order_id")
        if (not isinstance(provider_id, str) or not 1 <= len(provider_id) <= 256
                or minor(data.get("amount")) != order["amount"] * 100):
            raise ProviderError("Invoice does not match")
    except CheckoutRejected:
        with db._connect() as conn:
            conn.execute("UPDATE sbp_orders SET state='rejected' WHERE id=?", (order["id"],))
        raise
    with db._connect() as conn:
        conn.execute("UPDATE sbp_orders SET state='pending', url=?, provider_id=? WHERE id=?",
                     (url, provider_id, order["id"]))
    return get(order["id"], user_id)


def get(order_id, user_id):
    with db._connect() as conn:
        row = conn.execute("SELECT * FROM sbp_orders WHERE id=? AND user_id=?",
                           (order_id, user_id)).fetchone()
        return dict(row) if row else None


async def verify(order):
    data = await asyncio.to_thread(_post, "/get_payment", {"order_id": order["provider_id"]})
    meta = data.get("payment_metadata")
    if (data.get("payment_order_id") != order["provider_id"]
            or data.get("payment_method") != "sbp" or not isinstance(meta, dict)
            or meta.get("medvpn_order") != order["id"] or meta.get("medvpn_proof") != order["proof"]
            or minor(data.get("payment_amount")) != order["amount"] * 100
            or data.get("payment_currency", "RUB") != "RUB"):
        raise ProviderError("Payment does not match invoice")
    status = data.get("payment_status")
    if type(data.get("payment_deposited")) is not bool or not isinstance(status, str):
        raise ProviderError("Invalid settlement status")
    if not data["payment_deposited"]:
        return None, status.lower() in {"failed","fail","error","rejected","cancelled","canceled","expired"}
    charge = data.get("payment_id")
    if (type(charge) not in (str,int) or not str(charge) or len(str(charge)) > 240
            or minor(data.get("payment_deposited_amount")) + minor(data.get("payment_commission_amount"))
            != order["amount"] * 100):
        raise ProviderError("Invalid settlement")
    return "codeepay:" + str(charge), False


def record_settlement(order, charge):
    with db._connect() as conn:
        conn.execute("UPDATE sbp_orders SET state='confirmed', charge=? WHERE id=? AND state='pending'",
                     (charge, order["id"]))


def queue_notices(order, client, admins):
    expiry = client.expires_at if client else None
    buyer = ("❤️ Оплата СБП подтверждена. Подписка MED VPN активна. "
             "Нажмите /connect, чтобы подключить устройство." if expiry else
             "Оплата СБП подтверждена. Чтобы проверить доступ, откройте /status.")
    admin = (f"♦️ Оплата СБП MED VPN\n{order['amount']} ₽ · тариф {order['plan_key']}\n"
             f"Покупатель {order['user_id']}\nСчёт {order['id']}\n"
             "Подписка обработана.")
    targets = {chat_id: admin for chat_id in admins}
    targets[order["user_id"]] = buyer if order["user_id"] not in targets else admin + "\n\n" + buyer
    with db._connect() as conn:
        for chat_id, text in targets.items():
            conn.execute("INSERT OR IGNORE INTO sbp_notices(order_id,chat_id,text) VALUES(?,?,?)",
                         (order["id"], chat_id, text))
        conn.execute("UPDATE sbp_orders SET state='applied' WHERE id=?", (order["id"],))


def reschedule(order, delay, final=False):
    with db._connect() as conn:
        conn.execute("UPDATE sbp_orders SET next_check=? WHERE id=?", (time()+delay, order["id"]))
        if final:
            conn.execute("UPDATE sbp_orders SET state='closed' WHERE id=? AND state='pending'",
                         (order["id"],))


def due():
    with db._connect() as conn:
        return [dict(row) for row in conn.execute("""SELECT * FROM sbp_orders
            WHERE state IN ('pending','confirmed') AND next_check<=?
            ORDER BY next_check LIMIT 20""", (time(),))]


async def send_notices(bot, keys):
    with db._connect() as conn:
        rows = list(conn.execute("""SELECT * FROM sbp_notices
            WHERE delivered=0 AND next_attempt<=? ORDER BY next_attempt LIMIT 25""", (time(),)))
    for row in rows:
        try:
            await bot.send_message(row["chat_id"], row["text"], reply_markup=keys)
        except Exception as exc:
            with db._connect() as conn:
                conn.execute("UPDATE sbp_notices SET next_attempt=? WHERE order_id=? AND chat_id=?",
                             (time()+300, row["order_id"], row["chat_id"]))
            log.warning("SBP notice queued for retry: %s", type(exc).__name__)
        else:
            with db._connect() as conn:
                conn.execute("UPDATE sbp_notices SET delivered=1 WHERE order_id=? AND chat_id=?",
                             (row["order_id"], row["chat_id"]))


def paid_orders(offset, limit):
    with db._connect() as conn:
        return [dict(row) for row in conn.execute(
            """SELECT o.user_id, u.telegram_name AS name, o.plan_key, o.amount, o.state,
                      p.received_at
               FROM sbp_orders AS o
               LEFT JOIN users AS u ON u.telegram_id = o.user_id
               LEFT JOIN payment_receipts AS p ON p.charge_id = o.charge
               WHERE o.state IN ('confirmed', 'applied')
               ORDER BY COALESCE(julianday(p.received_at), julianday(o.created, 'unixepoch')) DESC, o.id DESC
               LIMIT ? OFFSET ?""", (limit, offset)
        )]
