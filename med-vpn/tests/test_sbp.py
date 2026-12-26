import os
import sys
import tempfile
import unittest
from pathlib import Path
from contextlib import ExitStack
from unittest.mock import AsyncMock, patch

os.environ.setdefault("BOT_TOKEN", "123456:FAKE_TOKEN_FOR_OFFLINE_TESTS")
os.environ.setdefault("HYSTERIA_SERVER_ENDPOINT", "127.0.0.1:443")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bot"))

import bot
import db
import sbp
import plans


class SbpTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        resources = ExitStack()
        self.addCleanup(resources.close)
        temp = resources.enter_context(tempfile.TemporaryDirectory())
        config = type("Settings", (), {"db_path": str(Path(temp) / "db"),
                                       "referral_commission_rate": .1})()
        resources.enter_context(patch.object(db, "settings", config))
        resources.enter_context(patch.object(bot, "settings", type("Settings", (), {"admin_ids": {5}})()))
        db.init_db()
        sbp.init()
        db.get_or_create_user(42, None)
        db.create_client(42, None, "tg42", "fake")
        self.plan = plans.PLANS_BY_KEY["1m"]

    async def checkout(self):
        def response(path, payload):
            self.assertEqual(path, "/initiate_payment")
            self.assertEqual(payload["amount"], self.plan.price_rub)
            return {"amount": self.plan.price_rub, "order_id": "p1",
                    "url": "https://payment.codeepay.xyz/transfer/example"}
        with patch.object(sbp, "_post", side_effect=response) as post:
            order = await sbp.create(42, self.plan)
            self.assertEqual(order["id"], (await sbp.create(42, self.plan))["id"])
            self.assertEqual(post.call_count, 1)
        self.assertIsNone(sbp.get(order["id"], 43))
        return order

    def paid(self, order):
        return {"payment_order_id": "p1", "payment_method": "sbp", "payment_status": "success",
                "payment_id": "charge1", "payment_amount": self.plan.price_rub,
                "payment_deposited_amount": self.plan.price_rub - 5, "payment_commission_amount": 5,
                "payment_deposited": True, "payment_metadata":
                    {"medvpn_order": order["id"], "medvpn_proof": order["proof"]}}

    async def test_verified_payment_grants_once_and_notices_survive_retry(self):
        order = await self.checkout()
        api = type("API", (), {})()
        api.send_message = AsyncMock(side_effect=[OSError(), None])
        with patch.object(sbp, "_post", return_value=self.paid(order)):
            await bot._apply_sbp(api, order)
            expires = db.get_paid_client(42).expires_at
            await bot._apply_sbp(api, order)
        self.assertEqual(expires, db.get_paid_client(42).expires_at)
        self.assertEqual(len(db.purchase_history(42)), 1)
        await sbp.send_notices(api, None)
        with db._connect() as conn:
            self.assertEqual(conn.execute("SELECT SUM(delivered) FROM sbp_notices").fetchone()[0], 1)
            conn.execute("UPDATE sbp_notices SET next_attempt=0")
        api.send_message.side_effect = None
        await sbp.send_notices(api, None)
        self.assertEqual(api.send_message.await_count, 3)

    async def test_mismatch_and_unsettled_payment_never_grant_access(self):
        order = await self.checkout()
        for field, value in [("payment_amount", 1), ("payment_metadata", {}),
                             ("payment_order_id", "foreign"), ("payment_deposited", "true")]:
            data = self.paid(order)
            data[field] = value
            with patch.object(sbp, "_post", return_value=data), self.assertRaises(sbp.ProviderError):
                await bot._apply_sbp(None, order)
        data = self.paid(order)
        data["payment_deposited"] = False
        with patch.object(sbp, "_post", return_value=data):
            await bot._apply_sbp(None, order)
        self.assertIsNone(db.get_paid_client(42))


    async def test_admin_sbp_list_excludes_unpaid_and_shows_buyer(self):
        order = await self.checkout()
        text, _ = bot.operations.sbp_payments()
        self.assertIn("пока нет", text)
        with patch.object(sbp, "_post", return_value=self.paid(order)):
            await bot._apply_sbp(None, order)
        text, markup = bot.operations.sbp_payments()
        self.assertIn("149 ₽", text)
        self.assertIn("Подписка обработана", text)
        self.assertIn("ops:user:42", [b.callback_data for row in markup.inline_keyboard for b in row])
        self.assertNotIn(order["url"], text)
        self.assertNotIn(order["proof"], text)
