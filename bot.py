import asyncio
import os
import logging
import time
from datetime import datetime
import aiosqlite
import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import (
    Message, CallbackQuery,
    InlineKeyboardMarkup, InlineKeyboardButton,
    ReplyKeyboardMarkup, KeyboardButton,
    LabeledPrice, PreCheckoutQuery,
)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
CRYPTO_PAY_TOKEN = os.getenv("CRYPTO_PAY_TOKEN", "").strip()
CRYPTO_PAY_API = "https://pay.crypt.bot/api"
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
DB_PATH = "shop.db"

STARS_PER_USD = float(os.getenv("STARS_PER_USD", "44"))
FALLBACK_TON_USD = float(os.getenv("FALLBACK_TON_USD", "0.73"))

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

FLAGS = {
    "США": "🇺🇸", "Филиппины": "🇵🇭", "Южная Африка": "🇿🇦", "Турция": "🇹🇷",
    "Чили": "🇨🇱", "Мексика": "🇲🇽", "Египет": "🇪🇬", "Бангладеш": "🇧🇩",
    "Нигерия": "🇳🇬", "Колумбия": "🇨🇴", "Вьетнам": "🇻🇳", "Канада": "🇨🇦",
    "Йемен": "🇾🇪", "Узбекистан": "🇺🇿", "Казахстан": "🇰🇿", "Украина": "🇺🇦",
    "Франция": "🇫🇷", "Германия": "🇩🇪", "Индия": "🇮🇳", "Великобритания": "🇬🇧",
    "Япония": "🇯🇵", "Китай": "🇨🇳", "Россия": "🇷🇺", "Беларусь": "🇧🇾",
    "Тест": "🧪",
}

_ton_cache = {"rate": FALLBACK_TON_USD, "ts": 0.0}


def fmt_num(val: float, digits: int = 4) -> str:
    s = f"{val:.{digits}f}".rstrip("0").rstrip(".")
    return s if s else "0"


def calc_ton(price_usd: float, ton_usd: float) -> float:
    if ton_usd <= 0:
        return 0.0
    return round(price_usd / ton_usd, 4)


def calc_stars(price_usd: float) -> int:
    return max(1, int(round(price_usd * STARS_PER_USD)))


def parse_account_data(data: str) -> dict:
    """Разбирает data: phone|password|session (новый формат) или просто строка (старый)."""
    parts = [p.strip() for p in data.split("|")]
    result = {"raw": data, "phone": "", "password": "", "session": ""}
    if len(parts) >= 2 and (parts[0].startswith("+") or parts[0][:1].isdigit()):
        result["phone"] = parts[0]
        result["password"] = parts[1] if len(parts) > 1 else ""
        result["session"] = parts[2] if len(parts) > 2 else ""
    return result


async def get_ton_usd_rate(force: bool = False) -> float:
    now = time.time()
    if not force and (now - _ton_cache["ts"] < 300) and _ton_cache["rate"] > 0:
        return _ton_cache["rate"]
    timeout = aiohttp.ClientTimeout(total=4)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        try:
            async with session.get("https://tonapi.io/v2/rates?tokens=ton&currencies=usd") as resp:
                if resp.status == 200:
                    data = await resp.json()
                    val = data.get("rates", {}).get("TON", {}).get("prices", {}).get("USD")
                    if val:
                        _ton_cache["rate"] = float(val)
                        _ton_cache["ts"] = now
                        return _ton_cache["rate"]
        except Exception as e:
            logging.warning(f"tonapi error: {e}")
        try:
            async with session.get("https://api.coingecko.com/api/v3/simple/price?ids=the-open-network&vs_currencies=usd") as resp:
                if resp.status == 200:
                    data = await resp.json()
                    val = data.get("the-open-network", {}).get("usd")
                    if val:
                        _ton_cache["rate"] = float(val)
                        _ton_cache["ts"] = now
                        return _ton_cache["rate"]
        except Exception as e:
            logging.warning(f"coingecko error: {e}")
    return _ton_cache["rate"]


