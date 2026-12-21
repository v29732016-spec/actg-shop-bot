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
    LabeledPrice, PreCheckoutQuery,
)

BOT_TOKEN = os.getenv("BOT_TOKEN", "ВСТАВЬ_ТОКЕН")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
CRYPTO_PAY_TOKEN = os.getenv("CRYPTO_PAY_TOKEN", "")
CRYPTO_PAY_API = "https://pay.crypt.bot/api"
SUPPORT_URL = os.getenv("SUPPORT_URL", "https://t.me/actg_shop_bot")
DB_PATH = "shop.db"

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


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                country TEXT NOT NULL,
                flag TEXT DEFAULT '🏳️',
                price_stars INTEGER NOT NULL,
                price_ton REAL NOT NULL,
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
                lang TEXT DEFAULT 'ru',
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
        await db.commit()


async def get_user(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT lang, max_stars FROM users WHERE user_id=?", (user_id,))
        row = await cur.fetchone()
        if not row:
            await db.execute("INSERT INTO users (user_id) VALUES (?)", (user_id,))
            await db.commit()
            return ("ru", 0)
        return row


async def update_user(user_id: int, **kwargs):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,))
        for k, v in kwargs.items():
            await db.execute(f"UPDATE users SET {k}=? WHERE user_id=?", (v, user_id))
        await db.commit()


async def add_account(country: str, price_stars: int, price_ton: float, data: str):
    flag = FLAGS.get(country.strip(), "🏳️")
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO accounts (country, flag, price_stars, price_ton, data) VALUES (?, ?, ?, ?, ?)",
            (country.strip(), flag, price_stars, price_ton, data.strip())
        )
        await db.commit()


async def get_catalog(user_id: int):
    lang, max_stars = await get_user(user_id)
    sql = "SELECT country, flag, price_stars, price_ton, COUNT(*) FROM accounts WHERE sold=0"
    params = []
    if max_stars and max_stars > 0:
        sql += " AND price_stars<=?"
        params.append(max_stars)
    sql += " GROUP BY country, flag, price_stars, price_ton ORDER BY price_stars ASC"
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(sql, params)
        return await cur.fetchall()


async def buy_account(country: str, price_stars: int, price_ton: float, user_id: int, method: str):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT id, data FROM accounts WHERE country=? AND price_stars=? AND price_ton=? AND sold=0 LIMIT 1",
            (country, price_stars, price_ton)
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


def main_menu():
    kb = [
        [InlineKeyboardButton(text="🛒 Купить аккаунт", callback_data="catalog"),
         InlineKeyboardButton(text="📦 Мои заказы", callback_data="my_orders")],
        [InlineKeyboardButton(text="👤 Мой профиль", callback_data="profile")],
        [InlineKeyboardButton(text="🔧 Фильтры", callback_data="filters"),
         InlineKeyboardButton(text="🌐 Язык / Language", callback_data="lang")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=kb)


def back_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="◀️ Назад", callback_data="menu")]
    ])


@dp.message(Command("start"))
async def start(message: Message):
    await message.answer(
        "🏠 <b>Главное меню</b>\n\nВыбери действие:",
        reply_markup=main_menu(),
        parse_mode="HTML"
    )


@dp.callback_query(F.data == "menu")
async def menu_cb(call: CallbackQuery):
    await call.message.edit_text(
        "🏠 <b>Главное меню</b>\n\nВыбери действие:",
        reply_markup=main_menu(),
        parse_mode="HTML"
    )
    await call.answer()


