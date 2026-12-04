import asyncio
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta,timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
os.environ.setdefault("BOT_TOKEN","123456:FAKE_TOKEN_FOR_OFFLINE_TESTS")
os.environ.setdefault("HYSTERIA_SERVER_ENDPOINT","127.0.0.1:443")
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"bot"))
import bot
import db

class PaymentTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.p=patch.object(db,"settings",SimpleNamespace(
            db_path=str(Path(self.temp.name)/"db"),referral_commission_rate=.1))
        self.p.start(); db.init_db()
        db.get_or_create_user(1,"user",2)
        db.create_client(1,"user","tg1","fake")

    def tearDown(self):
        self.p.stop(); self.temp.cleanup()

    def test_receipt_grants_and_referral_only_once(self):
        self.assertFalse(db.register_receipt("charge",1,"1m",150,"XTR"))
        self.assertTrue(db.apply_subscription(1,1,150,"XTR","charge"))
        expiry=db.get_active_client(1).expires_at
        self.assertTrue(db.register_receipt("charge",1,"1m",150,"XTR"))
        self.assertFalse(db.apply_subscription(1,1,150,"XTR","charge"))
        self.assertEqual(expiry,db.get_active_client(1).expires_at)
        self.assertEqual(len(db.purchase_history(1)),1)
        self.assertEqual(db.get_user(2).balance,15)
        with self.assertRaises(ValueError):
            db.register_receipt("charge",2,"1m",150,"XTR")

    def test_failed_purchase_rolls_back_expiry_receipt_and_commission(self):
        db.register_receipt("charge",1,"1m",150,"XTR")
        with db._connect() as conn:
            conn.execute("CREATE TRIGGER fail_purchase BEFORE INSERT ON purchases BEGIN SELECT RAISE(ABORT,'test'); END")
        with self.assertRaises(Exception):
            db.apply_subscription(1,1,150,"XTR","charge")
        self.assertIsNone(db.get_active_client(1).expires_at)
        self.assertFalse(db.receipt_applied("charge"))
        self.assertIsNone(db.get_user(2))

    def test_concurrent_distinct_purchases_do_not_lose_days(self):
        def grant(index):
            charge="charge"+str(index)
            db.register_receipt(charge,1,"1m",150,"XTR")
            db.apply_subscription(1,1,150,"XTR",charge)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(grant,range(2)))
        expiry=datetime.fromisoformat(db.get_active_client(1).expires_at)
        self.assertGreater(expiry,datetime.now(timezone.utc)+timedelta(days=59))
        self.assertEqual(len(db.purchase_history(1)),2)
        self.assertEqual(db.get_user(2).balance,30)

    def test_invalid_payments_do_not_change_balance(self):
        for amount,currency in [(-1,"RUB"),(float("inf"),"RUB"),(float("nan"),"RUB"),(1.5,"XTR"),(10,"BAD")]:
            with self.assertRaises(ValueError):
                db.record_purchase(1,amount,currency)
        self.assertEqual(db.purchase_history(1),[])

    def test_pending_receipt_can_be_retried_without_second_purchase(self):
        db.register_receipt("pending",1,"1m",150,"XTR")
        self.assertEqual(len(db.pending_receipts(1)),1)
        self.assertFalse(db.pending_receipts(2))
        db.apply_subscription(1,1,150,"XTR","pending")
        self.assertFalse(db.pending_receipts(1))
        self.assertFalse(db.apply_subscription(1,1,150,"XTR","pending"))
        self.assertEqual(len(db.purchase_history(1)),1)

class RevocationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.p=patch.object(bot,"_ACCESS_LOCK",asyncio.Lock()); self.p.start()
    async def asyncTearDown(self):
        self.p.stop()
    async def test_server_failure_does_not_revoke_database(self):
        client=SimpleNamespace(username="tg1")
        with patch.object(db,"get_active_client",return_value=client), \
             patch.object(bot.hysteria,"remove_user",side_effect=bot.hysteria.HysteriaError("failed")), \
             patch.object(db,"revoke_client") as revoke:
            with self.assertRaises(bot.hysteria.HysteriaError):
                await bot._revoke_access(1)
            revoke.assert_not_called()

    async def test_expiry_scan_rechecks_recent_renewal(self):
        client=SimpleNamespace(username="tg1",expires_at=(datetime.now(timezone.utc)+timedelta(days=1)).isoformat())
        with patch.object(db,"get_active_client",return_value=client), \
             patch.object(bot.hysteria,"remove_user") as remove:
            self.assertFalse(await bot._revoke_access(1,expired_only=True))
            remove.assert_not_called()

    async def test_replayed_charge_does_not_restore_revoked_access(self):
        with patch.object(db,"receipt_applied",return_value=True), \
             patch.object(db,"get_active_client",return_value=None), \
             patch.object(bot.hysteria,"add_user") as add:
            result=await bot._grant_subscription(None,1,None,None,"XTR",150,"charge")
            self.assertIsNone(result)
            add.assert_not_called()
