import asyncio
import os
import logging
import math
from datetime import datetime
import aiosqlite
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
DB_PATH = "shop.db"

# Сколько звёзд за 1$ (на скрине 0.5$ ≈ 22⭐ => 44⭐ за 1$)
STARS_PER_USD = float(os.getenv("STARS_PER_USD", "44"))
# Запасной курс TON, если API недоступно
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
}


def fmt_num(val: float, digits: int = 4) -> str:
    s = f"{val:.{digits}f}".rstrip("0").rstrip(".")
    return s if s else "0"


def calc_ton(price_usd: float, ton_usd: float) -> float:
    if ton_usd <= 0:
        return 0.0
    return round(price_usd / ton_usd, 4)


def calc_stars(price_usd: float) -> int:
    return max(1, int(round(price_usd * STARS_PER_USD)))


# ---------- ЖИВОЙ КУРС TON ----------
async def get_ton_usd_rate() -> float:
    urls = [
        "https://tonapi.io/v2/rates?tokens=ton&currencies=usd",
        "https://api.coingecko.com/api/v3/simple/price?ids=the-open-network&vs_currencies=usd",
    ]
    async with aiohttp.ClientSession() as session:
        # 1) tonapi.io
        try:
            async with session.get(urls[0], timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    val = data.get("rates", {}).get("TON", {}).get("prices", {}).get("USD")
                    if val:
                        return float(val)
        except Exception as e:
            logging.error(f"tonapi rate error: {e}")

        # 2) CoinGecko fallback
        try:
            async with session.get(urls[1], timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    val = data.get("the-open-network", {}).get("usd")
                    if val:
                        return float(val)
        except Exception as e:
            logging.error(f"coingecko rate error: {e}")

    return FALLBACK_TON_USD


# ---------- БАЗА ----------
async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                country TEXT NOT NULL,
                flag TEXT DEFAULT '🏳️',
                price_usd REAL NOT NULL,
                data TEXT NOT NULL,
                sold INTEGER DEFAULT 0
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                country TEXT,
                price_usd REAL,
                price_ton REAL,
                price_stars INTEGER,
                data TEXT,
                method TEXT,
                created_at TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                max_usd REAL DEFAULT 0
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS pending_ton (
                invoice_id TEXT PRIMARY KEY,
                user_id INTEGER,
                country TEXT,
                price_usd REAL,
                price_ton REAL,
                price_stars INTEGER
            )
        """)
        await db.commit()


async def get_max_usd(user_id: int) -> float:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT max_usd FROM users WHERE user_id=?", (user_id,))
        row = await cur.fetchone()
        return float(row[0]) if row and row[0] else 0.0


async def set_max_usd(user_id: int, val: float):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,))
        await db.execute("UPDATE users SET max_usd=? WHERE user_id=?", (val, user_id))
        await db.commit()


async def add_account(country: str, price_usd: float, data: str):
    flag = FLAGS.get(country.strip(), "🏳️")
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO accounts (country, flag, price_usd, data) VALUES (?, ?, ?, ?)",
            (country.strip(), flag, price_usd, data.strip())
        )
        await db.commit()


async def get_catalog(user_id: int):
    max_usd = await get_max_usd(user_id)
    sql = "SELECT country, flag, price_usd, COUNT(*) FROM accounts WHERE sold=0"
    params = []
    if max_usd > 0:
        sql += " AND price_usd<=?"
        params.append(max_usd)
    sql += " GROUP BY country, flag, price_usd ORDER BY price_usd ASC"
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(sql, params)
        return await cur.fetchall()


async def buy_account(country: str, price_usd: float, price_ton: float, price_stars: int, user_id: int, method: str):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT id, data FROM accounts WHERE country=? AND price_usd=? AND sold=0 LIMIT 1",
            (country, price_usd)
        )
        row = await cur.fetchone()
        if not row:
            return None
        acc_id, data = row
        await db.execute("UPDATE accounts SET sold=1 WHERE id=?", (acc_id,))
        await db.execute(
            "INSERT INTO orders (user_id, country, price_usd, price_ton, price_stars, data, method, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, country, price_usd, price_ton, price_stars, data, method, datetime.now().strftime("%d.%m.%Y %H:%M"))
        )
        await db.commit()
        return data


# ---------- CRYPTO PAY ----------
async def create_crypto_invoice(amount_ton: float, description: str):
    headers = {"Crypto-Pay-API-Token": CRYPTO_PAY_TOKEN}
    payload = {
        "currency_type": "crypto",
        "asset": "TON",
        "amount": str(amount_ton),
        "description": description,
        "expires_in": 3600,
    }
    try:
        async with aiohttp.ClientSession() as session:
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
    headers = {"Crypto-Pay-API-Token": CRYPTO_PAY_TOKEN}
    params = {"invoice_ids": str(invoice_id)}
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{CRYPTO_PAY_API}/getInvoices", params=params, headers=headers) as resp:
                data = await resp.json()
                if data.get("ok") and data["result"].get("items"):
                    return data["result"]["items"][0].get("status") == "paid"
                return False
    except Exception as e:
        logging.error(f"CryptoPay check exception: {e}")
        return False


# ---------- КЛАВИАТУРЫ ----------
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


# ---------- СТАРТ ----------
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
        "🏠 <b>Главное меню</b>\n\nВыбери действие:",
        reply_markup=back_inline(),
        parse_mode="HTML"
    )
    await call.answer()


# ---------- КАТАЛОГ ----------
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
    first_stars = calc_stars(first[2])
    first_ton = calc_ton(first[2], ton_rate)
    kb = [[InlineKeyboardButton(
        text=f"🔥 Самые дешёвые · {fmt_num(first[2], 2)}$ / {fmt_num(first_ton)} TON / {first_stars}⭐",
        callback_data=f"item:ANY:{first[2]}"
    )]]

    row = []
    for country, flag, p_usd, cnt in items:
        p_stars = calc_stars(p_usd)
        p_ton = calc_ton(p_usd, ton_rate)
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
        f"<i>Курс: 1 TON ≈ {fmt_num(ton_rate, 2)}$ · 1$ ≈ {int(STARS_PER_USD)}⭐</i>"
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


# ---------- КАРТОЧКА ТОВАРА ----------
@dp.callback_query(F.data.startswith("item:"))
async def item_cb(call: CallbackQuery):
    _, country, usd_s = call.data.split(":")
    price_usd = float(usd_s)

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
        f"≈ {fmt_num(price_ton, 4)} TON (курс 1 TON = {fmt_num(ton_rate, 2)}$)\n"
        f"≈ {price_stars}⭐\n\n"
        f"Выберите способ оплаты:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
        parse_mode="HTML"
    )
    await call.answer()


# ---------- ОПЛАТА STARS ----------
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

    data = await buy_account(country, price_usd, price_ton, price_stars, message.from_user.id, "Stars")
    if data:
        await message.answer(
            f"✅ Оплата прошла!\n\n"
            f"🌍 Страна: <b>{country}</b>\n"
            f"🔑 Данные: <code>{data}</code>",
            reply_markup=reply_menu(message.from_user.id),
            parse_mode="HTML"
        )
        if ADMIN_ID:
            await bot.send_message(ADMIN_ID, f"⭐ Продажа Stars: {country} за {price_stars}⭐ ({fmt_num(price_usd, 2)}$)")
    else:
        await message.answer("⚠️ Аккаунт закончился, напиши в поддержку.")


# ---------- ОПЛАТА TON ----------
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

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR REPLACE INTO pending_ton (invoice_id, user_id, country, price_usd, price_ton, price_stars) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (invoice_id, call.from_user.id, country, price_usd, price_ton, price_stars)
        )
        await db.commit()

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"💎 Оплатить {fmt_num(price_ton, 4)} TON", url=pay_url)],
        [InlineKeyboardButton(text="🔄 Проверить оплату", callback_data=f"ton_check:{invoice_id}")],
        [InlineKeyboardButton(text="◀️ Назад", callback_data=f"item:{country}:{price_usd}")],
    ])
    await call.message.edit_text(
        f"💎 <b>Оплата TON за {country}</b>\n\n"
        f"Цена: <b>{fmt_num(price_usd, 2)}$</b>\n"
        f"К оплате: <b>{fmt_num(price_ton, 4)} TON</b>\n"
        f"Курс: 1 TON = {fmt_num(ton_rate, 2)}$\n\n"
        f"1. Нажми «💎 Оплатить»\n"
        f"2. Вернись и нажми «🔄 Проверить оплату»",
        reply_markup=kb,
        parse_mode="HTML"
    )
    await call.answer()


@dp.callback_query(F.data.startswith("ton_check:"))
async def ton_check(call: CallbackQuery):
    invoice_id = call.data.split(":")[1]

    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT user_id, country, price_usd, price_ton, price_stars FROM pending_ton WHERE invoice_id=?",
            (invoice_id,)
        )
        row = await cur.fetchone()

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

    data = await buy_account(country, price_usd, price_ton, price_stars, user_id, "TON")
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM pending_ton WHERE invoice_id=?", (invoice_id,))
        await db.commit()

    if data:
        await call.message.edit_text(
            f"✅ Оплата TON прошла!\n\n"
            f"🌍 Страна: <b>{country}</b>\n"
            f"🔑 Данные: <code>{data}</code>",
            parse_mode="HTML"
        )
        if ADMIN_ID:
            await bot.send_message(ADMIN_ID, f"💎 Продажа TON: {country} за {fmt_num(price_ton, 4)} TON ({fmt_num(price_usd, 2)}$)")
    else:
        await call.message.edit_text("⚠️ Аккаунт закончился, напиши в поддержку.")


# ---------- ЗАКАЗЫ / ПРОФИЛЬ / ФИЛЬТРЫ ----------
async def show_orders(target, user_id: int, edit=False):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT country, price_usd, price_ton, price_stars, data, method, created_at FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 10",
            (user_id,)
        )
        rows = await cur.fetchall()
    if not rows:
        text = "📦 Заказов пока нет."
    else:
        text = "📦 <b>Твои заказы:</b>\n\n"
        for country, p_usd, p_ton, p_stars, data, method, dt in rows:
            price_str = f"{p_stars}⭐" if method == "Stars" else f"{fmt_num(p_ton, 4)} TON"
            text += f"• {country} — {fmt_num(p_usd, 2)}$ ({price_str}) {dt}\n<code>{data}</code>\n\n"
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
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT COUNT(*) FROM orders WHERE user_id=?", (message.from_user.id,))
        cnt = (await cur.fetchone())[0]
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


# ---------- АДМИНКА ----------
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
        "Добавить аккаунт (цена в $):\n"
        "<code>/add Тест 0.5 login:pass:code</code>\n\n"
        "Изменить цену страны:\n"
        "<code>/setprice Тест 1.0</code>\n\n"
        "Удалить страну со склада:\n"
        "<code>/delcountry Тест</code>",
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
        await message.answer(
            f"✅ Добавлен аккаунт: {country} за {fmt_num(price_usd, 2)} USDT\n"
            f"≈ {fmt_num(p_ton, 4)} TON / ≈ {p_stars}⭐"
        )
    except Exception as e:
        await message.answer(
            f"❌ Ошибка: {e}\nФормат: <code>/add Тест 0.5 login:pass:code</code>",
            parse_mode="HTML"
        )


@dp.message(F.from_user.id == ADMIN_ID, Command("setprice"))
async def admin_setprice(message: Message):
    try:
        _, country, usd_s = message.text.split()
        price_usd = float(usd_s.replace(",", "."))
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE accounts SET price_usd=? WHERE country=? AND sold=0",
                (price_usd, country.strip())
            )
            await db.commit()
        ton_rate = await get_ton_usd_rate()
        await message.answer(
            f"✅ Цена для {country}: {fmt_num(price_usd, 2)}$ "
            f"(≈ {fmt_num(calc_ton(price_usd, ton_rate), 4)} TON / ≈ {calc_stars(price_usd)}⭐)"
        )
    except Exception as e:
        await message.answer(f"❌ Ошибка: {e}\nФормат: /setprice Тест 1.0")


@dp.message(F.from_user.id == ADMIN_ID, Command("rate"))
async def admin_rate(message: Message):
    ton_rate = await get_ton_usd_rate()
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
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("DELETE FROM accounts WHERE country=? AND sold=0", (country.strip(),))
            await db.commit()
        await message.answer(f"🗑 Аккаунты {country} удалены.")
    except Exception as e:
        await message.answer(f"❌ Ошибка: {e}\nФормат: /delcountry Тест")


@dp.message(F.from_user.id == ADMIN_ID, Command("list"))
async def admin_list(message: Message):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT country, price_usd, COUNT(*) FROM accounts WHERE sold=0 GROUP BY country, price_usd ORDER BY country"
        )
        rows = await cur.fetchall()
    if not rows:
        await message.answer("📦 Склад пуст.")
        return
    ton_rate = await get_ton_usd_rate()
    text = "📦 <b>Наличие на складе:</b>\n\n"
    for c, usd, cnt in rows:
        text += (
            f"{FLAGS.get(c, '🏳️')} {c} — {fmt_num(usd, 2)}$ "
            f"(≈ {fmt_num(calc_ton(usd, ton_rate), 4)} TON / ≈ {calc_stars(usd)}⭐) шт: {cnt}\n"
        )
    text += f"\n<i>Курс: 1 TON = {fmt_num(ton_rate, 4)}$</i>"
    await message.answer(text, parse_mode="HTML")


@dp.message(F.from_user.id == ADMIN_ID, Command("stats"))
async def admin_stats(message: Message):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT COUNT(*) FROM accounts WHERE sold=0")
        avail = (await cur.fetchone())[0]
        cur = await db.execute("SELECT COUNT(*) FROM accounts WHERE sold=1")
        sold = (await cur.fetchone())[0]
    await message.answer(f"📊 В наличии: <b>{avail}</b>\nПродано: <b>{sold}</b>", parse_mode="HTML")


# ---------- ВЕБ-СЕРВЕР ----------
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
    await init_db()
    print("Бот запущен...", flush=True)
    print(f"CRYPTO_PAY_TOKEN set: {bool(CRYPTO_PAY_TOKEN)}", flush=True)
    asyncio.create_task(web_server())
    await dp.start_polling(bot)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
