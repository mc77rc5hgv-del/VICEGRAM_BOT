"""Only renders non-secret session counts and safe account identifiers."""
from html import escape
from datetime import datetime,timedelta,timezone
from aiogram.types import InlineKeyboardButton as B,InlineKeyboardMarkup as K
import db
import node_monitor as monitor

def keys(rows):
    return K(inline_keyboard=rows)
def back():
    return [B(text="← Центр управления",callback_data="ops:home")]
def stamp(value):
    return datetime.fromisoformat(value).astimezone(timezone(timedelta(hours=3))).strftime("%H:%M:%S МСК")
def identities():
    with db._connect() as c:
        return {r["username"]:r["telegram_id"] for r in c.execute("SELECT username,telegram_id FROM clients")}
def identity(user):
    with db._connect() as c:
        row=c.execute("SELECT username FROM clients WHERE telegram_id=?",(user,)).fetchone()
    return row[0] if row else None

async def read():
    try:
        return await monitor.snapshots(),None
    except (ValueError,OSError,TypeError):
        return [],"⚠️ Реестр серверов некорректен или недоступен. Проверьте MED_VPN_NODES_FILE на VPS."

async def sessions(offset=0,node_id=None):
    results,error=await read()
    if error: return error,keys([back()])
    if node_id:
        results=[r for r in results if r.node.id==node_id]
        if not results: return "Сервер не найден.",keys([back()])
    mapping=identities(); users={}; unknown=0; lines=["📡 <b>Текущие VPN-сессии</b>"]
    for r in results:
        if r.state=="ok":
            for auth,count in r.online.items():
                target=mapping.get(auth)
                if target is None: unknown+=1
                else: users[target]=users.get(target,0)+count
        name=escape(r.node.label)
        if r.state=="ok":
            lines.append(f"🟢 {name} · сессий {sum(r.online.values())} · {stamp(r.observed_at)}")
        else:
            reason="API не настроен" if r.state in ("unconfigured","missing_secret") else "API недоступен"
            lines.append(f"⚪ {name} · {reason}")
    known=any(r.state=="ok" for r in results)
    partial=any(r.state!="ok" for r in results)
    if known:
        lines.insert(1,f"По доступным API: клиентов из БД {len(users)}, сессий {sum(sum(r.online.values()) for r in results)}.")
    else:
        lines.insert(1,"Нет данных о подключениях: ни один API не отвечает.")
    if partial: lines.insert(2,"⚠️ Неполные данные. Недоступные серверы не считаются пустыми.")
    if unknown: lines.append(f"Не сопоставленных с БД записей: {unknown}")
    items=sorted(users.items()); buttons=[]
    for user,count in items[offset:offset+8]:
        buttons.append([B(text=f"🟢 {user} · сессий {count}",callback_data=f"ops:session:{user}")])
    prefix="ops:network" if node_id is None else "ops:node:"+node_id
    nav=[]
    if offset: nav.append(B(text="← Назад",callback_data=f"{prefix}:{max(0,offset-8)}"))
    if offset+8<len(items): nav.append(B(text="Далее →",callback_data=f"{prefix}:{offset+8}"))
    if nav: buttons.append(nav)
    buttons.append([B(text="↻ Обновить снимок",callback_data=f"{prefix}:{offset}",style="primary")])
    buttons.append([B(text="🌐 Серверы",callback_data="ops:nodes:0")]); buttons.append(back())
    lines.append("Сессии — экземпляры клиента Hysteria, не число физических устройств. "
                 "Подключение не гарантирует доступность каждого сайта. Содержимое трафика не запрашивается.")
    return "\n\n".join(lines),keys(buttons)

async def user_session(user):
    results,error=await read()
    if error: return error,keys([back()])
    state,count,labels=monitor.connection_status(results,identity(user))
    if state=="online":
        status=f"🟢 Активных сессий: {count}\n"+escape(", ".join(labels))
    elif state=="offline":
        status="⚪ По текущему снимку всех настроенных серверов активных сессий нет."
    elif state=="no_identity":
        status="⚪ У клиента нет серверной учётной записи в БД."
    else:
        status="⚪ Недостаточно данных: API части серверов не настроен или недоступен."
    text=(f"📡 <b>Клиент {user}</b>\n\n{status}\n\n"
          "Снимок на момент запроса. Подписка и активная VPN-сессия — разные состояния. "
          "Количество сессий не равно числу физических устройств.")
    return text,keys([[B(text="↻ Обновить",callback_data=f"ops:session:{user}",style="primary")],
                     [B(text="← Карточка клиента",callback_data=f"ops:user:{user}")],back()])

async def nodes(offset=0):
    results,error=await read()
    if error: return error,keys([back()])
    lines=[f"🌐 <b>Серверы MED VPN · {len(results)}</b>"]; buttons=[]
    for r in results[offset:offset+6]:
        status="🟢 API отвечает" if r.state=="ok" else (
          "⚪ API не настроен" if r.state in ("unconfigured","missing_secret") else "🟠 API недоступен")
        lines.append(f"<b>{escape(r.node.label)}</b> · <code>{escape(r.node.id)}</code>\n"
                     f"{escape(r.node.endpoint)}\n{status} · {stamp(r.observed_at)}")
        buttons.append([B(text="📡 "+r.node.label,callback_data=f"ops:node:{r.node.id}:0")])
    nav=[]
    if offset: nav.append(B(text="← Назад",callback_data=f"ops:nodes:{max(0,offset-6)}"))
    if offset+6<len(results): nav.append(B(text="Далее →",callback_data=f"ops:nodes:{offset+6}"))
    if nav: buttons.append(nav)
    buttons.extend([[B(text="↻ Обновить",callback_data=f"ops:nodes:{offset}")],
                    [B(text="ℹ️ Подключение серверов",callback_data="ops:network_setup")],back()])
    lines.append("Это реестр наблюдения. Новые узлы не получают ключи пользователей автоматически. "
                 "Выдача и отзыв VPN-доступа пока работают с основным сервером.")
    return "\n\n".join(lines),keys(buttons)

def setup():
    command="systemd-run --unit=med-vpn-enable-stats --collect /opt/vicegram-bot-src/med-vpn/bot/venv/bin/python /opt/vicegram-bot-src/med-vpn/server/enable_stats.py"
    return ("⚙️ <b>Подключение API сессий</b>\n\n"
      "Для основного VPS выполните по SSH:\n<code>"+command+"</code>\n\n"
      "Скрипт сделает копию конфигурации, включит API на loopback и проверит его. "
      "Hysteria кратковременно перезапустится; текущие VPN-сессии могут переподключиться. "
      "Задача продолжится даже при обрыве SSH. "
      "Результат: journalctl -u med-vpn-enable-stats -n 15 --no-pager.\n\n"
      "Для дополнительных узлов задайте MED_VPN_NODES_FILE по инструкции med-vpn/LIVE_SESSIONS.md.",
      keys([[B(text="← Серверы",callback_data="ops:nodes:0")],back()]))
