import asyncio
import html
import logging
import os
import re
import time
import uuid
from decimal import Decimal, InvalidOperation
from pathlib import Path

import aiosqlite
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQuery,
    InlineQueryResultArticle,
    InputTextMessageContent,
    Message,
)
from aiohttp import web
from dotenv import load_dotenv
from PIL import Image, ImageDraw

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "YOUR_BOT_TOKEN")
TONAPI_KEY = os.getenv("TONAPI_KEY", "")
ADMIN_ID = 803193818
PORT = int(os.getenv("PORT", "10000"))
BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "bot.db"

logging.basicConfig(level=logging.INFO)
router = Router()
waiting_wallet: dict[int, str] = {}


def esc(t):
    return html.escape(str(t or ""))


def build_images():
    avatar = BASE_DIR / "avatar.png"
    menu = BASE_DIR / "menu.png"
    icon = BASE_DIR / "icon.jpg"
    if not avatar.exists():
        img = Image.new("RGB", (1024, 1024), (18, 22, 48))
        d = ImageDraw.Draw(img)
        d.ellipse((212, 212, 812, 812), fill=(255, 255, 255))
        d.polygon([(512, 320), (640, 610), (512, 550), (384, 610)], fill=(18, 22, 48))
        img.save(avatar)
    if not menu.exists():
        img = Image.new("RGB", (1280, 720), (18, 22, 48))
        d = ImageDraw.Draw(img)
        d.ellipse((80, 260, 280, 460), fill=(255, 255, 255))
        d.text((340, 330), "TONShareBot", fill=(255, 255, 255))
        img.save(menu)
    if not icon.exists():
        img = Image.new("RGB", (256, 256), (18, 22, 48))
        d = ImageDraw.Draw(img)
        d.ellipse((52, 52, 204, 204), fill=(255, 255, 255))
        d.polygon([(128, 84), (168, 150), (128, 132), (88, 150)], fill=(18, 22, 48))
        img.save(icon, quality=90)


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""CREATE TABLE IF NOT EXISTS users(
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            reg_date INTEGER,
            last_active INTEGER,
            banned INTEGER DEFAULT 0,
            payments_count INTEGER DEFAULT 0
        )""")
        await db.execute("""CREATE TABLE IF NOT EXISTS addresses(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            wallet TEXT,
            address TEXT,
            is_main INTEGER DEFAULT 0,
            UNIQUE(user_id, wallet, address)
        )""")
        await db.execute("""CREATE TABLE IF NOT EXISTS invoices(
            invoice_id TEXT PRIMARY KEY,
            owner_id INTEGER,
            amount_min INTEGER,
            currency TEXT,
            created_at INTEGER,
            addresses_json TEXT,
            status TEXT DEFAULT 'pending',
            tx_hash TEXT
        )""")
        await db.commit()


async def ensure_user(u):
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO users(user_id, username, first_name, reg_date, last_active) VALUES(?,?,?,?,?)",
            (u.id, u.username or "", u.first_name or "", now, now),
        )
        await db.execute(
            "UPDATE users SET last_active=?, username=?, first_name=? WHERE user_id=?",
            (now, u.username or "", u.first_name or "", u.id),
        )
        await db.commit()


async def get_user(uid):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT * FROM users WHERE user_id=?", (uid,)) as cur:
            return await cur.fetchone()


async def get_addrs(uid, wallet=None):
    async with aiosqlite.connect(DB_PATH) as db:
        if wallet:
            q = await db.execute("SELECT address FROM addresses WHERE user_id=? AND wallet=? ORDER BY id", (uid, wallet))
        else:
            q = await db.execute("SELECT wallet, address FROM addresses WHERE user_id=? ORDER BY id", (uid,))
        return await q.fetchall()


async def save_addrs(uid, wallet, addrs):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM addresses WHERE user_id=? AND wallet=?", (uid, wallet))
        for i, a in enumerate(addrs[:5]):
            await db.execute(
                "INSERT OR IGNORE INTO addresses(user_id, wallet, address, is_main) VALUES(?,?,?,?)",
                (uid, wallet, a, 1 if i == 0 else 0),
            )
        await db.commit()


def parse_amount(text: str):
    t = (text or "").strip().lower().replace(",", ".")
    if not t:
        return None
    for w in ["usdt", "юздт", "usd", "$", "доллар", "доллара", "долларов", "бакс", "бакса", "баксов"]:
        if w in t:
            num = t.replace(w, "").strip()
            try:
                d = Decimal(num)
                if d <= 0:
                    return None
                return int(d * 10**6), "USDT"
            except InvalidOperation:
                return None
    for w in ["ton", "тон"]:
        if w in t:
            num = t.replace(w, "").strip()
            try:
                d = Decimal(num)
                if d <= 0:
                    return None
                return int(d * 10**9), "TON"
            except InvalidOperation:
                return None
    return None


def is_valid_ton(addr: str):
    a = addr.strip()
    if a.endswith(".ton"):
        return True
    if re.fullmatch(r"(EQ|UQ)[A-Za-z0-9_\-]{46}", a):
        return True
    if re.fullmatch(r"-?\d+:[0-9a-fA-F]{64}", a):
        return True
    return False


def main_menu_kb():
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Профиль", callback_data="profile"),
        InlineKeyboardButton(text="Настроить кошельки", callback_data="add"),
    ]])


def back_kb():
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Назад", callback_data="menu"),
    ]])


def wallets_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Tonkeeper", callback_data="w:tonkeeper"),
         InlineKeyboardButton(text="MyTonWallet", callback_data="w:mytonwallet")],
        [InlineKeyboardButton(text="Tonhub", callback_data="w:tonhub"),
         InlineKeyboardButton(text="Другие", callback_data="w:other")],
        [InlineKeyboardButton(text="Отправить кошелёк", switch_inline_query="")],
        [InlineKeyboardButton(text="Назад", callback_data="menu")],
    ])


async def edit_panel(cb: CallbackQuery, text: str, kb=None):
    try:
        if cb.message.photo:
            await cb.message.edit_caption(caption=text, reply_markup=kb)
        else:
            await cb.message.edit_text(text=text, reply_markup=kb)
    except Exception as e:
        logging.warning("edit_panel error: %s", e)


@router.message(CommandStart())
async def cmd_start(m: Message):
    await ensure_user(m.from_user)
    name = esc(m.from_user.username or m.from_user.first_name or "друг")
    await m.answer(f"🐶 Привет, <b>{name}</b>!")
    menu = FSInputFile(BASE_DIR / "menu.png")
    await m.answer_photo(
        menu,
        caption="📦 <b>Привет, этот бот для отправки твоих кошельков в один клик!</b>",
        reply_markup=main_menu_kb(),
    )


def profile_text(u, uid):
    days = int((time.time() - u[3]) // 86400) if u else 0
    cnt = u[6] if u else 0
    return (
        f"🐶 Сколько оплат уже было произведено: <b>{cnt}</b>\n"
        f"🐶 Сколько дней вы в боте: <b>{days}</b>\n"
        f"🎩 Ваш айди: <code>{uid}</code>"
    )


@router.message(Command("profile"))
async def cmd_profile(m: Message):
    await ensure_user(m.from_user)
    u = await get_user(m.from_user.id)
    await m.answer_photo(
        FSInputFile(BASE_DIR / "menu.png"),
        caption=profile_text(u, m.from_user.id),
        reply_markup=back_kb(),
    )


@router.message(Command("add"))
async def cmd_add(m: Message):
    await m.answer(
        "Выбери кошелёк. Основной адрес используется для кнопки оплаты.",
        reply_markup=wallets_kb(),
    )


@router.callback_query(F.data == "profile")
async def cb_profile(cb: CallbackQuery):
    await ensure_user(cb.from_user)
    u = await get_user(cb.from_user.id)
    await edit_panel(cb, profile_text(u, cb.from_user.id), back_kb())
    await cb.answer()


@router.callback_query(F.data == "add")
async def cb_add(cb: CallbackQuery):
    await edit_panel(
        cb,
        "Выбери кошелёк. Основной адрес используется для кнопки оплаты.",
        wallets_kb(),
    )
    await cb.answer()


@router.callback_query(F.data == "menu")
async def cb_menu(cb: CallbackQuery):
    await edit_panel(
        cb,
        "📦 <b>Привет, этот бот для отправки твоих кошельков в один клик!</b>",
        main_menu_kb(),
    )
    await cb.answer()


@router.callback_query(F.data.startswith("w:"))
async def cb_wallet(cb: CallbackQuery):
    wallet = cb.data.split(":", 1)[1]
    waiting_wallet[cb.from_user.id] = wallet
    addrs = await get_addrs(cb.from_user.id, wallet)
    text = f"<b>{wallet.capitalize()}</b>\n\n"
    if addrs:
        text += "Сохранённые адреса:\n" + "\n".join(f"{i+1}) <code>{esc(a[0])}</code>" for i, a in enumerate(addrs)) + "\n\n"
    text += (
        "Пришли от 1 до 5 публичных адресов сети TON одним сообщением. "
        "Каждый адрес с новой строки.\nПример:\n1) - адрес\n2) - адрес\n"
        "Можно отправить один адрес без номера."
    )
    await edit_panel(cb, text, back_kb())
    await cb.answer()


@router.callback_query(F.data.startswith("check:"))
async def cb_check(cb: CallbackQuery):
    inv_id = cb.data.split(":", 1)[1]
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT * FROM invoices WHERE invoice_id=?", (inv_id,))
        inv = await cur.fetchone()
    if not inv:
        await cb.answer("Счёт не найден", show_alert=True)
        return
    if inv[6] == "paid":
        await cb.answer("Оплата уже подтверждена")
        return
    await cb.answer("Проверяю платёж…")
    if not TONAPI_KEY:
        await cb.message.answer("TONAPI_KEY не настроен — проверка платежей недоступна.")
        return
    await cb.message.answer("Платёж пока не найден. Попробуйте немного позже.")


@router.inline_query()
async def inline_q(q: InlineQuery):
    addrs = await get_addrs(q.from_user.id)
    if not addrs:
        return
    query = (q.query or "").strip()
    parsed = parse_amount(query) if query else None

    lines = [f"{i+1}) <code>{esc(a[1])}</code>" for i, a in enumerate(addrs[:5])]
    kb_buttons = [
        InlineKeyboardButton(text="Tonkeeper", callback_data="w:tonkeeper"),
        InlineKeyboardButton(text="MyTonWallet", callback_data="w:mytonwallet"),
        InlineKeyboardButton(text="Tonhub", callback_data="w:tonhub"),
        InlineKeyboardButton(text="Другие", callback_data="w:other"),
    ]
    kb = InlineKeyboardMarkup(inline_keyboard=[kb_buttons[:2], kb_buttons[2:]])

    if parsed:
        amount_min, cur = parsed
        inv_id = uuid.uuid4().hex[:12]
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "INSERT INTO invoices(invoice_id, owner_id, amount_min, currency, created_at, addresses_json) VALUES(?,?,?,?,?,?)",
                (inv_id, q.from_user.id, amount_min, cur, int(time.time()), str(addrs)),
            )
            await db.commit()
        amt_str = str(Decimal(amount_min) / (10**9 if cur == "TON" else 10**6))
        text = (
            f"<b>Сумма: {amt_str} {cur}</b>\n\n"
            f"❗ ID платежа: <code>{inv_id}</code>\n"
            "Укажите ID платежа в комментарии к переводу.\n\n"
            "Мои адреса:\n" + "\n".join(lines) + "\n\n"
            "Выберите кошелёк для перевода:"
        )
        desc = f"К оплате {amt_str} {cur}"
        kb = InlineKeyboardMarkup(inline_keyboard=[
            kb_buttons[:2],
            kb_buttons[2:],
            [InlineKeyboardButton(text="Проверить", callback_data=f"check:{inv_id}")],
        ])
    else:
        text = (
            "<b>Мои адреса:</b>\n\n" + "\n".join(lines) +
            "\n\nТакже можете отправить деньги через кнопки ниже:"
        )
        desc = "Поделиться своими адресами"

    base_url = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
    thumb = f"{base_url}/icon.jpg" if base_url else None

    result = InlineQueryResultArticle(
        id=uuid.uuid4().hex,
        title="Отправить кошелёк",
        description=desc,
        thumbnail_url=thumb,
        input_message_content=InputTextMessageContent(message_text=text, parse_mode="HTML"),
        reply_markup=kb,
    )
    await q.answer([result], cache_time=0, is_personal=True)


@router.message(F.text)
async def handle_text(m: Message):
    wallet = waiting_wallet.get(m.from_user.id)
    if wallet:
        lines = [l.strip() for l in m.text.splitlines() if l.strip()]
        found = []
        for l in lines:
            l = l.split(")")[-1].strip() if ")" in l else l
            if is_valid_ton(l):
                found.append(l)
        if found:
            await save_addrs(m.from_user.id, wallet, found[:5])
            waiting_wallet.pop(m.from_user.id, None)
            await m.answer(
                "Адрес сохранён. Теперь введи в чате @ИмяБота и пробел. "
                "Для счёта добавь сумму и валюту, например 5$ или 1.5 TON."
            )
            return
        await m.answer("Не нашёл корректный TON-адрес. Пришли адрес ещё раз.")
        return
    await m.answer("Пользуйтесь кнопками меню.", reply_markup=main_menu_kb())


async def run_http():
    app = web.Application()
    async def health(_):
        return web.Response(text="ok")
    async def icon(_):
        return web.FileResponse(BASE_DIR / "icon.jpg")
    app.router.add_get("/", health)
    app.router.add_get("/icon.jpg", icon)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()


async def main():
    build_images()
    await init_db()
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_router(router)
    asyncio.create_task(run_http())
    logging.info("Бот запущен (polling + HTTP :%s)", PORT)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
