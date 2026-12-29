import asyncio
import logging
from time import time
from html import escape
from aiogram.exceptions import TelegramBadRequest
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BotCommandScopeDefault,
    BufferedInputFile,
    CallbackQuery,
    FSInputFile,
    InputMediaPhoto,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
)

import db
import subscriptions
import multinode
import operations
import branding
import sbp
import ux
import routing_profiles
import hysteria_backend as hysteria
import keyboards as kb
import plans
from config import settings
from qr import config_to_qr_png

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("med-vpn-bot")

router = Router()
# Account actions and credentials must stay in private chats.
router.message.filter(F.chat.type == "private")
router.callback_query.filter(F.message.chat.type == "private")

PAGE_SIZE = 30
_ACCESS_LOCK = asyncio.Lock()

USER_COMMANDS = [
    BotCommand(command="start", description="Главное меню"),
    BotCommand(command="connect", description="Подключить VPN"),
    BotCommand(command="routing", description="Режим маршрутизации"),
    BotCommand(command="subscribe", description="Тарифы и оплата"),
    BotCommand(command="myconfig", description="Прислать ссылку повторно"),
    BotCommand(command="status", description="Мой кабинет"),
    BotCommand(command="revoke", description="Отключить доступ"),
    BotCommand(command="referral", description="Бонусы за приглашения"),
    BotCommand(command="help", description="Помощь и поддержка"),
]

ADMIN_COMMANDS = USER_COMMANDS + [
    BotCommand(command="welcome", description="Заменить фото приветствия"),
    BotCommand(command="referral_photo", description="Заменить баннер раздела «Бонусы»"),
    BotCommand(command="account_photo", description="Заменить баннер личного кабинета"),
    BotCommand(command="admin",description="Центр управления"),
    BotCommand(command="admin_find",description="Найти клиента"),
    BotCommand(command="admin_retry_payment",description="Повторить активацию сохранённой оплаты"),
    BotCommand(command="admin_stats", description="Статистика (админ)"),
    BotCommand(command="admin_list", description="Список пользователей (админ)"),
    BotCommand(command="admin_revoke", description="Отключить пользователя по ID (админ)"),
    BotCommand(command="admin_grant", description="Выдать подписку по ID/username (админ)"),
    BotCommand(command="admin_reset_free", description="Сбросить бесплатный безлимитный доступ (админ)"),
    BotCommand(command="admin_purchase", description="Записать покупку и начислить рефералу (админ)"),
    BotCommand(command="admin_payout", description="Отметить выплату рефералу (админ)"),
]

PLANS_INTRO = (
    "♦️ <b>Тарифы MED VPN</b>\n\n"
    "Выберите срок. Один месяц — 30 дней. Скидка указана относительно оплаты по месяцам.\n\n"
    "Оплатить можно рублями или Telegram Stars. На следующем экране увидите обе цены."
)
REVOKE_TEXT = (
    "⛔ <b>Отозвать доступ?</b>\n\n"
    "Ссылка перестанет работать на всех устройствах. "
    "Чтобы просто выключить VPN, нажмите кнопку подключения в Happ."
)


def _is_admin(telegram_id: int) -> bool:
    return telegram_id in settings.admin_ids


def _fmt_dt(iso: str | None) -> str:
    if not iso:
        return "—"
    try:
        return datetime.fromisoformat(iso).strftime("%d.%m.%Y %H:%M UTC")
    except ValueError:
        return iso


async def _send_welcome(bot: Bot, chat_id: int, telegram_id: int) -> None:
    client = db.get_paid_client(telegram_id)
    options = dict(
        caption=ux.dashboard(settings.service_name, client), parse_mode="HTML",
        reply_markup=kb.main_menu(_is_admin(telegram_id), ux.has_access(client)),
    )
    photo = branding.saved_photo(settings.db_path, bot.id)
    if photo:
        try:
            await bot.send_photo(chat_id, photo, **options)
            return
        except TelegramBadRequest as exc:
            if "file" not in exc.message.lower() and "photo" not in exc.message.lower():
                raise
            log.warning("Telegram rejected the welcome photo, using the default")
    fallback = BufferedInputFile(branding.welcome_png(), filename="med-vpn-welcome.png")
    await bot.send_photo(chat_id, fallback, **options)


@router.message(Command("welcome"))
async def cmd_welcome(message: Message) -> None:
    if message.chat.type != "private" or not _is_admin(message.from_user.id):
        return
    source = message if message.photo else message.reply_to_message
    if not source or not source.photo or source.media_group_id:
        await message.answer(
            "Пришлите одно фото с подписью /welcome или ответьте на фото командой /welcome. "
            "Его увидят все, кто нажмёт «Старт»."
        )
        return
    photo = max(source.photo, key=lambda size: size.width * size.height)
    branding.save_photo(settings.db_path, message.bot.id, photo.file_id)
    await message.answer("Фото приветствия заменено. Проверьте его командой /start.")


@router.message(Command("referral_photo"))
async def cmd_referral_photo(message: Message) -> None:
    await _set_section_photo(message, "referral", "/referral_photo", "Бонусы", "/referral")


@router.message(Command("account_photo"))
async def cmd_account_photo(message: Message) -> None:
    await _set_section_photo(message, "account", "/account_photo", "Мой кабинет", "/status")


async def _set_section_photo(message, section, command, title, preview_command):
    if message.chat.type != "private" or not _is_admin(message.from_user.id):
        return
    source = message if message.photo else message.reply_to_message
    if not source or not source.photo or source.media_group_id:
        await message.answer(
            f"Пришлите один баннер с подписью {command} или ответьте этой командой на фото."
        )
        return
    photo = max(source.photo, key=lambda size: size.width * size.height)
    branding.save_photo(settings.db_path, message.bot.id, photo.file_id, section=section)
    await message.answer(f"Баннер «{title}» обновлён. Откройте {preview_command}, чтобы его увидеть.")


# Reuse Telegram's file ID across menu visits. /welcome remains independent.
_menu_photos: dict[int, str] = {}