# ================== БАЗА (SQLite / Postgres) ==================
class DBWrapper:
    def __init__(self):
        self.use_pg = bool(DATABASE_URL)
        self.pool = None

    @staticmethod
    def _pg_sql(sql: str) -> str:
        sql = sql.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY")
        parts = sql.split("?")
        if len(parts) > 1:
            res = parts[0]
            for i, p in enumerate(parts[1:], 1):
                res += f"${i}" + p
            return res
        return sql

    async def init(self):
        if self.use_pg:
            import asyncpg
            dsn = DATABASE_URL
            ssl_arg = None
            if "sslmode=require" in dsn:
                dsn = dsn.replace("?sslmode=require", "").replace("&sslmode=require", "")
                ssl_arg = "require"
            self.pool = await asyncpg.create_pool(dsn=dsn, ssl=ssl_arg, min_size=1, max_size=5)
        await self.execute("""
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                country TEXT NOT NULL,
                flag TEXT DEFAULT '🏳️',
                price_usd DOUBLE PRECISION NOT NULL,
                data TEXT NOT NULL,
                sold INTEGER DEFAULT 0
            )
        """)
        await self.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                country TEXT,
                price_usd DOUBLE PRECISION,
                price_ton DOUBLE PRECISION,
                price_stars INTEGER,
                data TEXT,
                method TEXT,
                created_at TEXT
            )
        """)
        await self.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                max_usd DOUBLE PRECISION DEFAULT 0
            )
        """)
        await self.execute("""
            CREATE TABLE IF NOT EXISTS pending_ton (
                invoice_id TEXT PRIMARY KEY,
                user_id INTEGER,
                country TEXT,
                price_usd DOUBLE PRECISION,
                price_ton DOUBLE PRECISION,
                price_stars INTEGER
            )
        """)

    async def execute(self, sql: str, params=()):
        if self.use_pg:
            async with self.pool.acquire() as conn:
                await conn.execute(self._pg_sql(sql), *params)
        else:
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(sql, params)
                await db.commit()

    async def fetchone(self, sql: str, params=()):
        if self.use_pg:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow(self._pg_sql(sql), *params)
                return tuple(row) if row else None
        else:
            async with aiosqlite.connect(DB_PATH) as db:
                cur = await db.execute(sql, params)
                return await cur.fetchone()

    async def fetchall(self, sql: str, params=()):
        if self.use_pg:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch(self._pg_sql(sql), *params)
                return [tuple(r) for r in rows]
        else:
            async with aiosqlite.connect(DB_PATH) as db:
                cur = await db.execute(sql, params)
                return await cur.fetchall()


db = DBWrapper()


async def get_max_usd(user_id: int) -> float:
    row = await db.fetchone("SELECT max_usd FROM users WHERE user_id=?", (user_id,))
    return float(row[0]) if row and row[0] else 0.0


async def set_max_usd(user_id: int, val: float):
    row = await db.fetchone("SELECT user_id FROM users WHERE user_id=?", (user_id,))
    if row:
        await db.execute("UPDATE users SET max_usd=? WHERE user_id=?", (val, user_id))
    else:
        await db.execute("INSERT INTO users (user_id, max_usd) VALUES (?, ?)", (user_id, val))


async def add_account(country: str, price_usd: float, data: str):
    flag = FLAGS.get(country.strip(), "🏳️")
    await db.execute(
        "INSERT INTO accounts (country, flag, price_usd, data) VALUES (?, ?, ?, ?)",
        (country.strip(), flag, price_usd, data.strip())
    )


async def get_catalog(user_id: int):
    max_usd = await get_max_usd(user_id)
    sql = "SELECT country, flag, price_usd, COUNT(*) FROM accounts WHERE sold=0"
    params = []
    if max_usd > 0:
        sql += " AND price_usd<=?"
        params.append(max_usd)
    sql += " GROUP BY country, flag, price_usd ORDER BY price_usd ASC"
    return await db.fetchall(sql, tuple(params))


async def buy_account(country: str, price_usd: float, price_ton: float, price_stars: int, user_id: int, method: str):
    row = await db.fetchone(
        "SELECT id, data FROM accounts WHERE country=? AND price_usd=? AND sold=0 LIMIT 1",
        (country, price_usd)
    )
    if not row:
        return None, None
    acc_id, data = row
    await db.execute("UPDATE accounts SET sold=1 WHERE id=?", (acc_id,))
    await db.execute(
        "INSERT INTO orders (user_id, country, price_usd, price_ton, price_stars, data, method, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (user_id, country, price_usd, price_ton, price_stars, data, method, datetime.now().strftime("%d.%m.%Y %H:%M"))
    )
    last = await db.fetchone("SELECT id FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 1", (user_id,))
    order_id = last[0] if last else 0
    return data, order_id


async def create_crypto_invoice(amount_ton: float, description: str):
    if not CRYPTO_PAY_TOKEN:
        return None, None
    headers = {"Crypto-Pay-API-Token": CRYPTO_PAY_TOKEN}
    payload = {
        "currency_type": "crypto",
        "asset": "TON",
        "amount": str(amount_ton),
        "description": description,
        "expires_in": 3600,
    }
    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(f"{CRYPTO_PAY_API}/createInvoice", json=payload, headers=headers) as resp:
                data = await resp.json()
                if data.get("ok"):
                    res = data["result"]
                    return str(res["invoice_id"]), res["pay_url"]
                logging.error(f"CryptoPay createInvoice error: {data}")
                return None, None
    except Exception as e:
        logging.error(f"CryptoPay exception: {e}")
        return None, None


