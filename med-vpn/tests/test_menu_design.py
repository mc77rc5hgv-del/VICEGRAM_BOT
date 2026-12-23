import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault("BOT_TOKEN", "123456:FAKE_TOKEN_FOR_OFFLINE_TESTS")
os.environ.setdefault("HYSTERIA_SERVER_ENDPOINT", "127.0.0.1:443")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bot"))

import bot
import keyboards as kb
import ux


def callback(data, photo=None):
    msg = SimpleNamespace(
        chat=SimpleNamespace(id=42), text="", photo=[SimpleNamespace(file_id=photo)] if photo else [],
        answer=AsyncMock(), edit_caption=AsyncMock(), edit_media=AsyncMock(), edit_text=AsyncMock()
    )
    return SimpleNamespace(
        message=msg, data=data, answer=AsyncMock(), bot=SimpleNamespace(id=123, send_message=AsyncMock()),
        from_user=SimpleNamespace(id=42, username="test")
    )


class MenuTests(unittest.IsolatedAsyncioTestCase):
    def test_primary_action_matches_access(self):
        for paid, action in [(False, "plans"), (True, "myconfig")]:
            rows = kb.main_menu(False, paid).inline_keyboard
            self.assertEqual(rows[0][0].callback_data, action)
            self.assertEqual([b.callback_data for row in rows for b in row if b.style], [action])
            self.assertEqual(rows[0][0].style, "danger")
        self.assertIn("A &amp; B", ux.dashboard("A & B", None))

    async def test_photo_navigation_and_custom_cover(self):
        cb = callback("plans", "custom")
        with patch.dict(bot._menu_photos, {123: "menu"}), patch.object(
            bot.branding, "saved_photo", return_value="custom"
        ), patch.object(bot.db, "get_paid_client", return_value=None):
            await bot.cb_plans(cb)
            self.assertEqual(cb.message.edit_media.await_args.kwargs["media"].media, "menu")
            cb.message.photo[0].file_id = "menu"
            cb.data = "plan:3m"
            await bot.cb_plan_selected(cb)
            opts = cb.message.edit_caption.await_args.kwargs
            self.assertIn("90 дней", opts["caption"])
            self.assertEqual(opts["parse_mode"], "HTML")
            cb.data = "main_menu"
            await bot.cb_main_menu(cb)
            self.assertEqual(cb.message.edit_media.await_args.kwargs["media"].media, "custom")
            cb.message.answer.assert_not_awaited()

    async def test_subscription_and_routing_messages_remain_available(self):
        for link in ("https://example.org/s/token", "happ://routing/onadd/fixture"):
            cb = callback("support")
            cb.message.text = link
            await bot.cb_support(cb)
            cb.message.answer.assert_awaited_once()
            cb.message.edit_text.assert_not_awaited()

    async def test_payment_notification_needs_a_recipient(self):
        for admins, expected in [(set(), "Не удалось"), ({7}, "Заявка отправлена")]:
            cb = callback("paid_notify:1m")
            with patch.object(bot, "settings", SimpleNamespace(admin_ids=admins, support_username="test")):
                await bot.cb_paid_notify(cb)
            self.assertIn(expected, cb.message.edit_text.await_args.args[0])

    async def test_device_steps_keep_paid_gate_and_use_caption(self):
        for paid in (False, True):
            cb = callback("myconfig", "menu")
            with patch.dict(bot._menu_photos, {123: "menu"}), patch.object(
                bot.db, "get_paid_client", return_value=object() if paid else None
            ):
                await bot.cb_myconfig(cb)
            keys = cb.message.edit_caption.await_args.kwargs["reply_markup"]
            actions = [b.callback_data for row in keys.inline_keyboard for b in row]
            self.assertEqual("guide:android" in actions, paid)
            self.assertEqual("plan:1m" in actions, not paid)
            cb.bot.send_message.assert_not_awaited()