@dp.callback_query(F.data == "catalog")
async def catalog(call: CallbackQuery):
    items = await get_catalog(call.from_user.id)
    if not items:
        await call.message.edit_text("😔 Нет аккаунтов в наличии.", reply_markup=back_kb())
        return

    first = items[0]
    min_stars, min_ton = first[2], first[3]
    kb = [[InlineKeyboardButton(
        text=f"🔥 Самые дешёвые · {min_stars}⭐ / {fmt_ton(min_ton)} TON",
        callback_data=f"item:ANY:{min_stars}:{min_ton}"
    )]]

    row = []
    for country, flag, p_stars, p_ton, cnt in items:
        row.append(InlineKeyboardButton(
            text=f"{flag} {country} · {p_stars}⭐ / {fmt_ton(p_ton)} TON",
            callback_data=f"item:{country}:{p_stars}:{p_ton}"
        ))
        if len(row) == 2:
            kb.append(row)
            row = []
    if row:
        kb.append(row)

    kb.append([InlineKeyboardButton(text="🔧 Фильтры", callback_data="filters")])
    kb.append([InlineKeyboardButton(text="◀️ Назад", callback_data="menu")])

    await call.message.edit_text(
        "🛒 <b>Выбери страну или «Самые дешёвые»:</b>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
        parse_mode="HTML"
    )
    await call.answer()


@dp.callback_query(F.data.startswith("item:"))
async def item_cb(call: CallbackQuery):
    _, country, p_stars, p_ton = call.data.split(":")
    p_stars = int(p_stars)
    p_ton = float(p_ton)

    if country == "ANY":
        items = await get_catalog(call.from_user.id)
        if items:
            country, p_stars, p_ton = items[0][0], items[0][2], items[0][3]

    kb = [
        [InlineKeyboardButton(text=f"⭐ Оплатить Stars ({p_stars} ⭐)", callback_data=f"pay_stars:{country}:{p_stars}:{p_ton}")],
        [InlineKeyboardButton(text=f"💎 Оплатить TON ({fmt_ton(p_ton)} TON)", callback_data=f"pay_ton:{country}:{p_stars}:{p_ton}")],
        [InlineKeyboardButton(text="◀️ Назад", callback_data="catalog")],
    ]
    await call.message.edit_text(
        f"Товар: <b>{country}</b>\n"
        f"Цена: <b>{p_stars} ⭐</b> или <b>{fmt_ton(p_ton)} TON</b>\n\n"
        f"Выбери способ оплаты:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
        parse_mode="HTML"
    )
    await call.answer()


@dp.callback_query(F.data.startswith("pay_stars:"))
async def pay_stars(call: CallbackQuery):
    _, country, p_stars, p_ton = call.data.split(":")
    p_stars = int(p_stars)
    await bot.send_invoice(
        chat_id=call.from_user.id,
        title=f"Аккаунт ТГ — {country}",
        description=f"Выдача аккаунта: {country}",
        payload=f"stars:{country}:{p_stars}:{p_ton}",
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=f"Аккаунт {country}", amount=p_stars)],
    )
    await call.answer()