async def check_crypto_invoice(invoice_id: str) -> bool:
    if not CRYPTO_PAY_TOKEN:
        return False
    headers = {"Crypto-Pay-API-Token": CRYPTO_PAY_TOKEN}
    params = {"invoice_ids": str(invoice_id)}
    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(f"{CRYPTO_PAY_API}/getInvoices", params=params, headers=headers) as resp:
                data = await resp.json()
                if data.get("ok") and data["result"].get("items"):
                    return data["result"]["items"][0].get("status") == "paid"
                return False
    except Exception as e:
        logging.error(f"CryptoPay check exception: {e}")
        return False


def reply_menu(user_id: int):
    kb = [
        [KeyboardButton(text="🛒 Каталог"), KeyboardButton(text="📦 Мои заказы")],
        [KeyboardButton(text="👤 Профиль"), KeyboardButton(text="🔧 Фильтры")],
    ]
    if user_id == ADMIN_ID:
        kb.append([KeyboardButton(text="⚙️ Админка")])
    return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True)


def back_inline():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="◀️ Назад", callback_data="menu")]
    ])


def build_after_payment_message(country: str, data: str, order_id: int) -> tuple[str, InlineKeyboardMarkup]:
    parsed = parse_account_data(data)
    lines = [f"✅ <b>Оплата прошла!</b>\n", f"🌍 Страна: <b>{country}</b>"]
    is_structured = bool(parsed["phone"] or parsed["session"] or parsed["password"])
    if is_structured:
        if parsed["phone"]:
            lines.append(f"📱 Номер: <code>{parsed['phone']}</code>")
        if parsed["password"]:
            lines.append(f"🔐 2FA-пароль: <code>{parsed['password']}</code>")
        if parsed["session"]:
            lines.append(f"🍪 Session:\n<code>{parsed['session']}</code>")
    else:
        lines.append(f"🔑 Данные аккаунта:\n<code>{data}</code>")

    kb = []
    if is_structured and parsed["phone"] and not parsed["session"]:
        lines.append(
            "\n📝 <b>Как войти:</b>\n"
            "1. Открой Telegram → введи номер\n"
            "2. Введи 2FA-пароль (если был)\n"
            "3. Нажми «Запросить код» — он придёт админу\n"
            "4. Нажми кнопку ниже — админ пришлёт код сюда"
        )
        kb.append([InlineKeyboardButton(text="📲 Запросить код у админа", callback_data=f"reqcode:{order_id}")])
        kb.append([InlineKeyboardButton(text="📋 Скопировать номер", callback_data=f"copyphone:{order_id}")])
    elif is_structured and parsed["session"]:
        lines.append(
            "\n📝 <b>Как войти:</b>\n"
            "Импортируй session-строку в Telethon / Pyrogram / Telegram Desktop клиент и заходи без кода."
        )
        kb.append([InlineKeyboardButton(text="📋 Скопировать session", callback_data=f"copysession:{order_id}")])
    else:
        kb.append([InlineKeyboardButton(text="📋 Скопировать код", callback_data=f"copy:{order_id}")])

    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb)


@dp.message(Command("start"))
async def start(message: Message):
    await message.answer(
        "🏠 <b>Главное меню</b>\n\nВыбери действие:",
        reply_markup=reply_menu(message.from_user.id),
        parse_mode="HTML"
    )


@dp.callback_query(F.data == "menu")
async def menu_cb(call: CallbackQuery):
    await call.message.edit_text(
        "🏠 <b>Главное меню</b>\n\nВыбери действие на клавиатуре ниже 👇",
        reply_markup=back_inline(),
        parse_mode="HTML"
    )
    await call.answer()


async def send_catalog(target, user_id: int, edit=False):
    items = await get_catalog(user_id)
    ton_rate = await get_ton_usd_rate()
    if not items:
        text = "😔 Нет аккаунтов в наличии."
        if edit:
            await target.edit_text(text, reply_markup=back_inline())
        else:
            await target.answer(text, reply_markup=reply_menu(user_id))
        return
    first = items[0]
    first_usd = float(first[2])
    first_ton = calc_ton(first_usd, ton_rate)
    first_stars = calc_stars(first_usd)
    kb = [[InlineKeyboardButton(
        text=f"🔥 Самые дешёвые · {fmt_num(first_usd, 2)}$ / {first_stars}⭐ / {fmt_num(first_ton)} TON",
        callback_data=f"item:ANY:{first_usd}"
    )]]
    row = []
    for country, flag, p_usd, cnt in items:
        p_usd = float(p_usd)
        row.append(InlineKeyboardButton(
            text=f"{flag} {country} · {fmt_num(p_usd, 2)}$",
            callback_data=f"item:{country}:{p_usd}"
        ))
        if len(row) == 2:
            kb.append(row)
            row = []
    if row:
        kb.append(row)
    kb.append([InlineKeyboardButton(text="🔧 Фильтры", callback_data="filters")])
    kb.append([InlineKeyboardButton(text="◀️ Назад", callback_data="menu")])
    text = (
        "🛒 <b>Выбери страну:</b>\n"
        f"<i>Курс: 1 TON ≈ {fmt_num(ton_rate, 4)}$ · 1$ ≈ {int(STARS_PER_USD)}⭐</i>"
    )
    if edit:
        await target.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb), parse_mode="HTML")
    else:
        await target.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb), parse_mode="HTML")


