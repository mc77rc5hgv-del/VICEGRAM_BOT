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