async def _screen(callback: CallbackQuery, text: str, markup, parse_mode="HTML", *, home=False, photo_override=None) -> None:
    message = callback.message
    options = dict(parse_mode=parse_mode, reply_markup=markup)
    body = message.text or ""
    if any(marker in body for marker in ("hysteria2://", "happ://", "/s/")):
        # Never overwrite a subscription, direct link or routing profile.
        await message.answer(text, **options)
        return
    try:
        if not message.photo:
            await message.edit_text(text, **options)
        elif len(text.encode("utf-16-le")) > 2048:
            await message.answer(text, **options)
        else:
            bot_id = callback.bot.id
            custom = branding.saved_photo(settings.db_path, bot_id) if home else photo_override
            target = custom or _menu_photos.get(bot_id)
            if target == message.photo[-1].file_id:
                await message.edit_caption(caption=text, **options)
                return
            media = target or BufferedInputFile(branding.welcome_png(), filename="med-vpn.png")
            try:
                result = await message.edit_media(
                    media=InputMediaPhoto(media=media, caption=text, parse_mode=parse_mode),
                    reply_markup=markup,
                )
            except TelegramBadRequest as exc:
                if "message is not modified" in exc.message.lower():
                    return
                _menu_photos.pop(bot_id, None)
                await message.edit_caption(caption=text, **options)
                return
            if not custom and isinstance(result, Message) and result.photo:
                _menu_photos[bot_id] = result.photo[-1].file_id
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise


async def _page(bot, chat_id, text, markup, callback=None):
    if callback is not None:
        await _screen(callback, text, markup)
    else:
        await bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=markup)


async def _send_config(bot: Bot, chat_id: int, client: db.Client) -> None:
    current = db.get_paid_client(client.telegram_id)
    if current is None or chat_id != client.telegram_id:
        await bot.send_message(chat_id, "Для получения ссылки нужна оплаченная действующая подписка.",
                               reply_markup=kb.plans_menu())
        return
    client = current
    if subscriptions.base_url():
        await _send_subscription(bot,chat_id,client)
        return
    label = subscriptions.PRIMARY_TITLE
    uri = hysteria.build_hysteria_uri(client.username, client.password, label)
    await bot.send_message(
        chat_id,
        f"♦️ Ваша ссылка <b>{escape(settings.service_name)}</b> готова.\n\n"
        f"<code>{escape(uri)}</code>\n\n"
        "Откройте Happ → Добавить сервер → Из буфера обмена (или отсканируйте QR-код ниже).",
        parse_mode="HTML",
        reply_markup=kb.connection_menu(uri),
    )
    qr_png = config_to_qr_png(uri)
    await bot.send_photo(chat_id, BufferedInputFile(qr_png.read(), filename="med-vpn-qr.png"),
        caption="Личный QR-код для Happ. Не пересылайте его другим людям.")


async def _handle_myconfig(bot, chat_id, telegram_id, telegram_name, *, callback=None):
    if db.get_paid_client(telegram_id) is None:
        await _page(bot, chat_id, ux.heading("Подключить VPN") +
                    "Для получения ссылки нужна оплаченная подписка.\n\n"
                    "Выберите срок ниже. Если вы уже оплатили тариф, откройте «Мои платежи».",
                    kb.plans_menu(), callback)
        return
    await _page(bot, chat_id, ux.heading("Подключение  ·  шаг 1 из 2") +
                "<b>На каком устройстве нужен VPN?</b>\n"
                "Покажем, где скачать Happ, и подготовим ссылку и QR-код.",
                kb.platforms_menu(), callback)


async def _handle_status(bot, chat_id, telegram_id, *, callback=None):
    client = db.get_paid_client(telegram_id)
    await _section_page(bot, chat_id, ux.account(client, telegram_id),
                        kb.account_menu(ux.has_access(client)), callback, section="account")


async def _handle_revoke(bot,chat_id,telegram_id, *, callback=None):
    try:
        changed=await _revoke_access(telegram_id)
    except (hysteria.HysteriaError,OSError):
        await _page(bot, chat_id, "⚠️ Сервер не подтвердил отключение. Обратитесь в поддержку.",
                    kb.account_menu(), callback)
        return
    await _page(bot, chat_id, "Доступ отключён." if changed else "Активного доступа нет.",
                kb.main_menu(_is_admin(telegram_id)), callback)


async def _send_referral(bot, chat_id, telegram_id, *, callback=None):
    me = await bot.get_me()
    link = f"https://t.me/{me.username}?start=ref_{telegram_id}"
    invited = db.referral_stats(telegram_id)["invited"]
    paying = db.paying_referrals(telegram_id)
    earnings = db.referral_earnings(telegram_id)
    totals = "  ·  ".join(f"{value:.2f} {escape(currency)}" for currency, value in earnings.items())
    percent = settings.referral_commission_rate * 100
    text = (
        "🎁 <b>Бонусы за приглашения</b>\n\n"
        f"Получайте <b>{percent:g}%</b> с подтверждённых покупок друзей.\n\n"
        f"<blockquote>Приглашено  <b>{invited}</b>     Оплатили  <b>{paying}</b>\n"
        f"Начислено за всё время  <b>{totals or '0'}</b>\n"
        "<i>Сумма включает уже выплаченные бонусы.</i></blockquote>\n\n"
        f"Ваша ссылка для друзей\n<code>{escape(link)}</code>"
    )
    keys = kb.referral_menu(link, "https://t.me/" + settings.support_username.lstrip("@"))
    await _section_page(bot, chat_id, text, keys, callback, section="referral")


async def _section_page(bot, chat_id, text, keys, callback=None, *, section):
    banner = branding.saved_photo(settings.db_path, bot.id, section=section)
    if banner and len(text.encode("utf-16-le")) <= 2048:
        if callback is not None and callback.message.photo:
            await _screen(callback, text, keys, photo_override=banner)
            return
        try:
            await bot.send_photo(chat_id, banner, caption=text, parse_mode="HTML", reply_markup=keys)
            return
        except TelegramBadRequest as exc:
            if "file" not in exc.message.lower() and "photo" not in exc.message.lower():
                raise
            log.warning("Telegram rejected the %s photo", section)
    await _page(bot, chat_id, text, keys, callback)