@dp.message(F.text.in_(["🛒 Каталог", "🛒 Купить аккаунт"]))
async def catalog_msg(message: Message):
    await send_catalog(message, message.from_user.id)


@dp.callback_query(F.data == "catalog")
async def catalog_cb(call: CallbackQuery):
    await send_catalog(call.message, call.from_user.id, edit=True)
    await call.answer()


@dp.callback_query(F.data.startswith("item:"))
async def item_cb(call: CallbackQuery):
    _, country, usd_s = call.data.split(":")
    price_usd = float(usd_s)
    items = await get_catalog(call.from_user.id)
    stock = 1
    if country == "ANY":
        if not items:
            await call.answer("Нет в наличии", show_alert=True)
            return
        country = items[0][0]
        price_usd = float(items[0][2])
        stock = items[0][3]
    else:
        for c, f, p, cnt in items:
            if c == country and abs(float(p) - price_usd) < 1e-6:
                stock = cnt
                break
    ton_rate = await get_ton_usd_rate()
    price_ton = calc_ton(price_usd, ton_rate)
    price_stars = calc_stars(price_usd)
    kb = [
        [InlineKeyboardButton(text="⭐ Оплатить Stars", callback_data=f"pay_stars:{country}:{price_usd}")],
        [InlineKeyboardButton(text="💎 Оплатить TON", callback_data=f"pay_ton:{country}:{price_usd}")],
        [InlineKeyboardButton(text="◀️ Назад", callback_data="catalog")],
    ]
    await call.message.edit_text(
        f"🌍 {country}\n"
        f"Цена: {fmt_num(price_usd, 2)}$\n"
        f"≈ {fmt_num(price_ton, 4)} TON (курс 1 TON = {fmt_num(ton_rate, 4)}$)\n"
        f"≈ {price_stars}⭐\n"
        f"📦 В наличии: {stock} шт.\n\n"
        f"Выберите способ оплаты:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
        parse_mode="HTML"
    )
    await call.answer()


@dp.callback_query(F.data.startswith("pay_stars:"))
async def pay_stars(call: CallbackQuery):
    _, country, usd_s = call.data.split(":")
    price_usd = float(usd_s)
    ton_rate = await get_ton_usd_rate()
    price_ton = calc_ton(price_usd, ton_rate)
    price_stars = calc_stars(price_usd)
    await bot.send_invoice(
        chat_id=call.from_user.id,
        title=f"Аккаунт {country}",
        description=f"Цифровой товар: аккаунт {country}",
        payload=f"stars:{country}:{price_usd}:{price_ton}:{price_stars}",
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=f"Аккаунт {country}", amount=price_stars)],
    )
    await call.answer()


@dp.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery):
    await query.answer(ok=True)


@dp.message(F.successful_payment)
async def successful_payment(message: Message):
    parts = message.successful_payment.invoice_payload.split(":")
    _, country, usd_s, ton_s, stars_s = parts
    price_usd = float(usd_s)
    price_ton = float(ton_s)
    price_stars = int(stars_s)
    data, order_id = await buy_account(country, price_usd, price_ton, price_stars, message.from_user.id, "Stars")
    if data:
        text, kb = build_after_payment_message(country, data, order_id)
        await message.answer(text, reply_markup=kb, parse_mode="HTML")
        if ADMIN_ID:
            parsed = parse_account_data(data)
            await bot.send_message(
                ADMIN_ID,
                f"⭐ <b>Продажа Stars!</b>\n"
                f"🧾 Заказ #{order_id}\n"
                f"🌍 {country} — {price_stars}⭐ ({fmt_num(price_usd, 2)}$)\n"
                f"👤 Покупатель: @{message.from_user.username or 'нет'} ({message.from_user.id})\n"
                f"📱 Номер: <code>{parsed.get('phone') or '—'}</code>",
                parse_mode="HTML"
            )
    else:
        await message.answer("⚠️ Аккаунт закончился, напиши в поддержку.")