@dp.callback_query(F.data.startswith("pay_ton:"))
async def pay_ton(call: CallbackQuery):
    _, country, p_stars, p_ton = call.data.split(":")
    p_stars = int(p_stars)
    p_ton = float(p_ton)

    if not CRYPTO_PAY_TOKEN:
        await call.message.edit_text("⚠️ Оплата TON временно не настроена.", reply_markup=back_kb())
        return

    await call.message.edit_text("⏳ Создаю счёт для оплаты TON...")
    invoice_id, pay_url = await create_crypto_invoice(p_ton, f"Аккаунт ТГ — {country}")

    if not invoice_id or not pay_url:
        await call.message.edit_text("❌ Не удалось создать счёт. Попробуй позже.", reply_markup=back_kb())
        return

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR REPLACE INTO pending_ton (invoice_id, user_id, country, price_stars, price_ton) VALUES (?, ?, ?, ?, ?)",
            (invoice_id, call.from_user.id, country, p_stars, p_ton)
        )
        await db.commit()

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💎 Перейти к оплате", url=pay_url)],
        [InlineKeyboardButton(text="✅ Я оплатил (проверить)", callback_data=f"ton_check:{invoice_id}")],
        [InlineKeyboardButton(text="◀️ Назад", callback_data=f"item:{country}:{p_stars}:{p_ton}")],
    ])
    await call.message.edit_text(
        f"💎 Оплата TON за <b>{country}</b>\n\n"
        f"Сумма: <b>{fmt_ton(p_ton)} TON</b>\n\n"
        f"1. Нажми «Перейти к оплате» и оплати счёт.\n"
        f"2. Вернись и нажми «Я оплатил (проверить)».",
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

    await call.answer("Проверяю оплату...", show_alert=False)
    paid = await check_crypto_invoice(invoice_id)

    if not paid:
        await call.answer("⏳ Оплата ещё не поступила. Подожди 10–20 секунд и нажми снова.", show_alert=True)
        return

    data = await buy_account(country, p_stars, p_ton, user_id, "TON")
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM pending_ton WHERE invoice_id=?", (invoice_id,))
        await db.commit()

    if data:
        await call.message.edit_text(
            f"✅ Оплата TON прошла! Твой аккаунт (<b>{country}</b>):\n\n<code>{data}</code>",
            parse_mode="HTML"
        )
        if ADMIN_ID:
            await bot.send_message(ADMIN_ID, f"💎 Продажа TON: {country} за {fmt_ton(p_ton)} TON")
    else:
        await call.message.edit_text("⚠️ Аккаунт закончился, напиши в поддержку.")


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
            f"✅ Оплата Stars прошла! Твой аккаунт (<b>{country}</b>):\n\n<code>{data}</code>",
            parse_mode="HTML"
        )
        if ADMIN_ID:
            await bot.send_message(ADMIN_ID, f"⭐ Продажа Stars: {country} за {p_stars}⭐")
    else:
        await message.answer("⚠️ Аккаунт закончился, напиши в поддержку.")


@dp.callback_query(F.data == "my_orders")
async def my_orders(call: CallbackQuery):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT country, price_stars, price_ton, data, method, created_at FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 10",
            (call.from_user.id,)
        )
        rows = await cur.fetchall()
    if not rows:
        await call.message.edit_text("📦 Заказов пока нет.", reply_markup=back_kb())
        return
    text = "📦 <b>Твои заказы:</b>\n\n"
    for country, p_stars, p_ton, data, method, dt in rows:
        price_str = f"{p_stars}⭐" if method == "Stars" else f"{fmt_ton(p_ton)} TON"
        text += f"• {country} — {price_str} ({method}) {dt}\n<code>{data}</code>\n\n"
    await call.message.edit_text(text, reply_markup=back_kb(), parse_mode="HTML")
    await call.answer()


@dp.callback_query(F.data == "profile")
async def profile(call: CallbackQuery):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT COUNT(*) FROM orders WHERE user_id=?", (call.from_user.id,))
        cnt = (await cur.fetchone())[0]
    await call.message.edit_text(
        f"👤 <b>Профиль</b>\n\n"
        f"ID: <code>{call.from_user.id}</code>\n"
        f"Юзер: @{call.from_user.username or 'нет'}\n"
        f"Заказов: <b>{cnt}</b>",
        reply_markup=back_kb(),
        parse_mode="HTML"
    )
    await call.answer()


@dp.callback_query(F.data == "filters")
async def filters_cb(call: CallbackQuery):
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="До 50 ⭐", callback_data="set_max:50")],
        [InlineKeyboardButton(text="До 100 ⭐", callback_data="set_max:100")],
        [InlineKeyboardButton(text="Сбросить фильтры", callback_data="set_max:0")],
        [InlineKeyboardButton(text="◀️ Назад", callback_data="catalog")],
    ])
    await call.message.edit_text(
        "🔧 <b>Фильтры</b>\n\nВыбери ограничение цены в Stars:",
        reply_markup=kb,
        parse_mode="HTML"
    )
    await call.answer()


@dp.callback_query(F.data.startswith("set_max:"))
async def set_max(call: CallbackQuery):
    val = int(call.data.split(":")[1])
    await update_user(call.from_user.id, max_stars=val)
    await call.answer(f"Фильтр: {'до ' + str(val) + '⭐' if val else 'сброшен'}", show_alert=True)
    await catalog(call)