async def _grant_subscription(bot,telegram_id,telegram_name,plan,currency,amount,charge_id=None):
    async with _ACCESS_LOCK:
        if charge_id and db.receipt_applied(charge_id):
            return db.get_active_client(telegram_id)
        client=db.get_active_client(telegram_id)
        if not client:
            username,password=hysteria.generate_credentials(telegram_id)
            await _backend_call(hysteria.add_user,username,password)
            db.create_client(telegram_id,telegram_name,username,password)
        db.apply_subscription(telegram_id,plan.months,amount,currency,charge_id)
        updated=db.get_active_client(telegram_id)
        assert updated is not None
        return updated

async def _backend_call(function,*args):
    task=asyncio.create_task(asyncio.to_thread(function,*args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Keep the access lock until the worker has finished changing server state.
        try:
            await task
        finally:
            raise

async def _revoke_access(telegram_id,expired_only=False,free_only=False):
    async with _ACCESS_LOCK:
        client=db.get_active_client(telegram_id)
        if client is None:
            return False
        if expired_only:
            try:
                expiry=datetime.fromisoformat(client.expires_at or "")
                if expiry.tzinfo is None or expiry>datetime.now(timezone.utc):
                    return False
            except ValueError:
                return False
        if free_only and client.expires_at is not None:
            return False
        await _backend_call(hysteria.remove_user,client.username)
        db.revoke_client(telegram_id)
        if multinode.enabled():
            try:
                await _backend_call(multinode.sync_once)
            except (multinode.SyncError, ValueError):
                log.error("Finland revocation sync pending; short lease will expire")
        return True


async def _send_admin_stats(bot,chat_id):
    await operations.show_home(bot,chat_id)


async def _send_admin_list(bot: Bot, chat_id: int, offset: int) -> None:
    clients = db.list_active_clients(limit=PAGE_SIZE + 1, offset=offset)
    has_more = len(clients) > PAGE_SIZE
    clients = clients[:PAGE_SIZE]
    if not clients:
        text = "Активных пользователей нет." if offset == 0 else "Больше пользователей нет."
    else:
        # Plain text on purpose: telegram_name is a user-controlled username and may contain
        # Markdown special characters (e.g. underscores), which would otherwise break parsing
        # and silently fail to send.
        lines = []
        for c in clients:
            sub = f", до {_fmt_dt(c.expires_at)}" if c.expires_at else ", бессрочно"
            lines.append(f"{c.telegram_id} @{c.telegram_name or '-'} — {_fmt_dt(c.created_at)}{sub}")
        text = f"👥 Пользователи ({offset + 1}-{offset + len(clients)})\n\n" + "\n".join(lines)
    await bot.send_message(chat_id, text, reply_markup=kb.list_pagination(offset, PAGE_SIZE, has_more))


# ---- Commands ----

@router.message(Command("start"))
async def cmd_start(message: Message, command: CommandObject) -> None:
    telegram_id = message.from_user.id
    referred_by = None
    if command.args and command.args.startswith("ref_"):
        try:
            candidate = int(command.args.removeprefix("ref_"))
            if candidate != telegram_id:
                referred_by = candidate
        except ValueError:
            pass
    db.get_or_create_user(telegram_id, message.from_user.username, referred_by)
    if command.args == "plans":
        await cmd_subscribe(message)
        return
    await _send_welcome(message.bot, message.chat.id, telegram_id)


@router.message(Command("referral"))
async def cmd_referral(message: Message) -> None:
    await _send_referral(message.bot, message.chat.id, message.from_user.id)


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(SUPPORT_TEXT, parse_mode="HTML", reply_markup=_support_menu())


@router.message(Command("subscribe"))
async def cmd_subscribe(message: Message) -> None:
    await message.answer(PLANS_INTRO, parse_mode="HTML", reply_markup=kb.plans_menu())


@router.message(Command("getconfig"))
async def cmd_getconfig(message: Message) -> None:
    await _handle_myconfig(message.bot, message.chat.id, message.from_user.id, message.from_user.username)


@router.message(Command("myconfig", "connect"))
async def cmd_myconfig(message: Message) -> None:
    await _handle_myconfig(message.bot, message.chat.id, message.from_user.id, message.from_user.username)


@router.message(Command("status"))
async def cmd_status(message: Message) -> None:
    await _handle_status(message.bot, message.chat.id, message.from_user.id)


@router.message(Command("revoke"))
async def cmd_revoke(message: Message) -> None:
    await message.answer(REVOKE_TEXT, parse_mode="HTML", reply_markup=kb.revoke_confirm())


@router.message(Command("admin_stats"))
async def cmd_admin_stats(message: Message) -> None:
    if not _is_admin(message.from_user.id):
        return
    await _send_admin_stats(message.bot, message.chat.id)


@router.message(Command("admin_list"))
async def cmd_admin_list(message: Message) -> None:
    if not _is_admin(message.from_user.id):
        return
    await _send_admin_list(message.bot, message.chat.id, offset=0)


@router.message(Command("admin_revoke"))
async def cmd_admin_revoke(message):
    if not _is_admin(message.from_user.id):
        return
    parts=(message.text or "").split()
    if len(parts)!=2 or not parts[1].isdigit():
        await message.answer("Использование: /admin_revoke <telegram_id>")
        return
    try:
        changed=await _revoke_access(int(parts[1]))
    except (hysteria.HysteriaError,OSError):
        await message.answer("⚠️ Сервер не подтвердил отключение; БД не отозвана.")
        return
    await message.answer("Доступ отозван." if changed else "Активного доступа нет.")


@router.message(Command("admin_grant"))
async def cmd_admin_grant(message: Message) -> None:
    if not _is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) != 3:
        await message.answer(
            "Использование: /admin_grant <@username или telegram_id> <тариф>\n"
            f"Тарифы: {', '.join(plans.PLANS_BY_KEY)}"
        )
        return
    target, plan_key = parts[1], parts[2]
    plan = plans.PLANS_BY_KEY.get(plan_key)
    if not plan:
        await message.answer(f"Неизвестный тариф. Доступные: {', '.join(plans.PLANS_BY_KEY)}")
        return

    raw = target.lstrip("@")
    if raw.isdigit():
        target_id = int(raw)
    else:
        found = db.find_by_username(raw)
        if not found:
            await message.answer("Пользователь не найден — он должен хотя бы раз запустить бота (/start).")
            return
        target_id = found

    try:
        client = await _grant_subscription(
            message.bot, target_id, None, plan, currency=settings.default_currency, amount=plan.price_rub
        )
    except hysteria.HysteriaError as exc:
        await message.answer(f"⚠️ Не удалось выдать доступ: {exc}")
        return

    await message.answer(f"Подписка «{plan.label}» выдана {target_id} до {_fmt_dt(client.expires_at)}.")
    try:
        await message.bot.send_message(
            target_id,
            f"❤️ <b>Подписка активна</b>\n{plan.label}  ·  до {ux.expiry_label(client)}",
            parse_mode="HTML",
        )
        await _handle_myconfig(message.bot, target_id, target_id, None)
    except Exception:
        log.exception("Failed to notify %s about granted subscription", target_id)


RESET_FREE_NOTICE = (
    f"👋 Спасибо, что пользовались {settings.service_name} бесплатно!\n\n"
    "Бесплатный безлимитный доступ отключён. Чтобы продолжить пользоваться VPN, оформите подписку:\n"
    "💳 /subscribe — от 149 ₽/мес\n\n"
    "Хотите пользоваться выгоднее? Приглашайте друзей и получайте 10% с их покупок:\n"
    "💰 /referral"
)


def _free_unlimited_excluding_admins() -> list[db.Client]:
    return [c for c in db.list_free_unlimited_clients() if c.telegram_id not in settings.admin_ids]


@router.message(Command("admin_reset_free"))
async def cmd_admin_reset_free(message: Message) -> None:
    if not _is_admin(message.from_user.id):
        return
    clients = _free_unlimited_excluding_admins()
    if not clients:
        await message.answer("Бесплатных безлимитных пользователей (кроме админов) нет.")
        return
    await message.answer(
        f"⚠️ Будет отключён бесплатный доступ у {len(clients)} пользователей (админы не затрагиваются), "
        "каждому придёт уведомление с приглашением оформить подписку.\n\nПродолжить?",
        reply_markup=kb.reset_free_confirm(len(clients)),
    )


@router.callback_query(F.data == "admin_reset_free")
async def cb_admin_reset_free(callback: CallbackQuery) -> None:
    await callback.answer()
    if not _is_admin(callback.from_user.id):
        return
    clients = _free_unlimited_excluding_admins()
    if not clients:
        await callback.message.answer(
            "Бесплатных безлимитных пользователей (кроме админов) нет.", reply_markup=kb.admin_menu()
        )
        return
    await callback.message.answer(
        f"⚠️ Будет отключён бесплатный доступ у {len(clients)} пользователей (админы не затрагиваются), "
        "каждому придёт уведомление с приглашением оформить подписку.\n\nПродолжить?",
        reply_markup=kb.reset_free_confirm(len(clients)),
    )


@router.callback_query(F.data == "admin_reset_free_confirm")
async def cb_admin_reset_free_confirm(callback: CallbackQuery) -> None:
    await callback.answer()
    if not _is_admin(callback.from_user.id):
        return
    clients = _free_unlimited_excluding_admins()
    reset_count = 0
    notify_failed = 0
    for client in clients:
        try:
            changed=await _revoke_access(client.telegram_id,free_only=True)
        except (hysteria.HysteriaError,OSError):
            log.error("Free access revocation pending for %s",client.telegram_id)
            continue
        if not changed:
            continue
        reset_count += 1
        try:
            await callback.bot.send_message(client.telegram_id, RESET_FREE_NOTICE)
        except Exception:
            notify_failed += 1
            log.exception("Failed to notify %s about free access reset", client.telegram_id)
    await callback.message.answer(
        f"Готово: отключено {reset_count} пользователей. Не удалось отправить уведомление: {notify_failed}.",
        reply_markup=kb.admin_menu(),
    )


@router.message(Command("admin_purchase"))
async def cmd_admin_purchase(message: Message) -> None:
    if not _is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) not in (3, 4) or not parts[1].isdigit():
        await message.answer("Использование: /admin_purchase <telegram_id> <сумма> [валюта]")
        return
    target_id = int(parts[1])
    try:
        amount = float(parts[2])
    except ValueError:
        await message.answer("Сумма должна быть числом.")
        return
    currency = parts[3] if len(parts) == 4 else settings.default_currency

    db.get_or_create_user(target_id, None)
    result = db.record_purchase(target_id, amount, currency)
    text = f"Записана покупка: {target_id} — {amount} {currency}."
    if result["referrer_id"]:
        text += f"\nНачислено рефереру {result['referrer_id']}: {result['commission']:.2f} {currency}"
    else:
        text += "\nБез реферала — начислять некому."
    await message.answer(text)