@dp.callback_query(F.data.startswith("pay_ton:"))
async def pay_ton(call: CallbackQuery):
    _, country, usd_s = call.data.split(":")
    price_usd = float(usd_s)
    ton_rate = await get_ton_usd_rate()
    price_ton = calc_ton(price_usd, ton_rate)
    price_stars = calc_stars(price_usd)
    if not CRYPTO_PAY_TOKEN:
        await call.answer("⚠️ Оплата TON не настроена (нет токена)", show_alert=True)
        return
    await call.message.edit_text("⏳ Создаю счёт для оплаты TON...")
    invoice_id, pay_url = await create_crypto_invoice(price_ton, f"Аккаунт {country} ({fmt_num(price_usd, 2)}$)")
    if not invoice_id or not pay_url:
        await call.message.edit_text(
            "❌ Не удалось создать счёт. Попробуй позже или оплати звёздами.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="◀️ Назад", callback_data=f"item:{country}:{price_usd}")]
            ])
        )
        return
    existing = await db.fetchone("SELECT invoice_id FROM pending_ton WHERE invoice_id=?", (invoice_id,))
    if existing:
        await db.execute(
            "UPDATE pending_ton SET user_id=?, country=?, price_usd=?, price_ton=?, price_stars=? WHERE invoice_id=?",
            (call.from_user.id, country, price_usd, price_ton, price_stars, invoice_id)
        )
    else:
        await db.execute(
            "INSERT INTO pending_ton (invoice_id, user_id, country, price_usd, price_ton, price_stars) VALUES (?, ?, ?, ?, ?, ?)",
            (invoice_id, call.from_user.id, country, price_usd, price_ton, price_stars)
        )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"💎 Оплатить {fmt_num(price_ton, 4)} TON", url=pay_url)],
        [InlineKeyboardButton(text="🔄 Проверить оплату", callback_data=f"ton_check:{invoice_id}")],
        [InlineKeyboardButton(text="◀️ Назад", callback_data=f"item:{country}:{price_usd}")],
    ])
    await call.message.edit_text(
        f"💎 <b>Оплата TON за {country}</b>\n\n"
        f"Цена: <b>{fmt_num(price_usd, 2)}$</b>\n"
        f"К оплате: <b>{fmt_num(price_ton, 4)} TON</b>\n"
        f"Курс: 1 TON = {fmt_num(ton_rate, 4)}$\n\n"
        f"1. Нажми «💎 Оплатить»\n"
        f"2. Вернись и нажми «🔄 Проверить оплату»",
        reply_markup=kb,
        parse_mode="HTML"
    )
    await call.answer()


@dp.callback_query(F.data.startswith("ton_check:"))
async def ton_check(call: CallbackQuery):
    invoice_id = call.data.split(":")[1]
    row = await db.fetchone(
        "SELECT user_id, country, price_usd, price_ton, price_stars FROM pending_ton WHERE invoice_id=?",
        (invoice_id,)
    )
    if not row:
        await call.answer("Счёт уже обработан или не найден.", show_alert=True)
        return
    user_id, country, price_usd, price_ton, price_stars = row
    if user_id != call.from_user.id:
        await call.answer("Это чужой счёт.", show_alert=True)
        return
    await call.answer("Проверяю оплату...")
    paid = await check_crypto_invoice(invoice_id)
    if not paid:
        await call.answer("⏳ Оплата ещё не поступила. Подожди 10–20 сек и нажми снова.", show_alert=True)
        return
    data, order_id = await buy_account(country, float(price_usd), float(price_ton), int(price_stars), user_id, "TON")
    await db.execute("DELETE FROM pending_ton WHERE invoice_id=?", (invoice_id,))
    if data:
        text, kb = build_after_payment_message(country, data, order_id)
        try:
            await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
        except Exception:
            await bot.send_message(user_id, text, reply_markup=kb, parse_mode="HTML")
        if ADMIN_ID:
            parsed = parse_account_data(data)
            await bot.send_message(
                ADMIN_ID,
                f"💎 <b>Продажа TON!</b>\n"
                f"🧾 Заказ #{order_id}\n"
                f"🌍 {country} — {fmt_num(float(price_ton), 4)} TON ({fmt_num(float(price_usd), 2)}$)\n"
                f"👤 Покупатель: @{call.from_user.username or 'нет'} ({call.from_user.id})\n"
                f"📱 Номер: <code>{parsed.get('phone') or '—'}</code>",
                parse_mode="HTML"
            )
    else:
        await call.message.edit_text("⚠️ Аккаунт закончился, напиши в поддержку.")


