"""One red primary action per screen. All navigation stays theme-native."""
from urllib.parse import quote

from aiogram.types import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup

import plans as plans_module
import ux


def button(label, action=None, *, accent=False, **kwargs):
    return InlineKeyboardButton(
        text=label, callback_data=action, style="danger" if accent else None, **kwargs
    )


def menu(*rows):
    return InlineKeyboardMarkup(inline_keyboard=list(rows))


def home():
    return [button("⌂  Главное меню", "main_menu")]


def main_menu(is_admin: bool, has_access: bool = False) -> InlineKeyboardMarkup:
    connect = button("⏻  Подключить VPN", "myconfig", accent=has_access)
    plans = button("Продлить подписку" if has_access else "Выбрать тариф  →",
                   "plans", accent=not has_access)
    rows = [[connect], [plans]] if has_access else [[plans], [connect]]
    rows.extend([
        [button("Мой кабинет", "status"), button("🎁  Бонусы", "referral")],
        [button("Помощь и поддержка", "support")],
    ])
    if is_admin:
        rows.append([button("♦️  Центр управления", "admin_menu")])
    return menu(*rows)


def connection_menu(uri: str) -> InlineKeyboardMarkup:
    rows = []
    if 1 <= len(uri) <= 256:
        rows.append([button("Скопировать ссылку", copy_text=CopyTextButton(text=uri), accent=True)])
    return menu(*rows,
        [button("Режим маршрутизации", "routing")],
        [button("Инструкция", "help"), button("Помощь", "support")],
        home())


def platforms_menu():
    devices = [button(label, "guide:" + key) for key, label in ux.PLATFORMS.items()]
    return menu(devices[:2], devices[2:], home())


def support_menu(url):
    return menu([button("Написать в поддержку  ↗", url=url, accent=True)],
                [button("Получить ссылку заново", "myconfig")], home())


def account_menu(active=True):
    rows = [[button("⏻  Подключить VPN", "myconfig", accent=True)],
            [button("Продлить подписку", "plans")]] if active else [
                [button("Выбрать тариф  →", "plans", accent=True)]]
    rows.append([button("Мои платежи", "purchase_history")])
    if active:
        rows += [[button("Режим маршрутизации", "routing")],
                 [button("Отозвать доступ", "revoke")]]
    else:
        rows.append([button("Вопрос об оплате", "support")])
    return menu(*rows, home())


def plans_menu():
    rows = []
    for p in plans_module.PLANS:
        saving = f"  ·  −{p.discount_percent}%" if p.discount_percent else ""
        rows.append([button(f"{p.label}  ·  {p.price_rub} ₽{saving}", f"plan:{p.key}")])
    return menu(*rows,
        [button("Условия", "subscription_info"), button("Мои платежи", "purchase_history")],
        [button("Вопрос об оплате", "support")], home())


def payment_method_menu(plan_key, *, sbp_available=False):
    plan = plans_module.PLANS_BY_KEY[plan_key]
    sbp = [[button(f"{plan.price_rub} ₽  ·  СБП", "pay_sbp:" + plan_key, accent=True)]] if sbp_available else []
    return menu(*sbp, [button(f"{plan.price_rub} ₽  ·  По реквизитам", "pay_rub:" + plan_key)],
                [button(f"⭐  {plan.price_stars}  ·  Telegram Stars", "pay_stars:" + plan_key)],
                [button("←  Другой срок", "plans")], home())


def support_link_menu(url, plan_key):
    return menu([button("Получить реквизиты  ↗", url=url, accent=True)],
                [button("Я оплатил(а)", "paid_notify:" + plan_key)],
                [button("←  Способ оплаты", "plan:" + plan_key)], home())


def admin_menu():
    return menu([button("Статистика", "admin_stats"), button("Клиенты", "admin_list:0")],
                [button("Сбросить бесплатный доступ", "admin_reset_free")],
                [button("←  Центр управления", "ops:home")], home())


def reset_free_confirm(count):
    return menu([button(f"⚠ Отключить у {count}", "admin_reset_free_confirm", accent=True)],
                [button("Отмена", "ops:tools")])


def revoke_confirm():
    return menu([button("⚠ Отозвать доступ", "revoke_confirm", accent=True)],
                [button("Отмена", "status")])


def list_pagination(offset, page_size, has_more):
    nav = []
    if offset > 0:
        nav.append(button("←  Назад", f"admin_list:{max(0, offset - page_size)}"))
    if has_more:
        nav.append(button("Далее  →", f"admin_list:{offset + page_size}"))
    rows = [nav] if nav else []
    return menu(*rows, [button("←  Центр управления", "admin_menu")])


def guide_menu(platform):
    downloads = [[button(label + "  ↗", url=url)]
                 for label, url in ux.HAPP_DOWNLOADS.get(platform, ())]
    return menu(*downloads,
                [button("Получить ссылку и QR  →", "config:" + platform, accent=True)],
                [button("←  Другое устройство", "help")], home())


def referral_menu(link, support_url):
    return menu(
        [button("Поделиться приглашением  ↗", url="https://t.me/share/url?url=" + quote(link, safe=""), accent=True)],
        [button("Скопировать ссылку", copy_text=CopyTextButton(text=link))],
        [button("Условия", "referral_rules"), button("Выплаты  ↗", url=support_url)],
        [button("↻  Обновить статистику", "referral")], home())


def routing_menu():
    return menu([button("Универсальный", "routing:universal")],
                [button("Всё через VPN", "routing:full")],
                [button("Сервис не открывается", "support")], home())