@router.message(Command("admin_payout"))
async def cmd_admin_payout(message: Message) -> None:
    if not _is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Использование: /admin_payout <telegram_id>")
        return
    target_id = int(parts[1])
    amount = db.payout_balance(target_id)
    await message.answer(
        f"Баланс пользователя {target_id} обнулён. К выплате было: {amount:.2f} {settings.default_currency}"
    )


# ---- Subscription / payment flow ----

@router.message(F.successful_payment)
async def on_successful_payment(message: Message) -> None:
    payment = message.successful_payment
    plan = _payment_plan(payment.invoice_payload, message.from_user.id,
                         payment.currency, payment.total_amount)
    if plan is None:
        log.warning("Payment does not match user/plan")
        await message.answer("Оплата требует проверки. Обратитесь в поддержку.")
        return
    telegram_id = message.from_user.id
    try:
        already_applied=db.register_receipt(payment.telegram_payment_charge_id,telegram_id,
                                            plan.key,payment.total_amount,payment.currency)
    except ValueError:
        await message.answer("Платёж требует проверки в поддержке.")
        return
    if already_applied:
        await message.answer("Этот платёж уже учтён. Дни и бонусы повторно не начислены.")
        return

    try:
        client = await _grant_subscription(
            message.bot,
            telegram_id,
            message.from_user.username,
            plan,
            currency="XTR",
            amount=message.successful_payment.total_amount,
            charge_id=payment.telegram_payment_charge_id,
        )
    except hysteria.HysteriaError as exc:
        log.exception("Failed to provision client after Stars payment for %s", telegram_id)
        await message.answer("⚠️ Платёж сохранён, но сервер пока не выдал доступ. Обратитесь в поддержку.")
        return

    if client is None:
        await message.answer("Платёж уже учтён; доступ был отозван. Обратитесь в поддержку.")
        return
    await message.answer(f"❤️ Оплата получена\nПодписка «{plan.label}» активна до {ux.expiry_label(client)}.")
    await _handle_myconfig(message.bot, message.chat.id, client.telegram_id, message.from_user.username)


