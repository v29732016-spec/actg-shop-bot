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
TON_WALLET = os.getenv("TON_WALLET", "UQВСТАВЬ_АДРЕС_КОШЕЛЬКА")
TON_RUB_RATE = float(os.getenv("TON_RUB_RATE", "500"))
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


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                country TEXT NOT NULL,
                flag TEXT DEFAULT '🏳️',
                price INTEGER NOT NULL,
                data TEXT NOT NULL,
                sold INTEGER DEFAULT 0
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                country TEXT,
                price INTEGER,
                data TEXT,
                method TEXT,
                status TEXT DEFAULT 'paid',
                created_at TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                lang TEXT DEFAULT 'ru',
                only_available INTEGER DEFAULT 0,
                max_price INTEGER DEFAULT 0
            )
        """)
        await db.commit()


async def get_user(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT lang, only_available, max_price FROM users WHERE user_id=?", (user_id,))
        row = await cur.fetchone()
        if not row:
            await db.execute("INSERT INTO users (user_id) VALUES (?)", (user_id,))
            await db.commit()
            return ("ru", 0, 0)
        return row


async def update_user(user_id: int, **kwargs):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,))
        for k, v in kwargs.items():
            await db.execute(f"UPDATE users SET {k}=? WHERE user_id=?", (v, user_id))
        await db.commit()


async def add_account(country: str, price: int, data: str):
    flag = FLAGS.get(country.strip(), "🏳️")
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO accounts (country, flag, price, data) VALUES (?, ?, ?, ?)",
            (country.strip(), flag, price, data.strip())
        )
        await db.commit()


async def get_catalog(user_id: int):
    lang, only_avail, max_price = await get_user(user_id)
    sql = "SELECT country, flag, price, COUNT(*) FROM accounts WHERE sold=0"
    params = []
    if max_price and max_price > 0:
        sql += " AND price<=?"
        params.append(max_price)
    sql += " GROUP BY country, flag, price ORDER BY price ASC"
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(sql, params)
        return await cur.fetchall()


async def buy_account(country: str, price: int, user_id: int, method: str):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT id, data FROM accounts WHERE country=? AND price=? AND sold=0 LIMIT 1",
            (country, price)
        )
        row = await cur.fetchone()
        if not row:
            return None
        acc_id, data = row
        await db.execute("UPDATE accounts SET sold=1 WHERE id=?", (acc_id,))
        await db.execute(
            "INSERT INTO orders (user_id, country, price, data, method, status, created_at) VALUES (?, ?, ?, ?, ?, 'paid', ?)",
            (user_id, country, price, data, method, datetime.now().strftime("%d.%m.%Y %H:%M"))
        )
        await db.commit()
        return data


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

    min_price = items[0][2]
    kb = [[InlineKeyboardButton(
        text=f"🔥 Самые дешёвые (любая страна) · {min_price}₽",
        callback_data=f"item:ANY:{min_price}"
    )]]

    row = []
    for country, flag, price, cnt in items:
        row.append(InlineKeyboardButton(
            text=f"{flag} {country} · {price}₽",
            callback_data=f"item:{country}:{price}"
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
    _, country, price = call.data.split(":")
    price = int(price)

    if country == "ANY":
        items = await get_catalog(call.from_user.id)
        if items:
            country = items[0][0]

    kb = [
        [InlineKeyboardButton(text=f"⭐ Оплатить Stars ({price} ⭐)", callback_data=f"pay_stars:{country}:{price}")],
        [InlineKeyboardButton(text="💎 Оплатить TON", callback_data=f"pay_ton:{country}:{price}")],
        [InlineKeyboardButton(text="◀️ Назад", callback_data="catalog")],
    ]
    await call.message.edit_text(
        f"Товар: <b>{country}</b>\nЦена: <b>{price}₽</b>\n\nВыбери способ оплаты:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
        parse_mode="HTML"
    )
    await call.answer()


@dp.callback_query(F.data.startswith("pay_stars:"))
async def pay_stars(call: CallbackQuery):
    _, country, price = call.data.split(":")
    price = int(price)
    await bot.send_invoice(
        chat_id=call.from_user.id,
        title=f"Аккаунт ТГ — {country}",
        description=f"Выдача аккаунта: {country}",
        payload=f"stars:{country}:{price}",
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=f"Аккаунт {country}", amount=price)],
    )
    await call.answer()


@dp.callback_query(F.data.startswith("pay_ton:"))
async def pay_ton(call: CallbackQuery):
    _, country, price = call.data.split(":")
    price = int(price)
    ton_amount = round(price / TON_RUB_RATE, 4)

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Я оплатил TON", callback_data=f"ton_check:{country}:{price}")],
        [InlineKeyboardButton(text="◀️ Назад", callback_data=f"item:{country}:{price}")],
    ])
    await call.message.edit_text(
        f"💎 Оплата TON за <b>{country}</b>\n\n"
        f"Сумма к оплате: <b>{ton_amount} TON</b> (≈ {price}₽)\n"
        f"Кошелёк: <code>{TON_WALLET}</code>\n"
        f"Комментарий: <code>{call.from_user.id}</code>\n\n"
        f"После перевода нажми «Я оплатил».",
        reply_markup=kb,
        parse_mode="HTML"
    )
    await call.answer()


@dp.callback_query(F.data.startswith("ton_check:"))
async def ton_check(call: CallbackQuery):
    _, country, price = call.data.split(":")
    price = int(price)
    if ADMIN_ID:
        await bot.send_message(
            ADMIN_ID,
            f"💎 Заявка TON:\nЮзер: @{call.from_user.username or call.from_user.id} ({call.from_user.id})\n"
            f"Товар: {country}\nЦена: {price}₽"
        )
    await call.message.edit_text(
        "✅ Заявка отправлена админу. После проверки аккаунт придёт сюда.",
        reply_markup=back_kb()
    )
    await call.answer()


@dp.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery):
    await query.answer(ok=True)


@dp.message(F.successful_payment)
async def successful_payment(message: Message):
    _, country, price = message.successful_payment.invoice_payload.split(":")
    price = int(price)
    data = await buy_account(country, price, message.from_user.id, "Stars")
    if data:
        await message.answer(
            f"✅ Оплата Stars прошла! Твой аккаунт (<b>{country}</b>):\n\n<code>{data}</code>",
            parse_mode="HTML"
        )
        if ADMIN_ID:
            await bot.send_message(ADMIN_ID, f"⭐ Продажа: {country} за {price}⭐")
    else:
        await message.answer("⚠️ Аккаунт закончился, напиши в поддержку.")


@dp.callback_query(F.data == "my_orders")
async def my_orders(call: CallbackQuery):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT country, price, data, method, created_at FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 10",
            (call.from_user.id,)
        )
        rows = await cur.fetchall()
    if not rows:
        await call.message.edit_text("📦 Заказов пока нет.", reply_markup=back_kb())
        return
    text = "📦 <b>Твои заказы:</b>\n\n"
    for country, price, data, method, dt in rows:
        text += f"• {country} — {price}₽ ({method}) {dt}\n<code>{data}</code>\n\n"
    await call.message.edit_text(text, reply_markup=back_kb(), parse_mode="HTML")
    await call.answer()


@dp.callback_query(F.data == "profile")
async def profile(call: CallbackQuery):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT COUNT(*), COALESCE(SUM(price),0) FROM orders WHERE user_id=?", (call.from_user.id,))
        cnt, total = await cur.fetchone()
    await call.message.edit_text(
        f"👤 <b>Профиль</b>\n\n"
        f"ID: <code>{call.from_user.id}</code>\n"
        f"Юзер: @{call.from_user.username or 'нет'}\n"
        f"Заказов: <b>{cnt}</b>\n"
        f"Потрачено: <b>{total}₽</b>",
        reply_markup=back_kb(),
        parse_mode="HTML"
    )
    await call.answer()


@dp.callback_query(F.data == "filters")
async def filters_cb(call: CallbackQuery):
    lang, only_avail, max_price = await get_user(call.from_user.id)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Цена до 100₽", callback_data="set_max:100")],
        [InlineKeyboardButton(text="Сбросить фильтры", callback_data="set_max:0")],
        [InlineKeyboardButton(text="◀️ Назад", callback_data="catalog")],
    ])
    await call.message.edit_text(
        "🔧 <b>Фильтры</b>\n\nВыбери ограничение цены:",
        reply_markup=kb,
        parse_mode="HTML"
    )
    await call.answer()


@dp.callback_query(F.data.startswith("set_max:"))
async def set_max(call: CallbackQuery):
    val = int(call.data.split(":")[1])
    await update_user(call.from_user.id, max_price=val)
    await call.answer(f"Фильтр: {'до ' + str(val) + '₽' if val else 'сброшен'}", show_alert=True)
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
        parts = message.text.split(maxsplit=3)
        if len(parts) < 4:
            raise ValueError("мало аргументов")
        _, country, price, data = parts
        await add_account(country, int(price), data)
        await message.answer(f"✅ Добавлено: {FLAGS.get(country,'🏳️')} {country} за {price}₽")
    except Exception as e:
        await message.answer(
            f"❌ Ошибка: {e}\nФормат: <code>/add США 45 логин:пароль</code>",
            parse_mode="HTML"
        )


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