# ================== КНОПКИ «ЗАПРОСИТЬ КОД» И «СКОПИРОВАТЬ» ==================
@dp.callback_query(F.data.startswith("reqcode:"))
async def reqcode_cb(call: CallbackQuery):
    order_id = int(call.data.split(":")[1])
    row = await db.fetchone("SELECT country, data, user_id FROM orders WHERE id=? AND user_id=?", (order_id, call.from_user.id))
    if not row:
        await call.answer("Заказ не найден.", show_alert=True)
        return
    country, data, user_id = row
    parsed = parse_account_data(data)
    if ADMIN_ID:
        await bot.send_message(
            ADMIN_ID,
            f"📲 <b>Запрос кода!</b>\n\n"
            f"🧾 Заказ #{order_id}\n"
            f"👤 Покупатель: @{call.from_user.username or 'нет'} ({user_id})\n"
            f"🌍 {country}\n"
            f"📱 Номер: <code>{parsed.get('phone') or 'нет'}</code>\n\n"
            f"Отправь код командой:\n<code>/sendcode {order_id} КОД</code>",
            parse_mode="HTML"
        )
    await call.answer("✅ Запрос отправлен админу. Он пришлёт код сюда.", show_alert=True)


@dp.callback_query(F.data.startswith("copyphone:"))
async def copyphone_cb(call: CallbackQuery):
    order_id = int(call.data.split(":")[1])
    row = await db.fetchone("SELECT data FROM orders WHERE id=? AND user_id=?", (order_id, call.from_user.id))
    if not row:
        await call.answer("Заказ не найден.", show_alert=True)
        return
    parsed = parse_account_data(row[0])
    await call.message.answer(f"📱 <code>{parsed.get('phone') or '—'}</code>", parse_mode="HTML")
    await call.answer()


@dp.callback_query(F.data.startswith("copysession:"))
async def copysession_cb(call: CallbackQuery):
    order_id = int(call.data.split(":")[1])
    row = await db.fetchone("SELECT data FROM orders WHERE id=? AND user_id=?", (order_id, call.from_user.id))
    if not row:
        await call.answer("Заказ не найден.", show_alert=True)
        return
    parsed = parse_account_data(row[0])
    await call.message.answer(f"🍪 <code>{parsed.get('session') or '—'}</code>", parse_mode="HTML")
    await call.answer()


@dp.callback_query(F.data.startswith("copy:"))
async def copy_cb(call: CallbackQuery):
    order_id = int(call.data.split(":")[1])
    row = await db.fetchone("SELECT data, country FROM orders WHERE id=? AND user_id=?", (order_id, call.from_user.id))
    if not row:
        await call.answer("Заказ не найден.", show_alert=True)
        return
    data, country = row
    await call.message.answer(
        f"📋 <b>Код для входа ({country}):</b>\n<code>{data}</code>\n\n"
        f"<i>Нажми на код выше, чтобы скопировать.</i>",
        parse_mode="HTML"
    )
    await call.answer("Отправил код отдельным сообщением 👇")


async def show_orders(target, user_id: int, edit=False):
    rows = await db.fetchall(
        "SELECT id, country, price_usd, price_ton, price_stars, method, created_at FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 10",
        (user_id,)
    )
    if not rows:
        text = "📦 Заказов пока нет."
    else:
        text = "📦 <b>Твои заказы:</b>\n\n"
        for oid, country, p_usd, p_ton, p_stars, method, dt in rows:
            price_str = f"{p_stars}⭐" if method == "Stars" else f"{fmt_num(float(p_ton), 4)} TON"
            text += f"#{oid} • {country} — {fmt_num(float(p_usd), 2)}$ ({price_str}) {dt}\n"
    if edit:
        await target.edit_text(text, reply_markup=back_inline(), parse_mode="HTML")
    else:
        await target.answer(text, reply_markup=reply_menu(user_id), parse_mode="HTML")


@dp.message(F.text == "📦 Мои заказы")
async def orders_msg(message: Message):
    await show_orders(message, message.from_user.id)


@dp.callback_query(F.data == "my_orders")
async def orders_cb(call: CallbackQuery):
    await show_orders(call.message, call.from_user.id, edit=True)
    await call.answer()


@dp.message(F.text == "👤 Профиль")
async def profile_msg(message: Message):
    row = await db.fetchone("SELECT COUNT(*) FROM orders WHERE user_id=?", (message.from_user.id,))
    cnt = row[0] if row else 0
    await message.answer(
        f"👤 <b>Профиль</b>\n\n"
        f"ID: <code>{message.from_user.id}</code>\n"
        f"Юзер: @{message.from_user.username or 'нет'}\n"
        f"Заказов: <b>{cnt}</b>",
        reply_markup=reply_menu(message.from_user.id),
        parse_mode="HTML"
    )


