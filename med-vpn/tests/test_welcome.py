import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault("BOT_TOKEN", "123456:FAKE_TOKEN_FOR_OFFLINE_TESTS")
os.environ.setdefault("HYSTERIA_SERVER_ENDPOINT", "127.0.0.1:443")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bot"))
import bot
from aiogram.types import Chat, Message, PhotoSize, User


class WelcomePhotoTests(unittest.IsolatedAsyncioTestCase):
    async def test_admin_photo_caption_changes_start_for_this_bot_only(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(
            bot, "settings", SimpleNamespace(db_path=str(Path(folder) / "welcome.db"),
                                             admin_ids={7}, service_name="MED VPN")
        ), patch.object(bot.db, "get_paid_client", return_value=None):
            api = bot.Bot("123456:FAKE_TOKEN_FOR_OFFLINE_TESTS")
            photo = Message(
                message_id=1, date=datetime.now(timezone.utc), chat=Chat(id=7, type="private"),
                from_user=User(id=7, is_bot=False, first_name="Admin"), caption="/welcome",
                photo=[PhotoSize(file_id="large", file_unique_id="a", width=1280, height=960),
                       PhotoSize(file_id="small", file_unique_id="b", width=90, height=68)],
            ).as_(api)
            with patch.object(Message, "answer", new_callable=AsyncMock):
                await bot.router.propagate_event("message", photo, bot=api)
            self.assertIsNone(bot.branding.saved_photo(bot.settings.db_path, 654321))
            with patch.object(api, "send_photo", new_callable=AsyncMock) as send:
                await bot._send_welcome(api, 8, 8)
                self.assertEqual(send.await_args.args, (8, "large"))
                self.assertIn("reply_markup", send.await_args.kwargs)

    async def test_other_users_and_group_messages_cannot_change_photo(self):
        with patch.object(bot, "_is_admin", side_effect=lambda uid: uid == 7), patch.object(
            bot.branding, "save_photo"
        ) as save:
            for uid, kind in [(8, "private"), (7, "group")]:
                await bot.cmd_welcome(SimpleNamespace(
                    from_user=SimpleNamespace(id=uid), chat=SimpleNamespace(type=kind)
                ))
            save.assert_not_called()


    async def test_admin_can_set_independent_referral_photo(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(
            bot, "settings", SimpleNamespace(db_path=str(Path(folder) / "welcome.db"),
                                             admin_ids={7}, referral_commission_rate=.1,
                                             support_username="test")
        ):
            api = bot.Bot("123456:FAKE_TOKEN_FOR_OFFLINE_TESTS")
            bot.branding.save_photo(bot.settings.db_path, api.id, "existing-welcome")
            photo = Message(
                message_id=1, date=datetime.now(timezone.utc), chat=Chat(id=7, type="private"),
                from_user=User(id=7, is_bot=False, first_name="Admin"), caption="/referral_photo",
                photo=[PhotoSize(file_id="referral-banner", file_unique_id="r", width=1280, height=448)],
            ).as_(api)
            with patch.object(Message, "answer", new_callable=AsyncMock):
                await bot.router.propagate_event("message", photo, bot=api)
                regular = photo.model_copy(update={
                    "from_user": User(id=8, is_bot=False, first_name="User"),
                    "chat": Chat(id=8,type="private"),
                    "photo": [PhotoSize(file_id="other", file_unique_id="x", width=1280,height=448)],
                })
                await bot.router.propagate_event("message", regular, bot=api)
            self.assertEqual(bot.branding.saved_photo(bot.settings.db_path, api.id), "existing-welcome")
            with patch.object(api, "get_me", new_callable=AsyncMock, return_value=SimpleNamespace(username="test")), \
                 patch.object(api, "send_photo", new_callable=AsyncMock) as send, \
                 patch.object(bot.db, "referral_stats", return_value={"invited":1}), \
                 patch.object(bot.db, "paying_referrals", return_value=0), \
                 patch.object(bot.db, "referral_earnings", return_value={}):
                await bot._send_referral(api, 8, 8)
            self.assertEqual(send.await_args.args, (8,"referral-banner"))
            self.assertIn("10%", send.await_args.kwargs["caption"])
            self.assertIn("start=ref_8", send.await_args.kwargs["caption"])


    async def test_account_photo_appears_in_status_without_replacing_referral_photo(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(
            bot, "settings", SimpleNamespace(db_path=str(Path(folder) / "welcome.db"), admin_ids={7})
        ), patch.object(bot.db, "get_paid_client", return_value=None):
            api = bot.Bot("123456:FAKE_TOKEN_FOR_OFFLINE_TESTS")
            bot.branding.save_photo(bot.settings.db_path, api.id, "referrals", section="referral")
            photo = Message(
                message_id=1, date=datetime.now(timezone.utc), chat=Chat(id=7, type="private"),
                from_user=User(id=7, is_bot=False, first_name="Admin"), caption="/account_photo",
                photo=[PhotoSize(file_id="account-banner", file_unique_id="a", width=1280, height=448)],
            ).as_(api)
            with patch.object(Message, "answer", new_callable=AsyncMock):
                await bot.router.propagate_event("message", photo, bot=api)
            status = photo.model_copy(update={"caption": None, "photo": None, "text": "/status"})
            with patch.object(api, "send_photo", new_callable=AsyncMock) as send:
                await bot.router.propagate_event("message", status, bot=api)
            self.assertEqual(send.await_args.args, (7, "account-banner"))
            self.assertIn("Мой кабинет", send.await_args.kwargs["caption"])
            self.assertEqual(bot.branding.saved_photo(bot.settings.db_path, api.id, section="referral"), "referrals")
