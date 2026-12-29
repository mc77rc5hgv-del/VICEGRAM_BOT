"""Access status never claims to observe a device's VPN connection."""
from datetime import datetime, timezone, timedelta
from html import escape

PLATFORMS = {"android": "Android", "ios": "iPhone / iPad", "windows": "Windows", "macos": "macOS"}

# Official Happ download links, published in Happ-proxy/happ-desktop README.
HAPP_DOWNLOADS = {
    "android": (
        ("Google Play", "https://play.google.com/store/apps/details?id=com.happproxy"),
        ("Скачать APK", "https://github.com/Happ-proxy/happ-android/releases/latest/download/Happ.apk"),
    ),
    "ios": (
        ("App Store", "https://apps.apple.com/us/app/happ-proxy-utility/id6504287215"),
        ("App Store РФ — Happ Lite", "https://apps.apple.com/ru/app/happ-lite/id6799917773"),
    ),
    "windows": (
        ("Windows x64", "https://github.com/Happ-proxy/happ-desktop/releases/latest/download/setup-Happ.x64.exe"),
        ("Windows ARM64", "https://github.com/Happ-proxy/happ-desktop/releases/latest/download/setup-Happ.arm64.exe"),
        ("Happ с исправлениями Hysteria и TUN", "https://github.com/Happ-proxy/happ-desktop/releases/tag/4.9.6"),
    ),
    "macos": (
        ("Скачать для Mac", "https://github.com/Happ-proxy/happ-desktop/releases/latest/download/Happ.macOS.universal.dmg"),
    ),
}

def has_access(client, now=None):
    if client is None or not client.is_active:
        return False
    if not client.expires_at:
        return False
    try:
        expiry = datetime.fromisoformat(client.expires_at)
        return expiry.tzinfo is not None and expiry > (now or datetime.now(timezone.utc))
    except ValueError:
        return False

def heading(title):
    return f"♦️ <b>{escape(title)}</b>\n\n"


def expiry_label(client):
    return datetime.fromisoformat(client.expires_at).astimezone(
        timezone(timedelta(hours=3))
    ).strftime("%d.%m.%Y в %H:%M МСК")


def dashboard(service_name, client):
    title = heading(service_name)
    if has_access(client):
        return (title + "<b>Подписка активна</b>\n"
                f"До {expiry_label(client)}\n\n"
                "Чтобы добавить устройство, нажмите «Подключить VPN». "
                "Выбор сервера и включение VPN доступны в Happ.")
    return (title + "<b>Начните с выбора тарифа</b>\n"
            "После оплаты бот поможет установить Happ и пришлёт личную ссылку и QR-код.\n\n"
            "Уже оплатили? Откройте «Мой кабинет».")


def account(client, telegram_id):
    title = heading("Мой кабинет")
    status = (f"<b>Подписка активна</b>\nДо {expiry_label(client)}"
              if has_access(client) else "<b>Нет активной подписки</b>")
    return (title + f"<blockquote>{status}\nID для поддержки  ·  <code>{telegram_id}</code></blockquote>\n\n"
            + ("При продлении оставшиеся дни сохранятся. Проверить подключение можно в Happ."
               if has_access(client) else "Если вы уже оплатили тариф, проверьте историю платежей."))


def guide(platform):
    device = PLATFORMS.get(platform)
    if device is None:
        return None
    notes = {
        "android": "Если Google Play недоступен, скачайте APK.",
        "ios": "В российском App Store выберите Happ Lite.",
        "windows": "Для большинства ПК подойдёт x64. Для Windows на ARM выберите ARM64. "
                   "Если старая версия не подключается, обновите Happ. На странице исправлений доступна предварительная сборка.",
        "macos": "Один установщик для Mac с Intel и Apple Silicon.",
    }
    return (heading(f"{device}  ·  шаг 2 из 2")
            + "<b>Установите Happ</b>\n" + notes[platform] + "\n\n"
            "Нажмите «Получить ссылку и QR». Скопируйте ссылку. "
            "В Happ нажмите «+» и добавьте её из буфера обмена. "
            "Если код открыт на другом экране, можно отсканировать его.\n\n"
            "Выберите сервер и включите VPN. При первом запуске разрешите создание VPN-профиля.")