@dp.callback_query(F.data == "lang")
async def lang_cb(call: CallbackQuery):
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🇷🇺 Русский", callback_data="set_lang:ru"),
         InlineKeyboardButton(text="🇬🇧 English", callback_data="set_lang:en")],
        [InlineKeyboardButton(text="◀️ Назад", callback_data="menu")],
    ])
    await call.message.edit_text("🌐 Выбери язык / Choose language:", reply_markup=kb)
    await call.answer()


@dp.callback_query(F.data.startswith("set_lang:"))
async def set_lang(call: CallbackQuery):
    lang = call.data.split(":")[1]
    await update_user(call.from_user.id, lang=lang)
    await call.answer("Язык сохранён / Language saved")
    await menu_cb(call)


@dp.message(F.from_user.id == ADMIN_ID, Command("add"))
async def admin_add(message: Message):
    try:
        parts = message.text.split(maxsplit=4)
        if len(parts) < 4:
            raise ValueError("мало аргументов")
        if len(parts) == 5:
            _, country, stars_s, ton_s, data = parts
            p_stars = int(stars_s)
            p_ton = float(ton_s.replace(",", "."))
        else:
            _, country, stars_s, data = parts
            p_stars = int(stars_s)
            p_ton = round(p_stars * 0.05, 2)
        await add_account(country, p_stars, p_ton, data)
        await message.answer(
            f"✅ Добавлено: {FLAGS.get(country, '🏳️')} {country} — {p_stars}⭐ / {fmt_ton(p_ton)} TON"
        )
    except Exception as e:
        await message.answer(
            f"❌ Ошибка: {e}\nФормат: <code>/add США 45 2.5 логин:пароль</code>",
            parse_mode="HTML"
        )


@dp.message(F.from_user.id == ADMIN_ID, Command("setprice"))
async def admin_setprice(message: Message):
    try:
        _, country, stars_s, ton_s = message.text.split()
        p_stars = int(stars_s)
        p_ton = float(ton_s.replace(",", "."))
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE accounts SET price_stars=?, price_ton=? WHERE country=? AND sold=0",
                (p_stars, p_ton, country.strip())
            )
            await db.commit()
        await message.answer(f"✅ Цены для {country} обновлены: {p_stars}⭐ / {fmt_ton(p_ton)} TON")
    except Exception as e:
        await message.answer(f"❌ Ошибка: {e}\nФормат: /setprice США 50 2.8")


@dp.message(F.from_user.id == ADMIN_ID, Command("delcountry"))
async def admin_delcountry(message: Message):
    try:
        _, country = message.text.split(maxsplit=1)
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("DELETE FROM accounts WHERE country=? AND sold=0", (country.strip(),))
            await db.commit()
        await message.answer(f"🗑 Аккаунты {country} удалены из наличия.")
    except Exception as e:
        await message.answer(f"❌ Ошибка: {e}\nФормат: /delcountry США")


@dp.message(F.from_user.id == ADMIN_ID, Command("list"))
async def admin_list(message: Message):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT country, price_stars, price_ton, COUNT(*) FROM accounts WHERE sold=0 GROUP BY country, price_stars, price_ton ORDER BY country"
        )
        rows = await cur.fetchall()
    if not rows:
        await message.answer("📦 Склад пуст.")
        return
    text = "📦 <b>Наличие на складе:</b>\n\n"
    for c, ps, pt, cnt in rows:
        text += f"{FLAGS.get(c, '🏳️')} {c} — {ps}⭐ / {fmt_ton(pt)} TON (шт: {cnt})\n"
    await message.answer(text, parse_mode="HTML")


@dp.message(F.from_user.id == ADMIN_ID, Command("stats"))
async def admin_stats(message: Message):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT COUNT(*) FROM accounts WHERE sold=0")
        avail = (await cur.fetchone())[0]
        cur = await db.execute("SELECT COUNT(*) FROM accounts WHERE sold=1")
        sold = (await cur.fetchone())[0]
    await message.answer(f"📊 В наличии: {avail}\nПродано: {sold}")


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
    asyncio.create_task(web_server())
    await dp.start_polling(bot)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
