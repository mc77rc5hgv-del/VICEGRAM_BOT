import os,sys,tempfile,unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
os.environ.setdefault("BOT_TOKEN","123456:FAKE_TOKEN_FOR_OFFLINE_TESTS")
os.environ.setdefault("HYSTERIA_SERVER_ENDPOINT","127.0.0.1:443")
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"bot"))
import db,operations
from aiogram.types import Message,Chat,User
class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.p=patch.object(db,"settings",SimpleNamespace(db_path=str(Path(self.temp.name)/"db"),referral_commission_rate=.1))
        self.p.start(); db.init_db(); operations.init()
    def tearDown(self):
        self.p.stop(); self.temp.cleanup()
    def test_paid_expired_and_visitors_and_safe_card(self):
        db.get_or_create_user(1,"<name>")
        db.create_client(1,None,"tg1","SECRET")
        db.apply_subscription(1,1,149,"RUB")
        db.get_or_create_user(2,"visitor")
        db.create_client(3,None,"tg3","SECRET")
        db.apply_subscription(3,1,150,"XTR")
        with db._connect() as c:
            c.execute("UPDATE clients SET expires_at=? WHERE telegram_id=3",
                      ((datetime.now(timezone.utc)-timedelta(days=1)).isoformat(),))
        text,_=operations.home()
        self.assertIn("Оплаченные: 1",text)
        self.assertIn("Истёкшие / отозванные: 1",text)
        self.assertIn("Без подписки: 1",text)
        card,_=operations.card(1)
        self.assertIn("&lt;name&gt;",card)
        self.assertNotIn("SECRET",card)
    def test_migrations_can_repeat(self):
        operations.init(); db.init_db()
        text,_=operations.home()
        self.assertIn("Всего: 0",text)
class MiddlewareTests(unittest.IsolatedAsyncioTestCase):
    async def test_group_events_are_ignored_and_nonadmin_cannot_access_router(self):
        message=Message(message_id=1,date=datetime.now(timezone.utc),chat=Chat(id=-1,type="group"),
                        from_user=User(id=1,is_bot=False,first_name="T"),text="secret")
        with patch.object(db,"_connect") as connect:
            await operations.Activity()(AsyncMock(),message,{})
            connect.assert_not_called()
        allowed,_=await operations.router.message.check_root_filters(message)
        self.assertFalse(allowed)

class BrandingTests(unittest.TestCase):
    def test_header_is_usable_png(self):
        import io,branding
        from PIL import Image
        image=Image.open(io.BytesIO(branding.welcome_png()))
        self.assertEqual(image.size,(1200,420))
        self.assertEqual(image.format,"PNG")
        self.assertLess(len(branding.welcome_png()),500000)
