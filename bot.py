import asyncio
import os
import logging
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
DEFAULT_STARS_PER_TON = float(os.getenv("STARS_PER_TON", "200"))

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


def fmt_ton(val: float) -> str:
    s = f"{val:.4f}".rstrip("0").rstrip(".")
    return s if s else "0"


def calc_ton(price_stars: int, rate: float) -> float:
    if rate <= 0:
        return 0.0
    return max(0.01, round(price_stars / rate, 4))


# ---------- БАЗА ----------
async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                country TEXT NOT NULL,
                flag TEXT DEFAULT '🏳️',
                price_stars INTEGER NOT NULL,
                price_ton REAL DEFAULT 0,
                data TEXT NOT NULL,
                sold INTEGER DEFAULT 0
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                country TEXT,
                price_stars INTEGER,
                price_ton REAL,
                data TEXT,
                method TEXT,
                created_at TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                max_stars INTEGER DEFAULT 0
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS pending_ton (
                invoice_id TEXT PRIMARY KEY,
                user_id INTEGER,
                country TEXT,
                price_stars INTEGER,
                price_ton REAL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        await db.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES ('stars_per_ton', ?)",
            (str(DEFAULT_STARS_PER_TON),)
        )
        await db.commit()


async def get_rate() -> float:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT value FROM settings WHERE key='stars_per_ton'")
        row = await cur.fetchone()
        if row:
            try:
                return float(row[0])
            except Exception:
                pass
    return DEFAULT_STARS_PER_TON


async def set_rate(val: float):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('stars_per_ton', ?)",
            (str(val),)
        )
        await db.commit()


async def get_max_stars(user_id: int) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT max_stars FROM users WHERE user_id=?", (user_id,))
        row = await cur.fetchone()
        return row[0] if row else 0


async def set_max_stars(user_id: int, val: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,))
        await db.execute("UPDATE users SET max_stars=? WHERE user_id=?", (val, user_id))
        await db.commit()


async def add_account(country: str, price_stars: int, data: str):
    flag = FLAGS.get(country.strip(), "🏳️")
    rate = await get_rate()
    price_ton = calc_ton(price_stars, rate)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO accounts (country, flag, price_stars, price_ton, data) VALUES (?, ?, ?, ?, ?)",
            (country.strip(), flag, price_stars, price_ton, data.strip())
        )
        await db.commit()


async def get_catalog(user_id: int):
    max_stars = await get_max_stars(user_id)
    sql = "SELECT country, flag, price_stars, COUNT(*) FROM accounts WHERE sold=0"
    params = []
    if max_stars > 0:
        sql += " AND price_stars<=?"
        params.append(max_stars)
    sql += " GROUP BY country, flag, price_stars ORDER BY price_stars ASC"
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(sql, params)
        rows = await cur.fetchall()
    rate = await get_rate()
    return [(c, f, ps, calc_ton(ps, rate), cnt) for c, f, ps, cnt in rows]


async def buy_account(country: str, price_stars: int, price_ton: float, user_id: int, method: str):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT id, data FROM accounts WHERE country=? AND price_stars=? AND sold=0 LIMIT 1",
            (country, price_stars)
        )
        row = await cur.fetchone()
        if not row:
            return None
        acc_id, data = row
        await db.execute("UPDATE accounts SET sold=1 WHERE id=?", (acc_id,))
        await db.execute(
            "INSERT INTO orders (user_id, country, price_stars, price_ton, data, method, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, country, price_stars, price_ton, data, method, datetime.now().strftime("%d.%m.%Y %H:%M"))
        )
        await db.commit()
        return data


# ---------- CRYPTO PAY ----------
async def create_crypto_invoice(amount: float, description: str):
    headers = {"Crypto-Pay-API-Token": CRYPTO_PAY_TOKEN}
    payload = {
        "currency_type": "crypto",
        "asset": "TON",
        "amount": fmt_ton(amount),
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
        [InlineKeyboardButton(text="◀️ В меню", callback_data="menu")]
    ])