async def show_filters(target, user_id: int, edit=False):
    max_usd = await get_max_usd(user_id)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="До 1$", callback_data="set_max:1")],
        [InlineKeyboardButton(text="До 5$", callback_data="set_max:5")],
        [InlineKeyboardButton(text="До 10$", callback_data="set_max:10")],
        [InlineKeyboardButton(text="Сбросить фильтр", callback_data="set_max:0")],
        [InlineKeyboardButton(text="◀️ К каталогу", callback_data="catalog")],
    ])
    text = f"🔧 <b>Фильтры</b>\n\nТекущий лимит: {'до ' + fmt_num(max_usd, 2) + '$' if max_usd else 'выключен'}"
    if edit:
        await target.edit_text(text, reply_markup=kb, parse_mode="HTML")
    else:
        await target.answer(text, reply_markup=kb, parse_mode="HTML")


@dp.message(F.text == "🔧 Фильтры")
async def filters_msg(message: Message):
    await show_filters(message, message.from_user.id)


@dp.callback_query(F.data == "filters")
async def filters_cb(call: CallbackQuery):
    await show_filters(call.message, call.from_user.id, edit=True)
    await call.answer()


@dp.callback_query(F.data.startswith("set_max:"))
async def set_max(call: CallbackQuery):
    val = float(call.data.split(":")[1])
    await set_max_usd(call.from_user.id, val)
    await call.answer(f"Фильтр: {'до ' + fmt_num(val, 2) + '$' if val else 'сброшен'}")
    await send_catalog(call.message, call.from_user.id, edit=True)


def admin_inline():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📦 Наличие (/list)", callback_data="adm_list"),
         InlineKeyboardButton(text="📊 Статистика", callback_data="adm_stats")],
        [InlineKeyboardButton(text="💱 Курс TON", callback_data="adm_rate")],
        [InlineKeyboardButton(text="◀️ Закрыть", callback_data="menu")],
    ])


