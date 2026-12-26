"""Private admin screens and minimal event categories, without message contents."""
import logging
from html import escape
from datetime import datetime,timedelta,timezone
from aiogram import Router,F,BaseMiddleware
from aiogram.filters import Command
from aiogram.types import CallbackQuery,InlineKeyboardButton as B,InlineKeyboardMarkup as K
import db
import network_views
import sbp
from config import settings
router=Router(name="operations")
router.message.filter(F.chat.type=="private",F.from_user.id.in_(settings.admin_ids))
router.callback_query.filter(F.message.chat.type=="private",F.from_user.id.in_(settings.admin_ids))
EVENTS={"start":"Главное меню","plans":"Тарифы","connect":"Подключение","guide":"Установка",
 "config":"Запрос QR","support":"Помощь","referral":"Приглашения","routing":"Маршрутизация",
 "status":"Личный кабинет","message":"Сообщение","navigation":"Навигация","admin":"Администрирование"}
def init():
    with db._connect() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS bot_visitors (
         telegram_id INTEGER PRIMARY KEY,name TEXT,first_seen TEXT,last_seen TEXT,interactions INTEGER);
        CREATE TABLE IF NOT EXISTS bot_events (
         id INTEGER PRIMARY KEY AUTOINCREMENT,telegram_id INTEGER,kind TEXT,created_at TEXT);
        CREATE INDEX IF NOT EXISTS bot_events_time ON bot_events(created_at);
        """)
class Activity(BaseMiddleware):
    async def __call__(self,handler,event,data):
        message=event.message if isinstance(event,CallbackQuery) else event
        user=event.from_user
        if message and user and not user.is_bot and message.chat.type=="private":
            raw=((event.data or "").split(":",1)[0] if isinstance(event,CallbackQuery)
                 else ((event.text or "").split(maxsplit=1) or [""])[0].split("@",1)[0].lstrip("/"))
            raw={"main_menu":"start","subscribe":"plans","myconfig":"connect","help":"connect",
                 "getconfig":"connect","purchase_history":"status"}.get(raw,raw)
            kind="admin" if raw.startswith(("admin","ops")) else raw
            if kind not in EVENTS: kind="navigation" if isinstance(event,CallbackQuery) else "message"
            now=datetime.now(timezone.utc)
            try:
                with db._connect() as c:
                    c.execute("""INSERT INTO bot_visitors VALUES(?,?,?,?,1)
                     ON CONFLICT(telegram_id) DO UPDATE SET name=excluded.name,last_seen=excluded.last_seen,
                     interactions=bot_visitors.interactions+1""",(user.id,user.username,now.isoformat(),now.isoformat()))
                    c.execute("INSERT INTO bot_events(telegram_id,kind,created_at) VALUES(?,?,?)",
                              (user.id,kind,now.isoformat()))
                    c.execute("DELETE FROM bot_events WHERE created_at<?",((now-timedelta(days=90)).isoformat(),))
            except Exception:
                logging.getLogger(__name__).error("Activity write failed")
        return await handler(event,data)
QUERY="""
WITH ids AS (SELECT telegram_id FROM users UNION SELECT telegram_id FROM clients
 UNION SELECT telegram_id FROM bot_visitors), accounts AS (
 SELECT ids.telegram_id,COALESCE(v.name,u.telegram_name,c.telegram_name) name,
 COALESCE(u.joined_at,c.created_at,v.first_seen) first_seen,v.last_seen,
 COALESCE(v.interactions,0) interactions,c.expires_at,
 CASE WHEN c.revoked_at IS NOT NULL THEN 'revoked'
 WHEN julianday(c.expires_at)<=julianday('now') THEN 'expired'
 WHEN c.revoked_at IS NULL AND julianday(c.expires_at)>julianday('now')
 AND (substr(c.expires_at,-1)='Z' OR substr(c.expires_at,-6,1) IN ('+','-'))
 AND EXISTS(SELECT 1 FROM purchases p WHERE p.telegram_id=ids.telegram_id AND amount>0)
 THEN 'paid' ELSE 'visitor' END access
 FROM ids LEFT JOIN users u USING(telegram_id) LEFT JOIN clients c USING(telegram_id)
 LEFT JOIN bot_visitors v USING(telegram_id))