# ---- Inline button callbacks ----

@router.callback_query(F.data == "main_menu")
async def cb_main_menu(callback: CallbackQuery) -> None:
    await callback.answer()
    client = db.get_paid_client(callback.from_user.id)
    await _screen(callback, ux.dashboard(settings.service_name, client),
        kb.main_menu(_is_admin(callback.from_user.id), ux.has_access(client)), home=True)


@router.callback_query(F.data == "help")
async def cb_help(callback: CallbackQuery) -> None:
    await callback.answer()
    await _handle_myconfig(callback.bot, callback.message.chat.id, callback.from_user.id,
                           callback.from_user.username, callback=callback)


@router.callback_query(F.data.startswith("guide:"))
async def cb_guide(callback: CallbackQuery) -> None:
    await callback.answer()
    if db.get_paid_client(callback.from_user.id) is None:
        await _handle_myconfig(callback.bot, callback.message.chat.id, callback.from_user.id, callback.from_user.username)
        return
    text = ux.guide(callback.data.split(":", 1)[1])
    if text is not None:
        await _screen(callback, text, kb.guide_menu(callback.data.split(":", 1)[1]))


@router.callback_query(F.data.startswith("config:"))
async def cb_final_config(callback: CallbackQuery) -> None:
    await callback.answer()
    if callback.data.split(":",1)[1] not in ux.PLATFORMS:
        return
    client = db.get_paid_client(callback.from_user.id)
    if client is None:
        await _handle_myconfig(callback.bot, callback.message.chat.id, callback.from_user.id, callback.from_user.username)
        return
    await _send_config(callback.bot, callback.message.chat.id, client)


SUPPORT_TEXT = (ux.heading("Помощь и поддержка") +
        "<b>Не получается подключиться?</b>\n"
        "Проверьте подписку в разделе «Мой кабинет», обновите Happ и попробуйте другой сервер. "
        "Если не помогло, переключитесь между Wi-Fi и мобильной сетью.\n\n"
        "<b>Вопрос об оплате?</b>\n"
        "Укажите свой ID из кабинета, сумму и дату платежа.\n\n"
        "Не отправляйте пароли, QR-код и личную ссылку.")


def _support_menu():
    return kb.support_menu("https://t.me/" + settings.support_username.lstrip("@"))


@router.callback_query(F.data == "support")
async def cb_support(callback: CallbackQuery) -> None:
    await callback.answer()
    await _screen(callback, SUPPORT_TEXT, _support_menu())


@router.callback_query(F.data == "subscription_info")
async def cb_subscription_info(callback: CallbackQuery) -> None:
    await callback.answer()
    await _screen(callback, ux.heading("Условия и продление") +
        "<b>Срок</b>  ·  30 дней за каждый месяц. Если подписка активна, "
        "дни добавятся к текущему сроку, а ссылка сохранится. "
        "Если срок истёк, отсчёт начнётся с активации.\n\n"
        "<b>Telegram Stars</b>  ·  автоматическая активация после подтверждения Telegram.\n\n"
        "<b>Рубли</b>  ·  менеджер проверит перевод и откроет доступ. "
        "Кнопка «Я оплатил(а)» отправляет заявку на проверку.",
        kb.menu([kb.button("←  Тарифы", "plans")], kb.home()))


@router.callback_query(F.data == "purchase_history")
async def cb_purchase_history(callback: CallbackQuery) -> None:
    await callback.answer()
    rows = db.purchase_history(callback.from_user.id)
    lines = [f"{escape(_fmt_dt(r['created_at']))}  ·  <b>{r['amount']:g} {escape(r['currency'])}</b>"
             for r in rows]
    await _screen(callback, ux.heading("Последние 5 платежей") +
        ("\n".join(lines) if lines else "Подтверждённых платежей пока нет."),
        kb.menu([kb.button("Мой кабинет", "status"), kb.button("Тарифы", "plans")],
                [kb.button("Вопрос об оплате", "support")], kb.home()))


@router.callback_query(F.data == "referral_rules")
async def cb_referral_rules(callback: CallbackQuery) -> None:
    await callback.answer()
    await _section_page(callback.bot, callback.message.chat.id, ux.heading("Как получить бонус") +
        "Отправьте другу приглашение. Важно, чтобы он впервые запустил бота по вашей ссылке.\n\n"
        f"После подтверждения покупки вам начислят <b>{settings.referral_commission_rate*100:g}%</b>. "
        "За один только переход бонусов нет. Для VPN нужна оплаченная подписка.\n\n"
        "Чтобы узнать доступную сумму и получить выплату, откройте «Бонусы» → «Выплаты».",
        kb.menu([kb.button("←  Бонусы", "referral")], kb.home()), callback, section="referral")


@router.callback_query(F.data == "plans")
async def cb_plans(callback: CallbackQuery) -> None:
    await callback.answer()
    await _screen(callback, PLANS_INTRO, kb.plans_menu())


