import asyncio
import os
import logging
import json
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
    ReplyKeyboardRemove,
)
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage

# ================== НАСТРОЙКИ ==================
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "derrapo").lower().lstrip("@")
SUPPORT_USERNAME = os.getenv("SUPPORT_USERNAME", "@derrapo")
DB_PATH = "shop.db"

DELIVERY_SLOTS = ["16:00", "18:00", "21:00"]
DELIVERY_INFO = "Мозырь, район бассейна"

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())

# Корзина в памяти: {user_id: {product_id: qty}}
CARTS = {}

MENU_BUTTONS = ["🛒 Купить", "📦 Ассортимент", "🧺 Корзина", "📞 Контакты", "⚙️ Админка"]


def is_admin(user) -> bool:
    if user.id == ADMIN_ID:
        return True
    if user.username and user.username.lower() == ADMIN_USERNAME:
        return True
    return False


# ================== БАЗА ==================
async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                price REAL NOT NULL,
                category TEXT NOT NULL,
                description TEXT DEFAULT '',
                stock INTEGER DEFAULT 10
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                tg_username TEXT,
                buyer_username TEXT,
                name TEXT,
                phone TEXT,
                address TEXT,
                time_slot TEXT,
                items TEXT,
                total REAL,
                status TEXT DEFAULT 'новый',
                created_at TEXT
            )
        """)
        # Мягкая миграция старых таблиц
        for col in ["tg_username TEXT", "buyer_username TEXT"]:
            try:
                await db.execute(f"ALTER TABLE orders ADD COLUMN {col}")
            except Exception:
                pass
        await db.commit()

        cur = await db.execute("SELECT COUNT(*) FROM products")
        cnt = (await cur.fetchone())[0]
        if cnt == 0:
            await db.executemany(
                "INSERT INTO products (name, price, category, description, stock) VALUES (?, ?, ?, ?, ?)",
                [
                    ("Mango Ice 3%", 15.0, "жижа", "30мл, сочный манго со льдом", 10),
                    ("Blueberry 5%", 15.0, "жижа", "30мл, черника", 10),
                    ("Tobacco 2%", 14.0, "жижа", "30мл, табачный", 10),
                    ("Vaporesso XROS 3", 75.0, "под-система", "Компактная под-система, аккумулятор 1000mAh", 5),
                    ("Voopoo Argus Pod", 85.0, "под-система", "Под-система с регулировкой мощности", 5),
                    ("Картридж XROS 0.8Ω", 12.0, "расходник", "Сменный картридж", 20),
                    ("Испаритель 1.2Ω", 10.0, "расходник", "Сменный испаритель", 20),
                ]
            )
            await db.commit()


async def get_products(category: str = None):
    async with aiosqlite.connect(DB_PATH) as db:
        if category and category != "all":
            cur = await db.execute(
                "SELECT id, name, price, category, description, stock FROM products WHERE category=? AND stock>0 ORDER BY category, name",
                (category,)
            )
        else:
            cur = await db.execute(
                "SELECT id, name, price, category, description, stock FROM products WHERE stock>0 ORDER BY category, name"
            )
        return await cur.fetchall()


async def get_product(pid: int):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT id, name, price, category, description, stock FROM products WHERE id=?",
            (pid,)
        )
        return await cur.fetchone()


async def add_product(name: str, price: float, category: str, description: str = ""):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO products (name, price, category, description) VALUES (?, ?, ?, ?)",
            (name, price, category, description)
        )
        await db.commit()


async def delete_product(pid: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM products WHERE id=?", (pid,))
        await db.commit()


async def set_price(pid: int, price: float):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE products SET price=? WHERE id=?", (price, pid))
        await db.commit()


async def set_stock(pid: int, stock: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE products SET stock=? WHERE id=?", (stock, pid))
        await db.commit()


async def create_order(
    user_id: int,
    tg_username: str,
    buyer_username: str,
    name: str,
    phone: str,
    address: str,
    time_slot: str,
    items: list,
    total: float
):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "INSERT INTO orders (user_id, tg_username, buyer_username, name, phone, address, time_slot, items, total, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, tg_username, buyer_username, name, phone, address, time_slot,
             json.dumps(items, ensure_ascii=False), total, datetime.now().strftime("%d.%m.%Y %H:%M"))
        )
        order_id = cur.lastrowid
        for item in items:
            await db.execute(
                "UPDATE products SET stock = stock - ? WHERE id=? AND stock >= ?",
                (item["qty"], item["id"], item["qty"])
            )
        await db.commit()
        return order_id


async def get_orders(limit: int = 10):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT id, user_id, tg_username, buyer_username, name, phone, address, time_slot, items, total, status, created_at "
            "FROM orders ORDER BY id DESC LIMIT ?", (limit,)
        )
        return await cur.fetchall()


async def set_order_status(order_id: int, status: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE orders SET status=? WHERE id=?", (status, order_id))
        await db.commit()


# ================== КЛАВИАТУРЫ ==================
def main_menu(user_id: int, username: str = ""):
    kb = [
        [KeyboardButton(text="🛒 Купить"), KeyboardButton(text="📦 Ассортимент")],
        [KeyboardButton(text="🧺 Корзина"), KeyboardButton(text="📞 Контакты")],
    ]
    if user_id == ADMIN_ID or (username and username.lower() == ADMIN_USERNAME):
        kb.append([KeyboardButton(text="⚙️ Админка")])
    return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True)


def back_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="◀️ Назад в меню", callback_data="menu")]
    ])


def categories_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💨 Жижи", callback_data="cat:жижа")],
        [InlineKeyboardButton(text="🔋 Под-системы", callback_data="cat:под-система")],
        [InlineKeyboardButton(text="🔧 Расходники", callback_data="cat:расходник")],
        [InlineKeyboardButton(text="📦 Все товары", callback_data="cat:all")],
        [InlineKeyboardButton(text="◀️ Назад", callback_data="menu")],
    ])


def cart_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Оформить заказ", callback_data="checkout")],
        [InlineKeyboardButton(text="🗑 Очистить корзину", callback_data="cart_clear")],
        [InlineKeyboardButton(text="◀️ В меню", callback_data="menu")],
    ])


def phone_kb():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📱 Отправить номер", request_contact=True)],
            [KeyboardButton(text="❌ Отмена")]
        ],
        resize_keyboard=True,
        one_time_keyboard=True
    )


# ================== FSM ==================
class OrderFSM(StatesGroup):
    name = State()
    username = State()
    phone = State()
    address = State()
    time = State()
    confirm = State()


# ================== СТАРТ / МЕНЮ ==================
@dp.message(Command("start"))
async def start(message: Message):
    await message.answer(
        "👋 <b>Магазин жидкостей, под-систем и расходников</b>\n\n"
        "Выбери действие в меню ниже 👇",
        reply_markup=main_menu(message.from_user.id, message.from_user.username or ""),
        parse_mode="HTML"
    )


@dp.callback_query(F.data == "menu")
async def menu_cb(call: CallbackQuery):
    await call.message.edit_text(
        "👋 <b>Главное меню</b>\n\nВыбери действие на клавиатуре ниже 👇",
        reply_markup=back_menu(),
        parse_mode="HTML"
    )
    await call.answer()


# ================== КАТАЛОГ ==================
async def show_category(target, category: str, edit=False):
    products = await get_products(category)
    if not products:
        text = "😔 В этой категории пока нет товаров."
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="◀️ Назад", callback_data="catalog")]
        ])
        if edit:
            await target.edit_text(text, reply_markup=kb)
        else:
            await target.answer(text, reply_markup=kb)
        return

    kb = []
    row = []
    for pid, name, price, cat, desc, stock in products:
        row.append(InlineKeyboardButton(
            text=f"{name} — {price:.0f} BYN",
            callback_data=f"prod:{pid}"
        ))
        if len(row) == 2:
            kb.append(row)
            row = []
    if row:
        kb.append(row)
    kb.append([InlineKeyboardButton(text="◀️ Назад", callback_data="catalog")])

    cat_title = "все категории" if category == "all" else category
    text = f"🛒 <b>Ассортимент</b> ({cat_title})\n\nВыбери товар:"
    if edit:
        await target.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb), parse_mode="HTML")
    else:
        await target.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb), parse_mode="HTML")


@dp.message(F.text == "🛒 Купить")
async def catalog_msg(message: Message):
    await message.answer("Выбери категорию:", reply_markup=categories_kb())


@dp.callback_query(F.data == "catalog")
async def catalog_cb(call: CallbackQuery):
    await call.message.edit_text("Выбери категорию:", reply_markup=categories_kb())
    await call.answer()


@dp.callback_query(F.data.startswith("cat:"))
async def cat_cb(call: CallbackQuery):
    category = call.data.split(":")[1]
    await show_category(call.message, category, edit=True)
    await call.answer()


@dp.message(F.text == "📦 Ассортимент")
async def assortment_msg(message: Message):
    products = await get_products("all")
    if not products:
        await message.answer("😔 Ассортимент пуст.")
        return
    text = "📦 <b>Ассортимент:</b>\n\n"
    for pid, name, price, cat, desc, stock in products:
        text += f"• <b>{name}</b> — {price:.0f} BYN (ост: {stock}) — {cat}\n"
    text += "\nЧтобы купить, нажми «🛒 Купить»."
    await message.answer(
        text,
        reply_markup=main_menu(message.from_user.id, message.from_user.username or ""),
        parse_mode="HTML"
    )


# ================== КАРТОЧКА ТОВАРА ==================
@dp.callback_query(F.data.startswith("prod:"))
async def prod_cb(call: CallbackQuery):
    pid = int(call.data.split(":")[1])
    row = await get_product(pid)
    if not row:
        await call.answer("Товар не найден", show_alert=True)
        return
    _, name, price, cat, desc, stock = row
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ В корзину", callback_data=f"add:{pid}")],
        [InlineKeyboardButton(text="🧺 Корзина", callback_data="cart")],
        [InlineKeyboardButton(text="◀️ Назад", callback_data=f"cat:{cat}")],
    ])
    await call.message.edit_text(
        f"<b>{name}</b>\n"
        f"💰 Цена: <b>{price:.0f} BYN</b>\n"
        f"📂 Категория: {cat}\n"
        f"📦 В наличии: {stock} шт.\n\n"
        f"{desc or 'Без описания'}",
        reply_markup=kb,
        parse_mode="HTML"
    )
    await call.answer()


# ================== КОРЗИНА ==================
@dp.callback_query(F.data.startswith("add:"))
async def add_to_cart(call: CallbackQuery):
    pid = int(call.data.split(":")[1])
    row = await get_product(pid)
    if not row:
        await call.answer("Товар не найден", show_alert=True)
        return
    _, name, price, cat, desc, stock = row
    if stock <= 0:
        await call.answer("Нет в наличии", show_alert=True)
        return

    uid = call.from_user.id
    cart = CARTS.setdefault(uid, {})
    cart[pid] = cart.get(pid, 0) + 1
    if cart[pid] > stock:
        cart[pid] = stock
        await call.answer(f"Больше {stock} шт. нет в наличии", show_alert=True)
        return

    await call.answer(f"Добавлено: {name}", show_alert=False)


@dp.message(F.text == "🧺 Корзина")
async def cart_msg(message: Message):
    await show_cart(message, message.from_user.id)


@dp.callback_query(F.data == "cart")
async def cart_cb(call: CallbackQuery):
    await show_cart(call.message, call.from_user.id, edit=True)
    await call.answer()


async def show_cart(target, user_id: int, edit=False):
    cart = CARTS.get(user_id, {})
    if not cart:
        text = "🧺 Корзина пуста."
        kb = back_menu()
    else:
        lines = ["🧺 <b>Твоя корзина:</b>\n"]
        total = 0.0
        for pid, qty in cart.items():
            row = await get_product(pid)
            if not row:
                continue
            _, name, price, cat, desc, stock = row
            total += price * qty
            lines.append(f"• {name} × {qty} = {price * qty:.0f} BYN")
        lines.append(f"\n💰 <b>Итого: {total:.0f} BYN</b>")
        text = "\n".join(lines)
        kb = cart_kb()

    if edit:
        await target.edit_text(text, reply_markup=kb, parse_mode="HTML")
    else:
        await target.answer(text, reply_markup=kb, parse_mode="HTML")


@dp.callback_query(F.data == "cart_clear")
async def cart_clear(call: CallbackQuery):
    CARTS.pop(call.from_user.id, None)
    await call.message.edit_text("🗑 Корзина очищена.", reply_markup=back_menu())
    await call.answer()


# ================== ОФОРМЛЕНИЕ ЗАКАЗА ==================
@dp.callback_query(F.data == "checkout")
async def checkout_cb(call: CallbackQuery, state: FSMContext):
    cart = CARTS.get(call.from_user.id, {})
    if not cart:
        await call.answer("Корзина пуста", show_alert=True)
        return
    await state.set_state(OrderFSM.name)
    await call.message.answer(
        "📝 <b>Оформление заказа</b>\n\nВведите ваше имя:",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="❌ Отмена")]], resize_keyboard=True
        ),
        parse_mode="HTML"
    )
    await call.answer()


@dp.message(OrderFSM.name)
async def process_name(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        await message.answer("Оформление отменено.", reply_markup=main_menu(message.from_user.id, message.from_user.username or ""))
        return
    if message.text in MENU_BUTTONS or message.text.startswith("/"):
        await message.answer("Введите имя текстом или нажмите «❌ Отмена».")
        return
    await state.update_data(name=message.text.strip())
    await state.set_state(OrderFSM.username)

    hint = ""
    if message.from_user.username:
        hint = f"\n(Ваш текущий юзер: @{message.from_user.username})"

    await message.answer(
        f"👤 Введите ваш <b>@username</b> в Telegram:{hint}\n"
        f"Например: <code>@ivan123</code>",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text=f"@{message.from_user.username}" if message.from_user.username else "Без юза"), KeyboardButton(text="❌ Отмена")]],
            resize_keyboard=True,
            one_time_keyboard=True
        ),
        parse_mode="HTML"
    )


@dp.message(OrderFSM.username)
async def process_username(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        await message.answer("Оформление отменено.", reply_markup=main_menu(message.from_user.id, message.from_user.username or ""))
        return
    if message.text in MENU_BUTTONS or message.text.startswith("/"):
        await message.answer("Введите @username или нажмите «❌ Отмена».")
        return
    u = message.text.strip()
    if u == "Без юза":
        u = "@нет"
    elif not u.startswith("@"):
        u = "@" + u
    await state.update_data(buyer_username=u)
    await state.set_state(OrderFSM.phone)
    await message.answer(
        "📞 Введите ваш <b>номер телефона</b> (или нажмите кнопку ниже):",
        reply_markup=phone_kb(),
        parse_mode="HTML"
    )


@dp.message(OrderFSM.phone, F.contact)
async def process_phone_contact(message: Message, state: FSMContext):
    phone = message.contact.phone_number
    await state.update_data(phone=phone)
    await state.set_state(OrderFSM.address)
    await message.answer(
        f"📍 Введите адрес доставки (Мозырь, район бассейна) или напишите «самовывоз»:",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="самовывоз")], [KeyboardButton(text="❌ Отмена")]],
            resize_keyboard=True,
            one_time_keyboard=True
        )
    )


@dp.message(OrderFSM.phone)
async def process_phone_text(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        await message.answer("Оформление отменено.", reply_markup=main_menu(message.from_user.id, message.from_user.username or ""))
        return
    if message.text in MENU_BUTTONS or message.text.startswith("/"):
        await message.answer("Введите номер телефона или нажмите «📱 Отправить номер».")
        return
    await state.update_data(phone=message.text.strip())
    await state.set_state(OrderFSM.address)
    await message.answer(
        "📍 Введите адрес доставки (Мозырь, район бассейна) или напишите «самовывоз»:",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="самовывоз")], [KeyboardButton(text="❌ Отмена")]],
            resize_keyboard=True,
            one_time_keyboard=True
        )
    )


@dp.message(OrderFSM.address)
async def process_address(message: Message, state: FSMContext):
    if message.text == "❌ Отмена":
        await state.clear()
        await message.answer("Оформление отменено.", reply_markup=main_menu(message.from_user.id, message.from_user.username or ""))
        return
    if message.text in MENU_BUTTONS or message.text.startswith("/"):
        await message.answer("Введите адрес или «самовывоз».")
        return
    await state.update_data(address=message.text.strip())
    await state.set_state(OrderFSM.time)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"🕓 {t}", callback_data=f"time:{t}") for t in DELIVERY_SLOTS]
    ])
    await message.answer(
        f"🕓 Выберите время доставки ({DELIVERY_INFO}):",
        reply_markup=kb
    )


@dp.callback_query(OrderFSM.time, F.data.startswith("time:"))
async def process_time(call: CallbackQuery, state: FSMContext):
    slot = call.data.split(":")[1]
    await state.update_data(time_slot=slot)
    data = await state.get_data()
    cart = CARTS.get(call.from_user.id, {})
    lines = ["📋 <b>Проверьте заказ:</b>\n"]
    total = 0.0
    for pid, qty in cart.items():
        row = await get_product(pid)
        if not row:
            continue
        _, name, price, cat, desc, stock = row
        total += price * qty
        lines.append(f"• {name} × {qty} = {price * qty:.0f} BYN")
    lines.append(f"\n💰 Итого: <b>{total:.0f} BYN</b>")
    lines.append(f"👤 Имя: {data['name']}")
    lines.append(f"🆔 @username: {data['buyer_username']}")
    lines.append(f"📞 Телефон: {data['phone']}")
    lines.append(f"📍 Адрес: {data['address']}")
    lines.append(f"🕓 Время: {slot}")
    lines.append(f"\n💵 Оплата при получении")
    lines.append(f"🚚 Доставка: {DELIVERY_INFO}")

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Подтвердить заказ", callback_data="order_confirm")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="order_cancel")]
    ])
    await call.message.edit_text("\n".join(lines), reply_markup=kb, parse_mode="HTML")
    await state.set_state(OrderFSM.confirm)
    await call.answer()


@dp.callback_query(OrderFSM.confirm, F.data == "order_confirm")
async def order_confirm(call: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    cart = CARTS.get(call.from_user.id, {})
    if not cart:
        await call.message.edit_text("Корзина пуста.", reply_markup=back_menu())
        await state.clear()
        return

    items = []
    total = 0.0
    for pid, qty in cart.items():
        row = await get_product(pid)
        if not row:
            continue
        _, name, price, cat, desc, stock = row
        if stock < qty:
            await call.message.edit_text(f"❌ Товара {name} осталось только {stock} шт. Измените количество.")
            await state.clear()
            return
        items.append({"id": pid, "name": name, "qty": qty, "price": price})
        total += price * qty

    order_id = await create_order(
        call.from_user.id,
        call.from_user.username or "",
        data["buyer_username"],
        data["name"],
        data["phone"],
        data["address"],
        data["time_slot"],
        items,
        total
    )
    CARTS.pop(call.from_user.id, None)
    await state.clear()

    await call.message.edit_text(
        f"✅ <b>Заказ #{order_id} принят!</b>\n\n"
        f"💰 Сумма: <b>{total:.0f} BYN</b>\n"
        f"🕓 Время доставки: <b>{data['time_slot']}</b>\n"
        f"🚚 {DELIVERY_INFO}\n"
        f"💵 Оплата при получении\n\n"
        f"Мы свяжемся с вами по номеру <b>{data['phone']}</b> или в Telegram {data['buyer_username']}.",
        reply_markup=main_menu(call.from_user.id, call.from_user.username or ""),
        parse_mode="HTML"
    )

    if ADMIN_ID or ADMIN_USERNAME:
        items_text = "\n".join(f"• {i['name']} × {i['qty']} = {i['price'] * i['qty']:.0f} BYN" for i in items)
        notify_text = (
            f"🆕 <b>Новый заказ #{order_id}</b>\n\n"
            f"👤 Имя: {data['name']}\n"
            f"🆔 Юзер (указал): {data['buyer_username']}\n"
            f"📲 Telegram отправителя: @{call.from_user.username or 'нет'} (ID: {call.from_user.id})\n"
            f"📞 Телефон: {data['phone']}\n"
            f"📍 Адрес: {data['address']}\n"
            f"🕓 Время: {data['time_slot']}\n\n"
            f"{items_text}\n\n"
            f"💰 Итого: <b>{total:.0f} BYN</b>"
        )
        # Отправляем админу по ID и/или по юзернейму (если ID=0, попробуем найти через сохранённые? Просто по ADMIN_ID)
        if ADMIN_ID:
            await bot.send_message(ADMIN_ID, notify_text, parse_mode="HTML")
    await call.answer()


@dp.callback_query(OrderFSM.confirm, F.data == "order_cancel")
async def order_cancel(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.message.edit_text("❌ Заказ отменён.", reply_markup=back_menu())
    await call.answer()


@dp.message(Command("cancel"))
async def cancel_cmd(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("❌ Действие отменено.", reply_markup=main_menu(message.from_user.id, message.from_user.username or ""))


# ================== КОНТАКТЫ ==================
@dp.message(F.text == "📞 Контакты")
async def contacts_msg(message: Message):
    await message.answer(
        f"📞 <b>Контакты</b>\n\n"
        f"Админ / Поддержка: {SUPPORT_USERNAME}\n"
        f"🚚 Доставка: {DELIVERY_INFO}\n"
        f"🕓 Время доставки: {', '.join(DELIVERY_SLOTS)}\n"
        f"💵 Оплата при получении",
        reply_markup=main_menu(message.from_user.id, message.from_user.username or ""),
        parse_mode="HTML"
    )


# ================== АДМИНКА ==================
@dp.message(F.text == "⚙️ Админка")
async def admin_menu_msg(message: Message):
    if not is_admin(message.from_user):
        return
    await message.answer(
        "⚙️ <b>Админ-панель</b> (@derrapo)\n\n"
        "📥 Добавить товар:\n"
        "<code>/add Название | Цена | Категория | Описание</code>\n"
        "Категории: <b>жижа</b>, <b>под-система</b>, <b>расходник</b>\n"
        "Пример: <code>/add Vaporesso XROS 4 | 90 | под-система | Новая модель 1000mAh</code>\n\n"
        "📋 Список товаров: <code>/list</code>\n"
        "🗑 Удалить товар: <code>/del ID</code>\n"
        "💲 Изменить цену: <code>/setprice ID Цена</code>\n"
        "📦 Изменить остаток: <code>/setstock ID Кол-во</code>\n"
        "🧾 Заказы: <code>/orders</code>\n"
        "🔄 Статус заказа: <code>/orderstatus ID Статус</code>",
        parse_mode="HTML"
    )


@dp.message(F.from_user.username == ADMIN_USERNAME, Command("add"))
@dp.message(F.from_user.id == ADMIN_ID, Command("add"))
async def admin_add(message: Message):
    try:
        text = message.text[len("/add "):]
        parts = [p.strip() for p in text.split("|")]
        if len(parts) < 3:
            raise ValueError("мало частей")
        name = parts[0]
        price = float(parts[1].replace(",", "."))
        category = parts[2]
        desc = parts[3] if len(parts) > 3 else ""
        await add_product(name, price, category, desc)
        await message.answer(f"✅ Добавлено: {name} — {price:.0f} BYN ({category})")
    except Exception as e:
        await message.answer(
            f"❌ Ошибка: {e}\n"
            f"Формат: <code>/add Название | Цена | Категория | Описание</code>",
            parse_mode="HTML"
        )


@dp.message(F.from_user.username == ADMIN_USERNAME, Command("list"))
@dp.message(F.from_user.id == ADMIN_ID, Command("list"))
async def admin_list(message: Message):
    products = await get_products("all")
    if not products:
        await message.answer("📦 Товаров нет.")
        return
    text = "📋 <b>Товары:</b>\n\n"
    for pid, name, price, cat, desc, stock in products:
        text += f"ID {pid}: <b>{name}</b> — {price:.0f} BYN ({cat}) ост: {stock}\n"
    await message.answer(text, parse_mode="HTML")


@dp.message(F.from_user.username == ADMIN_USERNAME, Command("del"))
@dp.message(F.from_user.id == ADMIN_ID, Command("del"))
async def admin_del(message: Message):
    try:
        _, pid_s = message.text.split()
        await delete_product(int(pid_s))
        await message.answer(f"🗑 Товар ID {pid_s} удалён.")
    except Exception as e:
        await message.answer(f"❌ Ошибка: {e}\nФормат: /del ID")


@dp.message(F.from_user.username == ADMIN_USERNAME, Command("setprice"))
@dp.message(F.from_user.id == ADMIN_ID, Command("setprice"))
async def admin_setprice(message: Message):
    try:
        _, pid_s, price_s = message.text.split()
        await set_price(int(pid_s), float(price_s.replace(",", ".")))
        await message.answer(f"✅ Цена товара ID {pid_s} обновлена.")
    except Exception as e:
        await message.answer(f"❌ Ошибка: {e}\nФормат: /setprice ID Цена")


@dp.message(F.from_user.username == ADMIN_USERNAME, Command("setstock"))
@dp.message(F.from_user.id == ADMIN_ID, Command("setstock"))
async def admin_setstock(message: Message):
    try:
        _, pid_s, stock_s = message.text.split()
        await set_stock(int(pid_s), int(stock_s))
        await message.answer(f"✅ Остаток товара ID {pid_s} обновлён.")
    except Exception as e:
        await message.answer(f"❌ Ошибка: {e}\nФормат: /setstock ID Кол-во")


@dp.message(F.from_user.username == ADMIN_USERNAME, Command("orders"))
@dp.message(F.from_user.id == ADMIN_ID, Command("orders"))
async def admin_orders(message: Message):
    orders = await get_orders(10)
    if not orders:
        await message.answer("🧾 Заказов пока нет.")
        return
    text = "🧾 <b>Последние заказы:</b>\n\n"
    for oid, uid, tg_u, buyer_u, name, phone, address, slot, items_json, total, status, created in orders:
        items = json.loads(items_json)
        items_text = ", ".join(f"{i['name']}×{i['qty']}" for i in items)
        text += (
            f"#{oid} | {name} | {buyer_u} | {phone} | {slot} | {total:.0f} BYN | {status}\n"
            f"   {items_text}\n"
            f"   📍 {address}\n"
            f"   📲 TG: @{tg_u or 'нет'}\n\n"
        )
    await message.answer(text, parse_mode="HTML")


@dp.message(F.from_user.username == ADMIN_USERNAME, Command("orderstatus"))
@dp.message(F.from_user.id == ADMIN_ID, Command("orderstatus"))
async def admin_orderstatus(message: Message):
    try:
        parts = message.text.split(maxsplit=2)
        if len(parts) < 3:
            raise ValueError("формат: /orderstatus ID Статус")
        oid = int(parts[1])
        status = parts[2]
        await set_order_status(oid, status)
        await message.answer(f"✅ Статус заказа #{oid} изменён на «{status}».")
    except Exception as e:
        await message.answer(f"❌ Ошибка: {e}\nФормат: /orderstatus ID Статус")


# ================== ВЕБ-СЕРВЕР ДЛЯ RENDER ==================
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
    print(f"ADMIN_ID: {ADMIN_ID}, ADMIN_USERNAME: @{ADMIN_USERNAME}", flush=True)
    asyncio.create_task(web_server())
    await dp.start_polling(bot)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