# ---------- СТАРТ И МЕНЮ ----------
@dp.message(Command("start"))
async def start(message: Message):
    await message.answer(
        "🏠 <b>Главное меню</b>\n\nВыбери действие на клавиатуре ниже 👇",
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


# ---------- КАТАЛОГ ----------
async def send_catalog(target, user_id: int, edit=False):
    items = await get_catalog(user_id)
    rate = await get_rate()
    if not items:
        text = "😔 Нет аккаунтов в наличии."
        if edit:
            await target.edit_text(text, reply_markup=back_inline())
        else:
            await target.answer(text, reply_markup=reply_menu(user_id))
        return

    first = items[0]
    kb = [[InlineKeyboardButton(
        text=f"🔥 Самые дешёвые · {first[2]}⭐ / {fmt_ton(first[3])} TON",
        callback_data=f"item:ANY:{first[2]}"
    )]]

    row = []
    for country, flag, p_stars, p_ton, cnt in items:
        row.append(InlineKeyboardButton(
            text=f"{flag} {country} · {p_stars}⭐ / {fmt_ton(p_ton)} TON",
            callback_data=f"item:{country}:{p_stars}"
        ))
        if len(row) == 2:
            kb.append(row)
            row = []
    if row:
        kb.append(row)

    kb.append([InlineKeyboardButton(text="🔧 Фильтры", callback_data="filters")])
    kb.append([InlineKeyboardButton(text="◀️ В меню", callback_data="menu")])

    text = (
        "🛒 <b>Каталог аккаунтов</b>\n"
        f"<i>Курс: 1 TON ≈ {fmt_ton(rate)}⭐</i>\n\n"
        "Выбери страну:"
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


# ---------- КАРТОЧКА ТОВАРА И ОПЛАТА ----------
@dp.callback_query(F.data.startswith("item:"))
async def item_cb(call: CallbackQuery):
    _, country, stars_s = call.data.split(":")
    p_stars = int(stars_s)

    items = await get_catalog(call.from_user.id)
    if country == "ANY":
        if not items:
            await call.answer("Нет в наличии", show_alert=True)
            return
        country, p_stars = items[0][0], items[0][2]
        p_ton = items[0][3]
        stock = items[0][4]
    else:
        p_ton = calc_ton(p_stars, await get_rate())
        stock = next((x[4] for x in items if x[0] == country and x[2] == p_stars), 1)

    kb = [
        [InlineKeyboardButton(text=f"⭐ Оплатить Stars ({p_stars} ⭐)", callback_data=f"pay_stars:{country}:{p_stars}")],
        [InlineKeyboardButton(text=f"💎 Оплатить TON ({fmt_ton(p_ton)} TON)", callback_data=f"pay_ton:{country}:{p_stars}")],
        [InlineKeyboardButton(text="◀️ К каталогу", callback_data="catalog")],
    ]
    await call.message.edit_text(
        f"🌍 Страна: <b>{country}</b>\n"
        f"📦 В наличии: <b>{stock} шт.</b>\n\n"
        f"⭐ Цена Stars: <b>{p_stars} ⭐</b>\n"
        f"💎 Цена TON: <b>{fmt_ton(p_ton)} TON</b>\n\n"
        f"Выбери способ оплаты:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
        parse_mode="HTML"
    )
    await call.answer()


@dp.callback_query(F.data.startswith("pay_stars:"))
async def pay_stars(call: CallbackQuery):
    _, country, stars_s = call.data.split(":")
    p_stars = int(stars_s)
    p_ton = calc_ton(p_stars, await get_rate())

    await bot.send_invoice(
        chat_id=call.from_user.id,
        title=f"Аккаунт ТГ — {country}",
        description=f"Выдача аккаунта: {country} | {p_stars} ⭐",
        payload=f"stars:{country}:{p_stars}:{p_ton}",
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=f"Аккаунт {country}", amount=p_stars)],
    )
    await call.answer()


@dp.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery):
    await query.answer(ok=True)


@dp.message(F.successful_payment)
async def successful_payment(message: Message):
    _, country, p_stars, p_ton = message.successful_payment.invoice_payload.split(":")
    p_stars = int(p_stars)
    p_ton = float(p_ton)
    data = await buy_account(country, p_stars, p_ton, message.from_user.id, "Stars")
    if data:
        await message.answer(
            f"✅ <b>Оплата Stars прошла!</b>\n\n"
            f"Твой аккаунт (<b>{country}</b>):\n<code>{data}</code>",
            parse_mode="HTML"
        )
        if ADMIN_ID:
            await bot.send_message(ADMIN_ID, f"⭐ Продажа Stars: {country} за {p_stars}⭐")
    else:
        await message.answer("⚠️ Аккаунт закончился, напиши в поддержку.")