@dp.message(F.text == "⚙️ Админка")
async def admin_menu_msg(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer(
        "⚙️ <b>Админ-панель</b>\n\n"
        "📥 <b>Добавить аккаунт:</b>\n"
        "<code>/add США 0.5 +79991112233|пароль2fa|session</code>\n"
        "<i>session можно оставить пустым, если продаёшь с кодом по SMS</i>\n\n"
        "Или старый формат:\n"
        "<code>/add США 0.5 login:pass:code</code>\n\n"
        "💲 Изменить цену: <code>/setprice США 1.0</code>\n"
        "🗑 Удалить страну: <code>/delcountry США</code>\n"
        "📩 Отправить код: <code>/sendcode ID_заказа 12345</code>",
        reply_markup=admin_inline(),
        parse_mode="HTML"
    )


@dp.callback_query(F.data == "adm_list")
async def adm_list_cb(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    await call.answer()
    await admin_list(call.message)


@dp.callback_query(F.data == "adm_stats")
async def adm_stats_cb(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    await call.answer()
    await admin_stats(call.message)


@dp.callback_query(F.data == "adm_rate")
async def adm_rate_cb(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    await call.answer()
    await admin_rate(call.message)


@dp.message(F.from_user.id == ADMIN_ID, Command("add"))
async def admin_add(message: Message):
    try:
        parts = message.text.split(maxsplit=3)
        if len(parts) < 4:
            raise ValueError("мало аргументов")
        _, country, usd_s, data = parts
        price_usd = float(usd_s.replace(",", "."))
        await add_account(country, price_usd, data)
        ton_rate = await get_ton_usd_rate()
        p_ton = calc_ton(price_usd, ton_rate)
        p_stars = calc_stars(price_usd)
        parsed = parse_account_data(data)
        fmt_hint = ""
        if parsed["phone"]:
            fmt_hint = f"\n📱 {parsed['phone']} · 🔐 {'есть' if parsed['password'] else 'нет'} · 🍪 {'есть' if parsed['session'] else 'нет'}"
        await message.answer(
            f"✅ Добавлен аккаунт: {country} за {fmt_num(price_usd, 2)} USDT\n"
            f"≈ {fmt_num(p_ton, 4)} TON / ≈ {p_stars}⭐{fmt_hint}"
        )
    except Exception as e:
        await message.answer(
            f"❌ Ошибка: {e}\n"
            f"Формат: <code>/add США 0.5 +79991112233|пароль2fa|session</code>",
            parse_mode="HTML"
        )


@dp.message(F.from_user.id == ADMIN_ID, Command("setprice"))
async def admin_setprice(message: Message):
    try:
        _, country, usd_s = message.text.split()
        price_usd = float(usd_s.replace(",", "."))
        await db.execute(
            "UPDATE accounts SET price_usd=? WHERE country=? AND sold=0",
            (price_usd, country.strip())
        )
        ton_rate = await get_ton_usd_rate()
        await message.answer(
            f"✅ Цена для {country}: {fmt_num(price_usd, 2)}$ "
            f"(≈ {fmt_num(calc_ton(price_usd, ton_rate), 4)} TON / ≈ {calc_stars(price_usd)}⭐)"
        )
    except Exception as e:
        await message.answer(f"❌ Ошибка: {e}\nФормат: /setprice США 1.0")


@dp.message(F.from_user.id == ADMIN_ID, Command("rate"))
async def admin_rate(message: Message):
    ton_rate = await get_ton_usd_rate(force=True)
    await message.answer(
        f"💱 <b>Текущий курс:</b>\n"
        f"1 TON = <b>{fmt_num(ton_rate, 4)}$</b>\n"
        f"1$ ≈ <b>{int(STARS_PER_USD)}⭐</b>\n\n"
        f"Пример: 0.5$ ≈ {fmt_num(calc_ton(0.5, ton_rate), 4)} TON / ≈ {calc_stars(0.5)}⭐",
        parse_mode="HTML"
    )


@dp.message(F.from_user.id == ADMIN_ID, Command("delcountry"))
async def admin_delcountry(message: Message):
    try:
        _, country = message.text.split(maxsplit=1)
        await db.execute("DELETE FROM accounts WHERE country=? AND sold=0", (country.strip(),))
        await message.answer(f"🗑 Аккаунты {country} удалены.")
    except Exception as e:
        await message.answer(f"❌ Ошибка: {e}\nФормат: /delcountry США")


@dp.message(F.from_user.id == ADMIN_ID, Command("list"))
async def admin_list(message: Message):
    rows = await db.fetchall(
        "SELECT country, price_usd, COUNT(*) FROM accounts WHERE sold=0 GROUP BY country, price_usd ORDER BY country"
    )
    if not rows:
        await message.answer("📦 Склад пуст.")
        return
    ton_rate = await get_ton_usd_rate()
    text = "📦 <b>Наличие на складе:</b>\n\n"
    for c, usd, cnt in rows:
        usd = float(usd)
        text += (
            f"{FLAGS.get(c, '🏳️')} {c} — {fmt_num(usd, 2)}$ "
            f"(≈ {fmt_num(calc_ton(usd, ton_rate), 4)} TON / ≈ {calc_stars(usd)}⭐) шт: {cnt}\n"
        )
    text += f"\n<i>Курс: 1 TON = {fmt_num(ton_rate, 4)}$</i>"
    await message.answer(text, parse_mode="HTML")


@dp.message(F.from_user.id == ADMIN_ID, Command("stats"))
async def admin_stats(message: Message):
    row1 = await db.fetchone("SELECT COUNT(*) FROM accounts WHERE sold=0")
    avail = row1[0] if row1 else 0
    row2 = await db.fetchone("SELECT COUNT(*) FROM accounts WHERE sold=1")
    sold = row2[0] if row2 else 0
    await message.answer(f"📊 В наличии: <b>{avail}</b>\nПродано: <b>{sold}</b>", parse_mode="HTML")


@dp.message(F.from_user.id == ADMIN_ID, Command("sendcode"))
async def admin_sendcode(message: Message):
    try:
        parts = message.text.split(maxsplit=2)
        if len(parts) < 3:
            raise ValueError("формат: /sendcode ID_заказа КОД")
        _, order_id_s, code = parts
        order_id = int(order_id_s)
        row = await db.fetchone("SELECT user_id, country FROM orders WHERE id=?", (order_id,))
        if not row:
            await message.answer("❌ Заказ не найден.")
            return
        user_id, country = row
        await bot.send_message(
            user_id,
            f"📩 <b>Код входа для {country}:</b>\n<code>{code}</code>\n\n"
            f"Введи его в Telegram. Если попросит 2FA — пароль был выше в сообщении.",
            parse_mode="HTML"
        )
        await message.answer(f"✅ Код отправлен пользователю {user_id} (заказ #{order_id})")
    except Exception as e:
        await message.answer(f"❌ Ошибка: {e}\nФормат: /sendcode 5 12345")


async def web_server():
    async def health(request):
        return web.Response(text="Bot is running")
    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()


async def main():
    await db.init()
    print("Бот запущен...", flush=True)
    print(f"DB mode: {'Postgres' if db.use_pg else 'SQLite'}", flush=True)
    print(f"CRYPTO_PAY_TOKEN set: {bool(CRYPTO_PAY_TOKEN)}", flush=True)
    asyncio.create_task(web_server())
    await dp.start_polling(bot)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