@router.callback_query(F.data.startswith("plan:"))
async def cb_plan_selected(callback: CallbackQuery) -> None:
    await callback.answer()
    plan_key = callback.data.split(":", 1)[1]
    plan = plans.PLANS_BY_KEY.get(plan_key)
    if not plan:
        return
    saving = f"  ·  экономия {plan.discount_percent}%" if plan.discount_percent else ""
    await _screen(callback, ux.heading(f"{plan.label}  ·  {plan.months * 30} дней") +
        f"<blockquote><b>{plan.price_rub} ₽</b> за весь срок{saving}\n"
        f"Около {plan.price_per_month:.0f} ₽ за 30 дней.</blockquote>\n\n"
        "Выберите способ оплаты. Telegram Stars активируют подписку автоматически. "
        "Перевод в рублях проверит менеджер.", kb.payment_method_menu(plan_key, sbp_available=sbp.enabled()))



def _sbp_status(order):
    title = ux.heading("Оплата по СБП")
    keys = kb.menu([kb.button("Мой кабинет", "status")], kb.home())
    if order["state"] == "applied":
        return title + "Оплата подтверждена. Подписка обработана.", keys
    if order["state"] == "confirmed":
        return title + "Оплата подтверждена. Подписка активируется автоматически.", keys
    if order["state"] == "closed":
        return title + "Счёт закрыт. Если деньги списались, напишите в поддержку.", _support_menu()
    if not order["url"]:
        return title + "Ссылка пока недоступна. Если не появится, обратитесь в поддержку.", _support_menu()
    return title + (
        f"<b>{order['amount']} ₽</b>\n\nОткройте платёжную страницу и завершите перевод в банке. "
        "Бот проверит платёж автоматически и пришлёт уведомление."
    ), kb.menu([kb.button("Оплатить по СБП ↗", url=order["url"], accent=True)],
               [kb.button("Статус оплаты", "sbp_check:" + order["id"])],
               [kb.button("Помощь с оплатой", "support")], kb.home())


@router.callback_query(F.data.startswith("pay_sbp:"))
async def cb_pay_sbp(callback: CallbackQuery) -> None:
    await callback.answer()
    plan = plans.PLANS_BY_KEY.get(callback.data.split(":", 1)[1])
    if not plan:
        return
    if not sbp.enabled():
        await _screen(callback, ux.heading("Оплата по СБП") + "СБП временно недоступна.",
                      kb.payment_method_menu(plan.key))
        return
    user = callback.from_user
    db.get_or_create_user(user.id, user.username)
    try:
        order = await sbp.create(user.id, plan)
    except sbp.ProviderError:
        await _screen(callback, ux.heading("Оплата по СБП") +
                      "Не удалось получить ссылку. Проверьте раздел позже или напишите в поддержку.",
                      _support_menu())
        return
    text, keys = _sbp_status(order)
    await _screen(callback, text, keys)


async def _apply_sbp(bot, order):
    if order["state"] == "pending":
        charge, closed = await sbp.verify(order)
        if not charge:
            sbp.reschedule(order, 30 if order["created"] + 3600 > time() else 900, closed)
            return
        sbp.record_settlement(order, charge)
        order = sbp.get(order["id"], order["user_id"])
    if order["state"] != "confirmed":
        return
    plan = plans.PLANS_BY_KEY[order["plan_key"]]
    db.register_receipt(order["charge"], order["user_id"], plan.key, order["amount"], "RUB")
    client = await _grant_subscription(bot, order["user_id"], None, plan, "RUB", order["amount"], order["charge"])
    sbp.queue_notices(order, client, settings.admin_ids)


@router.callback_query(F.data.startswith("sbp_check:"))
async def cb_sbp_check(callback: CallbackQuery) -> None:
    await callback.answer()
    order = sbp.get(callback.data.split(":", 1)[1], callback.from_user.id)
    if order:
        text, keys = _sbp_status(order)
        await _screen(callback, text, keys)


async def _sbp_worker(bot):
    while True:
        try:
            if sbp.enabled():
                for order in sbp.due():
                    try:
                        await _apply_sbp(bot, order)
                    except Exception as exc:
                        sbp.reschedule(order, 60)
                        log.warning("SBP check will retry: %s", type(exc).__name__)
            await sbp.send_notices(bot, kb.menu([kb.button("Мой кабинет", "status")], kb.home()))
        except Exception as exc:
            log.warning("SBP worker will retry: %s", type(exc).__name__)
        await asyncio.sleep(sbp.CHECK_INTERVAL)


@router.callback_query(F.data.startswith("pay_rub:"))
async def cb_pay_rub(callback: CallbackQuery) -> None:
    await callback.answer()
    plan_key = callback.data.split(":", 1)[1]
    plan = plans.PLANS_BY_KEY.get(plan_key)
    if not plan:
        return
    text = (
        f"Здравствуйте! Хочу оформить подписку {settings.service_name} «{plan.label}» "
        f"за {plan.price_rub} ₽. Пришлите, пожалуйста, реквизиты для оплаты."
    )
    url = f"https://t.me/{settings.support_username.lstrip('@')}?text={quote(text)}"
    await _screen(callback, ux.heading("Оплата рублями") +
        f"<b>{plan.label}  ·  {plan.price_rub} ₽</b>\n\n"
        "Запросите реквизиты у менеджера и выполните перевод. "
        "Вернитесь сюда и нажмите «Я оплатил(а)», чтобы отправить заявку на проверку.",
        kb.support_link_menu(url, plan_key))


@router.callback_query(F.data.startswith("paid_notify:"))
async def cb_paid_notify(callback: CallbackQuery) -> None:
    await callback.answer()
    plan_key = callback.data.split(":", 1)[1]
    plan = plans.PLANS_BY_KEY.get(plan_key)
    if not plan:
        return
    user = callback.from_user
    uname = f"@{user.username}" if user.username else "(без username)"
    text = (
        "♦️ Заявка на оплату рублями\n\n"
        f"Пользователь: {uname} (id {user.id})\n"
        f"Тариф: {plan.label} — {plan.price_rub} ₽\n\n"
        f"Выдать: /admin_grant {user.id} {plan.key}"
    )
    delivered = False
    for admin_id in settings.admin_ids:
        try:
            await callback.bot.send_message(admin_id, text)
            delivered = True
        except Exception:
            log.exception("Failed to notify admin %s about payment claim", admin_id)
    if delivered:
        await _screen(callback, ux.heading("Заявка отправлена") +
                      "Менеджер проверит перевод. После активации подписка появится в кабинете.",
                      kb.menu([kb.button("Мой кабинет", "status", accent=True)], kb.home()))
    else:
        await _screen(callback, ux.heading("Не удалось отправить заявку") +
                      "Напишите в поддержку и укажите дату и сумму перевода. Не платите повторно.",
                      _support_menu())