"""
FILTERS={"all":("Все","1=1"),"paid":("Оплаченные","access='paid'"),
 "visitor":("Без подписки","access='visitor'"),"expired":("Завершённые","access IN ('expired','revoked')"),
 "recent":("Заходили за 24 ч","julianday(last_seen)>=julianday('now','-1 day')")}
STATUS={"paid":"✓ Оплачено","visitor":"○ Без подписки","expired":"◷ Срок истёк","revoked":"× Доступ отозван"}
def markup(rows):
    return K(inline_keyboard=rows)
def back():
    return [B(text="← Центр управления",callback_data="ops:home")]
def home():
    with db._connect() as c:
        counts={r["access"]:r["n"] for r in c.execute(QUERY+"SELECT access,COUNT(*) n FROM accounts GROUP BY access")}
        active=c.execute(QUERY+"SELECT COUNT(*) FROM accounts WHERE "+FILTERS["recent"][1]).fetchone()[0]
        pending=c.execute("SELECT COUNT(*) FROM payment_receipts WHERE applied_at IS NULL").fetchone()[0]
        money=" · ".join(f"{r['n']:g} {escape(r['currency'])}" for r in c.execute(
          "SELECT currency,SUM(amount) n FROM purchases WHERE amount>0 GROUP BY currency")) or "Нет покупок"
    text = (
        "♦️ <b>MED VPN  /  Управление</b>\n\n"
        f"Всего: {sum(counts.values())}  ·  Заходили за 24 ч: {active}\n\n"
        f"<blockquote><b>Подписки</b>\n✓ Оплаченные: {counts.get('paid',0)}\n"
        f"○ Без подписки: {counts.get('visitor',0)}\n"
        f"× Истёкшие / отозванные: {counts.get('expired',0)+counts.get('revoked',0)}</blockquote>\n\n"
        f"<b>Покупки за всё время</b>\n{money}\n"
        f"Платежи к активации: <b>{pending}</b>\n\n"
        "<i>Посещения относятся к боту. Подключения смотрите в «VPN-сессии».</i>"
    )
    return text, markup([
        [B(text="Пользователи", callback_data="ops:users:all:0", style="danger"),
         B(text="Поиск", callback_data="ops:find")],
        [B(text="VPN-сессии", callback_data="ops:network:0"),
         B(text="Серверы", callback_data="ops:nodes:0")],
        [B(text=f"К активации  ·  {pending}", callback_data="ops:pending"),
         B(text="Журнал", callback_data="ops:events:0")],
        [B(text="Оплаты СБП · codeePay", callback_data="ops:sbp:0")],
        [B(text="Администрирование", callback_data="ops:tools")],
        [B(text="⌂  Главное меню", callback_data="main_menu")],
    ])


async def show_home(bot,chat_id):
    if chat_id not in settings.admin_ids: return
    text,keys=home()
    await bot.send_message(chat_id,text,parse_mode="HTML",reply_markup=keys)
def local_date(value):
    if not value:
        return "—"
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo:
            return dt.astimezone(timezone(timedelta(hours=3))).strftime("%d.%m.%Y %H:%M МСК")
    except ValueError:
        pass
    return escape(value)


def sbp_payments(offset=0):
    page_size = 8
    orders = sbp.paid_orders(offset, page_size + 1)
    lines = ["♦️ <b>Оплаты СБП · codeePay</b>"]
    rows = []
    for order in orders[:page_size]:
        user_id = order["user_id"]
        name = escape("@" + order["name"]) if order["name"] else f"ID {user_id}"
        status = "Подписка обработана" if order["state"] == "applied" else "Оплачено, ждёт активации"
        date = local_date(order["received_at"])
        lines.append(
            f"<b>{name}</b> · <code>{user_id}</code>\n"
            f"{order['amount']} ₽ · {escape(order['plan_key'])} · {status}\n"
            f"{date}"
        )
        rows.append([B(text=f"Клиент {user_id} · {order['amount']} ₽",
                       callback_data=f"ops:user:{user_id}")])
    if not orders:
        lines.append("Подтверждённых оплат на этой странице пока нет.")
    nav = []
    if offset:
        nav.append(B(text="← Назад", callback_data=f"ops:sbp:{max(0, offset - page_size)}"))
    if len(orders) > page_size:
        nav.append(B(text="Далее →", callback_data=f"ops:sbp:{offset + page_size}"))
    if nav:
        rows.append(nav)
    rows.extend([[B(text="↻ Обновить", callback_data=f"ops:sbp:{offset}", style="danger")], back()])
    return "\n\n".join(lines), markup(rows)


def card(user):
    with db._connect() as c:
        r=c.execute(QUERY+"SELECT * FROM accounts WHERE telegram_id=?",(user,)).fetchone()
    if not r: return "Пользователь не найден.",markup([back()])
    payments="\n".join(f"{escape(p['created_at'][:10])}: {p['amount']:g} {escape(p['currency'])}"
                       for p in db.purchase_history(user)) or "Нет покупок"
    text=(f"♦️ <b>{escape(r['name'] or str(user))}</b>\nID: <code>{user}</code>\n{STATUS[r['access']]}\n\n"
      f"Доступ до: {local_date(r['expires_at'])}\n"
      f"Первый визит: {local_date(r['first_seen'])}\n"
      f"Последнее действие: {local_date(r['last_seen'])}\n"
      f"Действий: {r['interactions']}\n\n<b>Последние покупки</b>\n{payments}\n\n"
      "Сообщения, пароли и посещённые сайты не сохраняются в журнале.")
    return text,markup([[B(text="VPN-сессии клиента",callback_data=f"ops:session:{user}",style="danger")],
      [B(text="← Пользователи",callback_data="ops:users:all:0")],back()])
@router.message(Command("admin_find"))
async def find(message):
    parts=(message.text or "").split(maxsplit=1)
    if len(parts)!=2:
        await message.answer("Использование: /admin_find <ID или @username>"); return
    raw=parts[1].lstrip("@")
    user=int(raw) if raw.isdigit() and len(raw)<=18 else db.find_by_username(raw)
    text,keys=card(user) if user else ("Пользователь не найден.",markup([back()]))
    await message.answer(text,parse_mode="HTML",reply_markup=keys)
@router.message(Command("admin"))
async def admin(message):
    await show_home(message.bot,message.chat.id)
@router.callback_query(F.data.startswith("ops:"))
async def callback(callback):
    if callback.from_user.id not in settings.admin_ids: return
    await callback.answer()
    p=callback.data.split(":")
    if len(p)==3 and p[1] in ("network","nodes") and p[2].isdigit():
        offset=min(int(p[2]),1000000)
        text,keys=await (network_views.sessions(offset) if p[1]=="network" else network_views.nodes(offset))
    elif len(p)==3 and p[1]=="session" and p[2].isdigit() and len(p[2])<=18:
        text,keys=await network_views.user_session(int(p[2]))
    elif len(p)==4 and p[1]=="node" and p[3].isdigit():
        text,keys=await network_views.sessions(min(int(p[3]),1000000),p[2])
    elif len(p)==2 and p[1]=="network_setup":
        text,keys=network_views.setup()
    elif p[1]=="users" and len(p)==4 and p[2] in FILTERS and p[3].isdigit():
        offset=min(int(p[3]),1000000)
        with db._connect() as c:
            rows=c.execute(QUERY+"SELECT * FROM accounts WHERE "+FILTERS[p[2]][1]+
                " ORDER BY COALESCE(last_seen,first_seen) DESC,telegram_id DESC LIMIT 9 OFFSET ?",(offset,)).fetchall()
        more=len(rows)>8; rows=rows[:8]
        text="♦️ <b>"+FILTERS[p[2]][0]+"</b>\nВыберите карточку пользователя."
        if not rows: text+="\nПользователей пока нет."
        buttons=[[B(text=STATUS[r["access"]].split()[0]+" "+(r["name"] or str(r["telegram_id"])),
                     callback_data=f"ops:user:{r['telegram_id']}")] for r in rows]
        nav=[]
        if offset: nav.append(B(text="← Назад",callback_data=f"ops:users:{p[2]}:{max(0,offset-8)}"))
        if more: nav.append(B(text="Далее →",callback_data=f"ops:users:{p[2]}:{offset+8}"))
        if nav: buttons.append(nav)
        filters = [B(text=("✓ " if key == p[2] else "") + label,
                     callback_data=f"ops:users:{key}:0", style="danger" if key == p[2] else None)
                   for key, (label, _) in FILTERS.items()]
        buttons[0:0] = [filters[:2], filters[2:4], filters[4:]]
        buttons.append(back()); keys=markup(buttons)
    elif p[1]=="user" and len(p)==3 and p[2].isdigit() and len(p[2])<=18:
        text,keys=card(int(p[2]))
    elif p[1]=="events" and len(p)==3 and p[2].isdigit():
        before=min(int(p[2]),9223372036854775807)
        with db._connect() as c:
            rows=c.execute("SELECT * FROM bot_events WHERE (?=0 OR id<?) ORDER BY id DESC LIMIT 11",(before,before)).fetchall()
        more=len(rows)>10; rows=rows[:10]
        text="♦️ <b>Журнал  ·  90 дней</b>\n\n"+"\n\n".join(
          f"{local_date(r['created_at'])} · {r['telegram_id']}\n{EVENTS[r['kind']]}" for r in rows)
        if not rows: text += "Пока нет событий."
        buttons=[[B(text="↻  Обновить", callback_data="ops:events:0", style="danger")]]
        if more: buttons.append([B(text="Ранее →",callback_data=f"ops:events:{rows[-1]['id']}")])
        buttons.append(back()); keys=markup(buttons)
    elif len(p) == 3 and p[1] == "sbp" and p[2].isascii() and p[2].isdigit():
        text, keys = sbp_payments(min(int(p[2]), 1000000))
    elif p[1]=="pending":
        rows=db.pending_receipts()
        text="♦️ <b>Платежи ждут активации</b>\n\n"+"\n\n".join(
          f"Клиент {r['telegram_id']} · {r['amount']} {escape(r['currency'])} · {escape(r['plan_key'])}\n"
          f"<code>/admin_retry_payment {r['telegram_id']}</code>" for r in rows)
        if not rows: text+="Нет ожидающих платежей."
        keys=markup([back()])
    elif p[1]=="find":
        text="♦️ <b>Поиск</b>\n\nУкажите ID или имя в Telegram.\n\n<code>/admin_find 123456</code>\n<code>/admin_find @username</code>"
        keys=markup([back()])
    elif p[1]=="tools":
        text=("♦️ <b>Администрирование</b>\n\nФото с подписью /welcome — сменить приветствие\n/admin_grant ID тариф — выдать после оплаты\n"
          "/admin_revoke ID — отключить на сервере\n/admin_find ID — карточка клиента\n\n"
          "Для сохранённых оплат: /admin_retry_payment ID. Старые Stars без идентификатора требуют ручной сверки. "
          "Не записывайте покупку повторно для восстановления уже оплаченного доступа.")
        keys=markup([[B(text="Сброс бесплатных доступов",callback_data="admin_reset_free",style="danger")],back()])
    else:
        text,keys=home()
    from aiogram.exceptions import TelegramBadRequest
    try:
        if callback.message.photo: await callback.message.answer(text,parse_mode="HTML",reply_markup=keys)
        else: await callback.message.edit_text(text,parse_mode="HTML",reply_markup=keys)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower(): raise