@dp.callback_query(F.data.startswith("pay_ton:"))
async def pay_ton(call: CallbackQuery):
    _, country, stars_s = call.data.split(":")
    p_stars = int(stars_s)
    p_ton = calc_ton(p_stars, await get_rate())

    if not CRYPTO_PAY_TOKEN:
        await call.answer("⚠️ Оплата TON не настроена (нет токена)", show_alert=True)
        return

    await call.message.edit_text("⏳ Создаю счёт для оплаты TON...")
    invoice_id, pay_url = await create_crypto_invoice(p_ton, f"Аккаунт ТГ — {country}")

    if not invoice_id or not pay_url:
        await call.message.edit_text(
            "❌ Не удалось создать счёт. Попробуй позже или оплати звёздами.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="◀️ Назад", callback_data=f"item:{country}:{p_stars}")]
            ])
        )
        return

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR REPLACE INTO pending_ton (invoice_id, user_id, country, price_stars, price_ton) VALUES (?, ?, ?, ?, ?)",
            (invoice_id, call.from_user.id, country, p_stars, p_ton)
        )
        await db.commit()

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"💎 Оплатить {fmt_ton(p_ton)} TON", url=pay_url)],
        [InlineKeyboardButton(text="🔄 Проверить оплату", callback_data=f"ton_check:{invoice_id}")],
        [InlineKeyboardButton(text="◀️ Назад", callback_data=f"item:{country}:{p_stars}")],
    ])
    await call.message.edit_text(
        f"💎 <b>Оплата TON за {country}</b>\n\n"
        f"Сумма: <b>{fmt_ton(p_ton)} TON</b>\n\n"
        f"1. Нажми «💎 Оплатить» и переведи TON.\n"
        f"2. Вернись и нажми «🔄 Проверить оплату».",
        reply_markup=kb,
        parse_mode="HTML"
    )
    await call.answer()


@dp.callback_query(F.data.startswith("ton_check:"))
async def ton_check(call: CallbackQuery):
    invoice_id = call.data.split(":")[1]

    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT user_id, country, price_stars, price_ton FROM pending_ton WHERE invoice_id=?",
            (invoice_id,)
        )
        row = await cur.fetchone()

    if not row:
        await call.answer("Счёт уже обработан или не найден.", show_alert=True)
        return

    user_id, country, p_stars, p_ton = row
    if user_id != call.from_user.id:
        await call.answer("Это чужой счёт.", show_alert=True)
        return

    await call.answer("Проверяю оплату...")
    paid = await check_crypto_invoice(invoice_id)
    if not paid:
        await call.answer("⏳ Оплата ещё не поступила. Подожди 10–20 сек и нажми снова.", show_alert=True)
        return

    data = await buy_account(country, p_stars, p_ton, user_id, "TON")
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM pending_ton WHERE invoice_id=?", (invoice_id,))
        await db.commit()

    if data:
        await call.message.edit_text(
            f"✅ <b>Оплата TON прошла!</b>\n\nТвой аккаунт (<b>{country}</b>):\n<code>{data}</code>",
            parse_mode="HTML"
        )
        if ADMIN_ID:
            await bot.send_message(ADMIN_ID, f"💎 Продажа TON: {country} за {fmt_ton(p_ton)} TON")
    else:
        await call.message.edit_text("⚠️ Аккаунт закончился, напиши в поддержку.")


# ---------- ЗАКАЗЫ, ПРОФИЛЬ, ФИЛЬТРЫ ----------
async def show_orders(target, user_id: int, edit=False):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT country, price_stars, price_ton, data, method, created_at FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 10",
            (user_id,)
        )
        rows = await cur.fetchall()
    if not rows:
        text = "📦 Заказов пока нет."
    else:
        text = "📦 <b>Твои заказы:</b>\n\n"
        for country, p_stars, p_ton, data, method, dt in rows:
            price_str = f"{p_stars}⭐" if method == "Stars" else f"{fmt_ton(p_ton)} TON"
            text += f"• {country} — {price_str} ({method}) {dt}\n<code>{data}</code>\n\n"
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
    max_stars = await get_max_stars(user_id)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="До 50 ⭐", callback_data="set_max:50")],
        [InlineKeyboardButton(text="До 100 ⭐", callback_data="set_max:100")],
        [InlineKeyboardButton(text="Сбросить фильтр", callback_data="set_max:0")],
        [InlineKeyboardButton(text="◀️ К каталогу", callback_data="catalog")],
    ])
    text = f"🔧 <b>Фильтры</b>\n\nТекущий лимит: {'до ' + str(max_stars) + '⭐' if max_stars else 'выключен'}"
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
    val = int(call.data.split(":")[1])
    await set_max_stars(call.from_user.id, val)
    await call.answer(f"Фильтр: {'до ' + str(val) + '⭐' if val else 'сброшен'}")
    await send_catalog(call.message, call.from_user.id, edit=True)


# ---------- АДМИНКА ----------
def admin_inline():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📦 Наличие (/list)", callback_data="adm_list"),
         InlineKeyboardButton(text="📊 Статистика", callback_data="adm_stats")],
        [InlineKeyboardButton(text="💎 Курс TON", callback_data="adm_rate")],
        [InlineKeyboardButton(text="◀️ Закрыть", callback_data="menu")],
    ])