@router.callback_query(F.data.startswith("pay_stars:"))
async def cb_pay_stars(callback: CallbackQuery) -> None:
    await callback.answer()
    plan_key = callback.data.split(":", 1)[1]
    plan = plans.PLANS_BY_KEY.get(plan_key)
    if not plan:
        return
    await callback.bot.send_invoice(
        chat_id=callback.message.chat.id,
        title=f"{settings.service_name} — {plan.label}",
        description=f"Подписка {settings.service_name} на {plan.label}.",
        payload=f"sub:{plan.key}:{callback.from_user.id}",
        currency="XTR",
        prices=[LabeledPrice(label=plan.label, amount=plan.price_stars)],
    )


def _payment_plan(payload: str, telegram_id: int, currency: str, amount: int):
    parts = payload.split(":")
    if len(parts) != 3 or parts[0] != "sub" or parts[2] != str(telegram_id):
        return None
    plan = plans.PLANS_BY_KEY.get(parts[1])
    return plan if plan and currency == "XTR" and amount == plan.price_stars else None


@router.pre_checkout_query()
async def on_pre_checkout(pre_checkout_query: PreCheckoutQuery) -> None:
    plan = _payment_plan(pre_checkout_query.invoice_payload, pre_checkout_query.from_user.id,
                         pre_checkout_query.currency, pre_checkout_query.total_amount)
    await pre_checkout_query.answer(ok=plan is not None,
        error_message="Откройте тарифы заново: платёж не соответствует подписке." if plan is None else None)


@router.callback_query(F.data == "getconfig")
async def cb_getconfig(callback: CallbackQuery) -> None:
    await callback.answer()
    await _handle_myconfig(callback.bot, callback.message.chat.id, callback.from_user.id,
                           callback.from_user.username, callback=callback)


@router.callback_query(F.data == "myconfig")
async def cb_myconfig(callback: CallbackQuery) -> None:
    await callback.answer()
    await _handle_myconfig(callback.bot, callback.message.chat.id, callback.from_user.id,
                           callback.from_user.username, callback=callback)


@router.callback_query(F.data == "status")
async def cb_status(callback: CallbackQuery) -> None:
    await callback.answer()
    await _handle_status(callback.bot, callback.message.chat.id, callback.from_user.id, callback=callback)


@router.callback_query(F.data == "revoke")
async def cb_revoke(callback: CallbackQuery) -> None:
    await callback.answer()
    await _screen(callback, REVOKE_TEXT, kb.revoke_confirm())


@router.callback_query(F.data == "revoke_confirm")
async def cb_revoke_confirm(callback: CallbackQuery) -> None:
    await callback.answer()
    await _handle_revoke(callback.bot, callback.message.chat.id, callback.from_user.id, callback=callback)


@router.callback_query(F.data == "referral")
async def cb_referral(callback: CallbackQuery) -> None:
    await callback.answer()
    await _send_referral(callback.bot, callback.message.chat.id, callback.from_user.id, callback=callback)


@router.callback_query(F.data == "admin_menu")
async def cb_admin_menu(callback: CallbackQuery) -> None:
    await callback.answer()
    if not _is_admin(callback.from_user.id):
        return
    await operations.show_home(callback.bot,callback.message.chat.id)


@router.callback_query(F.data == "admin_stats")
async def cb_admin_stats(callback: CallbackQuery) -> None:
    await callback.answer()
    if not _is_admin(callback.from_user.id):
        return
    await _send_admin_stats(callback.bot, callback.message.chat.id)


@router.callback_query(F.data.startswith("admin_list:"))
async def cb_admin_list(callback: CallbackQuery) -> None:
    await callback.answer()
    if not _is_admin(callback.from_user.id):
        return
    offset = int(callback.data.split(":", 1)[1])
    await _send_admin_list(callback.bot, callback.message.chat.id, offset)


async def _set_commands(bot: Bot) -> None:
    await bot.set_my_commands(USER_COMMANDS, scope=BotCommandScopeDefault())
    for admin_id in settings.admin_ids:
        try:
            await bot.set_my_commands(ADMIN_COMMANDS, scope=BotCommandScopeChat(chat_id=admin_id))
        except Exception:
            log.exception("Failed to set admin commands for %s", admin_id)


async def _expiry_sweep(bot):
    while True:
        try:
            for client in db.list_expired_clients():
                try:
                    changed=await _revoke_access(client.telegram_id,expired_only=True)
                except (hysteria.HysteriaError,OSError):
                    log.error("Expired access revocation pending for %s",client.telegram_id)
                    continue
                if changed:
                    try:
                        await bot.send_message(client.telegram_id,"⛔ Подписка истекла. Продление: /subscribe.")
                    except Exception:
                        log.warning("Expiry notice not delivered to %s",client.telegram_id)
        except Exception:
            log.error("Expiry sweep failed")
        await asyncio.sleep(60)


async def _edge_sync_loop():
    retry_delay = 5
    while True:
        try:
            await _backend_call(multinode.sync_once)
        except (multinode.SyncError, ValueError):
            log.warning("Finland access synchronization will retry in %ss", retry_delay)
            await asyncio.sleep(retry_delay)
            retry_delay = min(retry_delay * 2, 20)
        else:
            retry_delay = 5
            await asyncio.sleep(30)


async def main() -> None:
    db.init_db()
    operations.init()
    sbp.init()
    bot = Bot(token=settings.bot_token)
    dp = Dispatcher()
    dp.include_router(operations.router)
    dp.include_router(router)
    dp.message.outer_middleware(operations.Activity())
    dp.callback_query.outer_middleware(operations.Activity())
    await _set_commands(bot)
    asyncio.create_task(_expiry_sweep(bot))
    asyncio.create_task(_sbp_worker(bot))
    if multinode.enabled():
        asyncio.create_task(_edge_sync_loop())
    log.info("MED VPN bot starting")
    await dp.start_polling(bot)


ROUTING_TEXT = (
    "♦️ <b>Режим маршрутизации</b>\n\n"
    "<b>Универсальный</b>\n"
    "Домены .ru, .su, .рф и выбранные российские сервисы открываются напрямую. "
    "Они видят ваш обычный IP, а запросы DNS идут через Яндекс. Остальное — через VPN.\n\n"
    "<b>Всё через VPN</b>\n"
    "Без исключений для публичных сайтов. Локальная сеть остаётся доступной.\n\n"
    "Выберите профиль, импортируйте его в Happ и переподключитесь."
)


async def _routing_menu(bot, chat_id, telegram_id, *, callback=None):
    if chat_id != telegram_id or db.get_paid_client(telegram_id) is None:
        await _page(bot, chat_id, "Нужна оплаченная действующая подписка.",
                    kb.plans_menu(), callback)
        return
    await _page(bot, chat_id, ROUTING_TEXT, kb.routing_menu(), callback)


@router.message(Command("routing"))
async def cmd_routing(message: Message) -> None:
    await _routing_menu(message.bot, message.chat.id, message.from_user.id)


@router.callback_query(F.data == "routing")
async def cb_routing_menu(callback: CallbackQuery) -> None:
    await callback.answer()
    await _routing_menu(callback.bot, callback.message.chat.id, callback.from_user.id, callback=callback)


@router.callback_query(F.data.startswith("routing:"))
async def cb_routing_profile(callback: CallbackQuery) -> None:
    await callback.answer()
    mode = callback.data.split(":", 1)[1]
    if mode not in ("universal", "full"):
        return
    chat_id = callback.message.chat.id
    if chat_id != callback.from_user.id or db.get_paid_client(callback.from_user.id) is None:
        await callback.bot.send_message(chat_id, "Нужна оплаченная действующая подписка.",
                                        reply_markup=kb.plans_menu())
        return
    uri = routing_profiles.routing_uri(mode)
    title = "Универсальный режим" if mode == "universal" else "Всё через VPN"
    await callback.bot.send_message(
        chat_id, f"♦️ <b>{title}</b>  ·  Happ\n\n"
        "1. Скопируйте строку целиком.\n"
        "2. В Happ добавьте её из буфера обмена; подтвердите профиль маршрутизации.\n"
        "3. Проверьте, что маршрутизация включена и активен MED VPN Routing. "
        "Переподключите VPN.\n\n"
        f"<code>{escape(uri)}</code>\n\n"
        "Можно импортировать QR ниже или строку из TXT. "
        "Профиль заменяет предыдущий MED VPN Routing. Личный сервер добавляется отдельно.",
        parse_mode="HTML", reply_markup=kb.routing_menu())
    await callback.bot.send_document(chat_id,
        BufferedInputFile(uri.encode(), filename=f"med-vpn-{mode}.txt"),
        caption="Профиль маршрутизации Happ; не ссылка доступа к серверу.")
    qr_png = config_to_qr_png(uri)
    await callback.bot.send_photo(chat_id,
        BufferedInputFile(qr_png.read(), filename=f"med-vpn-{mode}-routing.png"),
        caption=f"{title}: импортируйте в Happ и проверьте активный профиль.")



@router.message(Command("admin_retry_payment"))
async def cmd_admin_retry_payment(message):
    if not _is_admin(message.from_user.id):
        return
    parts=(message.text or "").split()
    if len(parts)!=2 or not parts[1].isdigit() or len(parts[1])>18:
        await message.answer("Использование: /admin_retry_payment <telegram_id>")
        return
    rows=db.pending_receipts(int(parts[1]))
    if not rows:
        await message.answer("Нет сохранённых платежей, ожидающих активации.")
        return
    applied=0
    for row in rows:
        plan=plans.PLANS_BY_KEY.get(row["plan_key"])
        if plan is None:
            continue
        try:
            await _grant_subscription(message.bot,row["telegram_id"],None,plan,
                                      row["currency"],row["amount"],row["charge_id"])
        except (hysteria.HysteriaError,OSError,ValueError):
            await message.answer("Сервер пока не подтвердил активацию. Платёж сохранён для повторной попытки.")
            return
        applied+=1
    await message.answer(f"Обработано сохранённых платежей: {applied}. Повторная команда не начислит дни дважды.")



async def _send_subscription(bot,chat_id,client):
    if multinode.enabled():
        try:
            await _backend_call(multinode.ensure_synced)
        except (multinode.SyncError, ValueError):
            await bot.send_message(chat_id,"Серверы готовят ваш доступ. Оплата сохранена. Повторите получение ссылки чуть позже.")
            return
    # Rechecked by personal_url; revocation between onboarding and delivery is denied.
    try:
        url=subscriptions.personal_url(client.telegram_id)
    except ValueError:
        await bot.send_message(chat_id,"Подписка требует проверки. Обратитесь в поддержку.")
        return
    if not url: return
    await bot.send_message(chat_id,
        "<b>♦️ MED VPN  ·  Подписка Happ</b>\n\n"
        "Скопируйте ссылку. В Happ нажмите «+» → «Из буфера обмена». "
        "Откройте MED VPN и выберите сервер.\n\n"
        f"<code>{escape(url)}</code>\n\n"
        "Обновляйте подписку в Happ, чтобы увидеть новые серверы. "
        "<b>Не пересылайте ссылку и QR-код.</b>",
        parse_mode="HTML",reply_markup=kb.connection_menu(url))
    png=config_to_qr_png(url)
    await bot.send_photo(chat_id,BufferedInputFile(png.read(),filename="med-vpn-subscription.png"),
                         caption="MED VPN  ·  Отсканируйте в Happ с другого устройства.")


if __name__ == "__main__":
    asyncio.run(main())