@dp.message(F.text == "⚙️ Админка")
async def admin_menu_msg(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer(
        "⚙️ <b>Админ-панель</b>\n\n"
        "Добавить аккаунт:\n"
        "<code>/add США 45 логин:пароль</code>\n\n"
        "Изменить цену страны:\n"
        "<code>/setprice США 50</code>\n\n"
        "Изменить курс TON (сколько ⭐ за 1 TON):\n"
        "<code>/setrate 200</code>\n\n"
        "Удалить страну со склада:\n"
        "<code>/delcountry США</code>",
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
        _, country, stars_s, data = parts
        p_stars = int(stars_s)
        await add_account(country, p_stars, data)
        p_ton = calc_ton(p_stars, await get_rate())
        await message.answer(
            f"✅ Добавлено: {FLAGS.get(country, '🏳️')} {country} — {p_stars}⭐ / {fmt_ton(p_ton)} TON"
        )
    except Exception as e:
        await message.answer(
            f"❌ Ошибка: {e}\nФормат: <code>/add США 45 логин:пароль</code>",
            parse_mode="HTML"
        )


@dp.message(F.from_user.id == ADMIN_ID, Command("setprice"))
async def admin_setprice(message: Message):
    try:
        _, country, stars_s = message.text.split()
        p_stars = int(stars_s)
        rate = await get_rate()
        p_ton = calc_ton(p_stars, rate)
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE accounts SET price_stars=?, price_ton=? WHERE country=? AND sold=0",
                (p_stars, p_ton, country.strip())
            )
            await db.commit()
        await message.answer(f"✅ Цена для {country}: {p_stars}⭐ / {fmt_ton(p_ton)} TON")
    except Exception as e:
        await message.answer(f"❌ Ошибка: {e}\nФормат: /setprice США 50")


@dp.message(F.from_user.id == ADMIN_ID, Command("setrate"))
async def admin_setrate(message: Message):
    try:
        _, val = message.text.split()
        rate = float(val.replace(",", "."))
        if rate <= 0:
            raise ValueError("курс > 0")
        await set_rate(rate)
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute("SELECT id, price_stars FROM accounts WHERE sold=0")
            rows = await cur.fetchall()
            for acc_id, ps in rows:
                await db.execute(
                    "UPDATE accounts SET price_ton=? WHERE id=?",
                    (calc_ton(ps, rate), acc_id)
                )
            await db.commit()
        await message.answer(
            f"✅ Новый курс: <b>1 TON = {fmt_ton(rate)} ⭐</b>\n"
            f"Все цены TON пересчитаны.",
            parse_mode="HTML"
        )
    except Exception as e:
        await message.answer(f"❌ Ошибка: {e}\nФормат: /setrate 200")


@dp.message(F.from_user.id == ADMIN_ID, Command("rate"))
async def admin_rate(message: Message):
    rate = await get_rate()
    await message.answer(
        f"💎 Текущий курс: <b>1 TON = {fmt_ton(rate)} ⭐</b>\n"
        f"Пример: 45⭐ ≈ {fmt_ton(calc_ton(45, rate))} TON",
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
        await message.answer(f"❌ Ошибка: {e}\nФормат: /delcountry США")


@dp.message(F.from_user.id == ADMIN_ID, Command("list"))
async def admin_list(message: Message):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT country, price_stars, COUNT(*) FROM accounts WHERE sold=0 GROUP BY country, price_stars ORDER BY country"
        )
        rows = await cur.fetchall()
    if not rows:
        await message.answer("📦 Склад пуст.")
        return
    rate = await get_rate()
    text = "📦 <b>Наличие на складе:</b>\n\n"
    for c, ps, cnt in rows:
        text += f"{FLAGS.get(c, '🏳️')} {c} — {ps}⭐ / {fmt_ton(calc_ton(ps, rate))} TON (шт: {cnt})\n"
    text += f"\n<i>Курс: 1 TON = {fmt_ton(rate)}⭐</i>"
    await message.answer(text, parse_mode="HTML")


@dp.message(F.from_user.id == ADMIN_ID, Command("stats"))
async def admin_stats(message: Message):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT COUNT(*) FROM accounts WHERE sold=0")
        avail = (await cur.fetchone())[0]
        cur = await db.execute("SELECT COUNT(*) FROM accounts WHERE sold=1")
        sold = (await cur.fetchone())[0]
    await message.answer(f"📊 В наличии: <b>{avail}</b>\nПродано: <b>{sold}</b>", parse_mode="HTML")


# ---------- ВЕБ-СЕРВЕР ДЛЯ RENDER ----------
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
