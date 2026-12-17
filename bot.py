import asyncio
import html
import logging
import os
import sqlite3
import time
from contextlib import contextmanager
from typing import Iterator, Optional

from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    CopyTextButton,
)

# ============================================================
# APHEX SHOP - настройки
# ============================================================

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL = os.getenv("CHANNEL", "@aphexshoplink").strip()
CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/aphexshoplink").strip()

# Один и тот же адрес используется для обоих вариантов оплаты.
# Старый адрес UQBr-... намеренно НЕ используется.
PAYMENT_WALLET = "UQCE7s_xOT-UkIwMFuNV7Zr_VlOT4sSk-aS8S7xrtBIqm8Hy"
GRAM_WALLET = PAYMENT_WALLET
USDT_WALLET = PAYMENT_WALLET

GRAM_PRICE = "11"
USDT_PRICE = "10"
PRODUCT_NAME = "APHEX Ссылка"
PAYMENT_COMMENT = "G7BS57"  # Как ты попросил: точный комментарий для оплаты.
ORDER_PAYMENT_MINUTES = 60

# Необязательно: задай эти переменные в Railway Variables.
ADMIN_ID_RAW = os.getenv("ADMIN_ID", "").strip()
ADMIN_ID: Optional[int] = int(ADMIN_ID_RAW) if ADMIN_ID_RAW.isdigit() else None
PRODUCT_LINK = os.getenv("PRODUCT_LINK", "").strip()
DB_PATH = os.getenv("DB_PATH", "aphex_shop.sqlite3").strip()

if not BOT_TOKEN:
    raise RuntimeError("Переменная BOT_TOKEN не задана в Railway Variables")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("aphex-shop")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# Состояния диалогов в памяти. Заказы, пользователи и обращения сохраняются в SQLite.
user_states: dict[int, str] = {}


# ============================================================
# БАЗА ДАННЫХ
# ============================================================

@contextmanager
def db_connect() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with db_connect() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                inviter_username TEXT,
                referred_by INTEGER,
                created_at REAL NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_number INTEGER UNIQUE,
                user_id INTEGER NOT NULL,
                product TEXT NOT NULL,
                currency TEXT NOT NULL,
                amount TEXT NOT NULL,
                wallet TEXT NOT NULL,
                payment_comment TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at REAL NOT NULL,
                expires_at REAL NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS inbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                category TEXT NOT NULL,
                body TEXT NOT NULL,
                created_at REAL NOT NULL
            )
            """
        )


def register_user(user: types.User, inviter_id: Optional[int] = None) -> None:
    now = time.time()
    username = user.username or ""
    with db_connect() as conn:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO users (user_id, username, created_at) VALUES (?, ?, ?)",
            (user.id, username, now),
        )
        conn.execute(
            "UPDATE users SET username = ? WHERE user_id = ?",
            (username, user.id),
        )

        # Реферальный источник записывается только при первом запуске бота.
        if cursor.rowcount == 1 and inviter_id and inviter_id != user.id:
            conn.execute(
                "UPDATE users SET referred_by = ? WHERE user_id = ?",
                (inviter_id, user.id),
            )


def save_inviter_username(user_id: int, username: str) -> None:
    with db_connect() as conn:
        conn.execute(
            "UPDATE users SET inviter_username = ? WHERE user_id = ?",
            (username, user_id),
        )


def count_referrals(user_id: int) -> int:
    with db_connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS total FROM users WHERE referred_by = ?",
            (user_id,),
        ).fetchone()
        return int(row["total"])


def create_order(user_id: int, currency: str, amount: str, wallet: str) -> sqlite3.Row:
    now = time.time()
    expires_at = now + ORDER_PAYMENT_MINUTES * 60

    with db_connect() as conn:
        cursor = conn.execute(
            """
            INSERT INTO orders (
                user_id, product, currency, amount, wallet,
                payment_comment, status, created_at, expires_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)
            """,
            (
                user_id,
                PRODUCT_NAME,
                currency,
                amount,
                wallet,
                PAYMENT_COMMENT,
                now,
                expires_at,
            ),
        )
        db_id = int(cursor.lastrowid)
        order_number = 821 + db_id  # Первый заказ будет №822, как в примере.
        conn.execute(
            "UPDATE orders SET order_number = ? WHERE id = ?",
            (order_number, db_id),
        )
        return conn.execute(
            "SELECT * FROM orders WHERE id = ?",
            (db_id,),
        ).fetchone()


def get_user_orders(user_id: int, limit: int = 10) -> list[sqlite3.Row]:
    with db_connect() as conn:
        return conn.execute(
            "SELECT * FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()


def get_order(order_number: int) -> Optional[sqlite3.Row]:
    with db_connect() as conn:
        return conn.execute(
            "SELECT * FROM orders WHERE order_number = ?",
            (order_number,),
        ).fetchone()


def update_order_status(order_number: int, status: str) -> bool:
    with db_connect() as conn:
        cursor = conn.execute(
            "UPDATE orders SET status = ? WHERE order_number = ?",
            (status, order_number),
        )
        return cursor.rowcount > 0


def expire_old_orders() -> None:
    with db_connect() as conn:
        conn.execute(
            "UPDATE orders SET status = 'expired' "
            "WHERE status = 'pending' AND expires_at <= ?",
            (time.time(),),
        )


def save_inbox(user_id: int, category: str, body: str) -> None:
    with db_connect() as conn:
        conn.execute(
            "INSERT INTO inbox (user_id, category, body, created_at) VALUES (?, ?, ?, ?)",
            (user_id, category, body, time.time()),
        )


def get_pending_orders(limit: int = 20) -> list[sqlite3.Row]:
    expire_old_orders()
    with db_connect() as conn:
        return conn.execute(
            "SELECT * FROM orders WHERE status = 'pending' ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()


# ============================================================
# КЛАВИАТУРЫ
# ============================================================

def subscription_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📢 Подписаться на канал", url=CHANNEL_URL)],
        [InlineKeyboardButton(text="✅ Проверить подписку", callback_data="check")],
    ])


def main_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🛍 Каталог", callback_data="catalog")],
        [
            InlineKeyboardButton(text="📦 Мои покупки", callback_data="purchases"),
            InlineKeyboardButton(text="💬 Поддержка", callback_data="support"),
        ],
        [InlineKeyboardButton(text="⭐ Отзывы", callback_data="reviews")],
        [InlineKeyboardButton(text="👥 Реферальная система", callback_data="referral")],
        [InlineKeyboardButton(text="🤝 Сотрудничество", callback_data="cooperation")],
        [InlineKeyboardButton(text="💡 Предложить идею", callback_data="idea")],
        [InlineKeyboardButton(text="✍️ Указать, кто меня пригласил", callback_data="inviter")],
    ])


def back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ ГЛАВНОЕ МЕНЮ", callback_data="home")]
    ])


def catalog_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="💎 GRAM", callback_data="pay_gram"),
            InlineKeyboardButton(text="💵 USDT", callback_data="pay_usdt"),
        ],
        [InlineKeyboardButton(text="⬅️ ГЛАВНОЕ МЕНЮ", callback_data="home")],
    ])


def payment_keyboard(wallet: str, comment: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="📋 Скопировать адрес",
            copy_text=CopyTextButton(text=wallet),
        )],
        [InlineKeyboardButton(
            text="📋 Скопировать комментарий",
            copy_text=CopyTextButton(text=comment),
        )],
        [InlineKeyboardButton(text="⬅️ В каталог", callback_data="catalog")],
        [InlineKeyboardButton(text="🏠 Главное меню", callback_data="home")],
    ])


# ============================================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ============================================================

async def is_subscribed(user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(CHANNEL, user_id)
        if member.status in ("member", "administrator", "creator"):
            return True
        return member.status == "restricted" and bool(member.is_member)
    except Exception:
        logger.exception("Не удалось проверить подписку user_id=%s", user_id)
        return False


async def callback_has_access(callback: types.CallbackQuery) -> bool:
    if await is_subscribed(callback.from_user.id):
        return True

    await callback.answer(
        "Сначала подпишитесь на канал и проверьте подписку.",
        show_alert=True,
    )
    if callback.message:
        await callback.message.answer(
            "🔐 Для доступа к APHEX SHOP подпишитесь на канал:",
            reply_markup=subscription_keyboard(),
        )
    return False


async def show_menu(message: types.Message) -> None:
    await message.answer(
        "👋 Приветствуем в APHEX SHOP!\n\n"
        "💎 Здесь вы можете ознакомиться с предложением и оформить заказ.\n\n"
        "Выберите нужный раздел:",
        reply_markup=main_keyboard(),
    )


async def notify_admin(text: str) -> None:
    if ADMIN_ID is None:
        logger.info("ADMIN_ID не задан. Сообщение администратору не отправлено: %s", text)
        return
    try:
        await bot.send_message(ADMIN_ID, text, parse_mode="HTML")
    except Exception:
        logger.exception("Не удалось отправить сообщение администратору")


def order_status_label(status: str) -> str:
    labels = {
        "pending": "⏳ Ожидает оплаты",
        "expired": "⌛ Срок оплаты истёк",
        "paid": "✅ Оплачен администратором",
        "cancelled": "❌ Отменён",
    }
    return labels.get(status, status)


# ============================================================
# START И ПОДПИСКА
# ============================================================

@dp.message(CommandStart())
async def start(message: types.Message):
    payload = ""
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) == 2:
        payload = parts[1].strip()

    inviter_id = None
    if payload.startswith("ref_"):
        try:
            inviter_id = int(payload[4:])
        except ValueError:
            inviter_id = None

    register_user(message.from_user, inviter_id)
    user_states.pop(message.from_user.id, None)

    if await is_subscribed(message.from_user.id):
        await show_menu(message)
    else:
        await message.answer(
            "👋 Добро пожаловать в APHEX SHOP!\n\n"
            "🔐 Чтобы пользоваться ботом, подпишитесь на наш канал, "
            "а затем нажмите кнопку проверки.",
            reply_markup=subscription_keyboard(),
        )


@dp.callback_query(lambda c: c.data == "check")
async def check_subscription(callback: types.CallbackQuery):
    if await is_subscribed(callback.from_user.id):
        await callback.answer("✅ Подписка подтверждена!")
        if callback.message:
            await callback.message.edit_text(
                "✅ Подписка подтверждена!\n\nДобро пожаловать в APHEX SHOP."
            )
            await show_menu(callback.message)
    else:
        await callback.answer(
            "❌ Сначала подпишитесь на канал!",
            show_alert=True,
        )


# ============================================================
# ГЛАВНОЕ МЕНЮ И КАТАЛОГ
# ============================================================

@dp.callback_query(lambda c: c.data == "home")
async def home(callback: types.CallbackQuery):
    if not await callback_has_access(callback):
        return
    user_states.pop(callback.from_user.id, None)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(
            "👋 APHEX SHOP\n\nВы находитесь в главном меню. Выберите раздел:",
            reply_markup=main_keyboard(),
        )


@dp.callback_query(lambda c: c.data == "catalog")
async def catalog(callback: types.CallbackQuery):
    if not await callback_has_access(callback):
        return
    user_states.pop(callback.from_user.id, None)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(
            "💎 APHEX SHOP\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "✨ APHEX Ссылка\n\n"
            f"💎 Стоимость: {GRAM_PRICE} GRAM\n"
            f"💵 Стоимость: {USDT_PRICE} USDT\n\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "🛍 Выберите удобный способ оплаты:",
            reply_markup=catalog_keyboard(),
        )


# ============================================================
# ОФОРМЛЕНИЕ ЗАКАЗА
# ============================================================

@dp.callback_query(lambda c: c.data in ("pay_gram", "pay_usdt"))
async def create_payment_order(callback: types.CallbackQuery):
    if not await callback_has_access(callback):
        return

    if callback.data == "pay_gram":
        currency = "GRAM"
        amount = GRAM_PRICE
        wallet = GRAM_WALLET
    else:
        currency = "USDT"
        amount = USDT_PRICE
        wallet = USDT_WALLET

    order = create_order(callback.from_user.id, currency, amount, wallet)
    await callback.answer("🧾 Заказ создан!")

    order_number = int(order["order_number"])
    expires_at = int(order["expires_at"])
    expiry_text = time.strftime("%H:%M UTC", time.gmtime(expires_at))

    text = (
        f"🧾 <b>Заказ №{order_number} · APHEX</b>\n\n"
        f"💳 Способ оплаты: <b>{currency}</b>\n"
        f"💰 Сумма: <b>{amount} {currency}</b>\n\n"
        f"1️⃣ Переведите <b>{amount} {currency}</b> на кошелёк:\n\n"
        f"<code>{html.escape(wallet)}</code>\n\n"
        "2️⃣ В комментарии к переводу обязательно укажите:\n\n"
        f"<code>{PAYMENT_COMMENT}</code>\n\n"
        "⚠️ Без комментария платёж будет сложнее сопоставить с заказом.\n\n"
        "📋 Адрес и комментарий копируются кнопками ниже. Скопируйте их "
        "и вставьте в приложение кошелька перед отправкой.\n\n"
        f"⏳ Заказ ожидает оплату {ORDER_PAYMENT_MINUTES} минут.\n"
        f"🕒 Срок оплаты до: <b>{expiry_text}</b> (UTC).\n\n"
        "После проверки поступления платежа заказ будет подтверждён. "
        "Не отправляйте средства, пока не убедитесь, что выбранная сеть "
        "и нужный токен поддерживаются вашим кошельком."
    )

    if callback.message:
        await callback.message.edit_text(
            text,
            parse_mode="HTML",
            reply_markup=payment_keyboard(wallet, PAYMENT_COMMENT),
        )

    await notify_admin(
        "🆕 <b>Создан новый заказ</b>\n"
        f"Номер: <b>{order_number}</b>\n"
        f"Пользователь: <code>{callback.from_user.id}</code>\n"
        f"Сумма: <b>{amount} {currency}</b>\n"
        f"Комментарий: <code>{PAYMENT_COMMENT}</code>\n"
        "Статус: ожидает ручной проверки оплаты."
    )


# ============================================================
# МОИ ПОКУПКИ
# ============================================================

@dp.callback_query(lambda c: c.data == "purchases")
async def purchases(callback: types.CallbackQuery):
    if not await callback_has_access(callback):
        return
    await callback.answer()
    expire_old_orders()
    rows = get_user_orders(callback.from_user.id)

    if not rows:
        text = (
            "📦 <b>МОИ ПОКУПКИ</b>\n\n"
            "У вас пока нет заказов.\n"
            "Откройте каталог, чтобы посмотреть предложение APHEX."
        )
    else:
        lines = ["📦 <b>МОИ ПОКУПКИ</b>", ""]
        for order in rows:
            lines.append(
                f"🧾 Заказ №{order['order_number']} · {html.escape(order['product'])}\n"
                f"💰 {order['amount']} {html.escape(order['currency'])}\n"
                f"📌 {order_status_label(order['status'])}\n"
            )
        text = "\n".join(lines)

    if callback.message:
        await callback.message.edit_text(
            text,
            parse_mode="HTML",
            reply_markup=back_keyboard(),
        )


# ============================================================
# ПОДДЕРЖКА, ОТЗЫВЫ, ИДЕИ И СОТРУДНИЧЕСТВО
# ============================================================

async def start_text_form(callback: types.CallbackQuery, state: str, text: str):
    if not await callback_has_access(callback):
        return
    user_states[callback.from_user.id] = state
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(text, reply_markup=back_keyboard())


@dp.callback_query(lambda c: c.data == "support")
async def support(callback: types.CallbackQuery):
    await start_text_form(
        callback,
        "support",
        "💬 <b>ПОДДЕРЖКА APHEX SHOP</b>\n\n"
        "Опишите вопрос по заказу или работе бота одним сообщением.\n"
        "Обращение будет сохранено и отправлено администратору, "
        "если он настроен.",
    )


@dp.callback_query(lambda c: c.data == "reviews")
async def reviews(callback: types.CallbackQuery):
    if not await callback_has_access(callback):
        return
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(
            "⭐ <b>ОТЗЫВЫ APHEX SHOP</b>\n\n"
            "Спасибо за обратную связь! Здесь будут публиковаться отзывы.\n\n"
            "Вы уже взаимодействовали с магазином? Можете оставить свой отзыв.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="✍️ Оставить отзыв", callback_data="write_review")],
                [InlineKeyboardButton(text="⬅️ ГЛАВНОЕ МЕНЮ", callback_data="home")],
            ]),
        )


@dp.callback_query(lambda c: c.data == "write_review")
async def write_review(callback: types.CallbackQuery):
    await start_text_form(
        callback,
        "review",
        "⭐ <b>ВАШ ОТЗЫВ</b>\n\nНапишите отзыв одним сообщением. Спасибо!",
    )


@dp.callback_query(lambda c: c.data == "cooperation")
async def cooperation(callback: types.CallbackQuery):
    await start_text_form(
        callback,
        "cooperation",
        "🤝 <b>СОТРУДНИЧЕСТВО</b>\n\n"
        "Расскажите о вашем предложении по сотрудничеству одним сообщением.",
    )


@dp.callback_query(lambda c: c.data == "idea")
async def idea(callback: types.CallbackQuery):
    await start_text_form(
        callback,
        "idea",
        "💡 <b>ПРЕДЛОЖИТЬ ИДЕЮ</b>\n\n"
        "Поделитесь идеей, как улучшить APHEX SHOP. Напишите её одним сообщением.",
    )


@dp.callback_query(lambda c: c.data == "inviter")
async def inviter(callback: types.CallbackQuery):
    await start_text_form(
        callback,
        "inviter",
        "👥 <b>КТО ВАС ПРИГЛАСИЛ?</b>\n\n"
        "Укажите Telegram username пригласившего, например: <code>@username</code>.",
    )


@dp.message()
async def handle_user_text(message: types.Message):
    user_id = message.from_user.id
    state = user_states.get(user_id)
    if not state:
        return

    if not message.text:
        await message.answer("Пожалуйста, отправьте ответ обычным текстовым сообщением.")
        return

    body = message.text.strip()
    if not body:
        await message.answer("Сообщение пустое. Напишите текст и отправьте ещё раз.")
        return

    if state == "inviter":
        save_inviter_username(user_id, body[:100])
        await message.answer(
            f"✅ Информация сохранена: <code>{html.escape(body[:100])}</code>",
            parse_mode="HTML",
            reply_markup=main_keyboard(),
        )
    else:
        category_names = {
            "support": "Поддержка",
            "review": "Отзыв",
            "idea": "Идея",
            "cooperation": "Сотрудничество",
        }
        category = category_names.get(state, "Сообщение")
        save_inbox(user_id, category, body)

        username = f"@{message.from_user.username}" if message.from_user.username else "не указан"
        admin_text = (
            f"📩 <b>{category}</b>\n"
            f"Пользователь: {html.escape(username)}\n"
            f"ID: <code>{user_id}</code>\n\n"
            f"{html.escape(body[:3500])}"
        )
        await notify_admin(admin_text)

        if ADMIN_ID is None:
            response = (
                "✅ Сообщение сохранено.\n\n"
                "Администратор ещё не настроил получение обращений в Telegram."
            )
        else:
            response = "✅ Спасибо! Ваше сообщение отправлено администратору."

        await message.answer(response, reply_markup=main_keyboard())

    user_states.pop(user_id, None)


# ============================================================
# РЕФЕРАЛЬНАЯ СИСТЕМА
# ============================================================

@dp.callback_query(lambda c: c.data == "referral")
async def referral(callback: types.CallbackQuery):
    if not await callback_has_access(callback):
        return
    await callback.answer()

    me = await bot.get_me()
    link = f"https://t.me/{me.username}?start=ref_{callback.from_user.id}"
    invited_count = count_referrals(callback.from_user.id)

    if callback.message:
        await callback.message.edit_text(
            "👥 <b>РЕФЕРАЛЬНАЯ СИСТЕМА</b>\n\n"
            "Приглашайте друзей в APHEX SHOP по своей ссылке.\n\n"
            f"👤 Приглашено пользователей: <b>{invited_count}</b>\n\n"
            "🔗 Ваша персональная ссылка:\n"
            f"<code>{html.escape(link)}</code>\n\n"
            "Поделитесь ссылкой с друзьями.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(
                    text="📋 Скопировать ссылку",
                    copy_text=CopyTextButton(text=link),
                )],
                [InlineKeyboardButton(text="⬅️ ГЛАВНОЕ МЕНЮ", callback_data="home")],
            ]),
        )


# ============================================================
# АДМИНИСТРАТИВНЫЕ КОМАНДЫ
# ============================================================

@dp.message(Command("myid"))
async def show_my_id(message: types.Message):
    await message.answer(f"Ваш Telegram ID: <code>{message.from_user.id}</code>", parse_mode="HTML")


def is_admin(message: types.Message) -> bool:
    return ADMIN_ID is not None and message.from_user.id == ADMIN_ID


@dp.message(Command("orders"))
async def admin_orders(message: types.Message):
    if not is_admin(message):
        return

    rows = get_pending_orders()
    if not rows:
        await message.answer("📭 Сейчас нет заказов, ожидающих оплаты.")
        return

    lines = ["🧾 <b>ЗАКАЗЫ, ОЖИДАЮЩИЕ ОПЛАТЫ</b>", ""]
    for order in rows:
        lines.append(
            f"№{order['order_number']} — {order['amount']} {html.escape(order['currency'])}; "
            f"пользователь <code>{order['user_id']}</code>; "
            f"комментарий <code>{html.escape(order['payment_comment'])}</code>"
        )
    await message.answer("\n".join(lines), parse_mode="HTML")


@dp.message(Command("paid"))
async def admin_mark_paid(message: types.Message):
    if not is_admin(message):
        return

    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Использование: <code>/paid 822</code>", parse_mode="HTML")
        return

    order_number = int(parts[1])
    order = get_order(order_number)
    if order is None:
        await message.answer("Заказ с таким номером не найден.")
        return
    if order["status"] != "pending":
        await message.answer(f"У заказа №{order_number} статус: {order_status_label(order['status'])}.")
        return
    if time.time() > float(order["expires_at"]):
        update_order_status(order_number, "expired")
        await message.answer("Срок оплаты этого заказа истёк. Статус изменён.")
        return

    # Используй /paid ТОЛЬКО после самостоятельной проверки поступления средств.
    update_order_status(order_number, "paid")
    user_id = int(order["user_id"])

    if PRODUCT_LINK:
        delivery_keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔗 Получить APHEX", url=PRODUCT_LINK)]
        ])
        await bot.send_message(
            user_id,
            f"✅ Оплата заказа №{order_number} подтверждена!\n\n"
            "Спасибо за покупку APHEX SHOP. Ваша ссылка:",
            reply_markup=delivery_keyboard,
        )
        await message.answer(f"✅ Заказ №{order_number} отмечен оплаченным. Ссылка отправлена покупателю.")
    else:
        await bot.send_message(
            user_id,
            f"✅ Оплата заказа №{order_number} подтверждена.\n\n"
            "Ссылка на товар ещё не настроена. Обратитесь в поддержку для получения товара.",
        )
        await message.answer(
            f"✅ Заказ №{order_number} отмечен оплаченным, но PRODUCT_LINK не задан. "
            "Покупателю отправлено уведомление."
        )


@dp.message(Command("cancelorder"))
async def admin_cancel_order(message: types.Message):
    if not is_admin(message):
        return

    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Использование: <code>/cancelorder 822</code>", parse_mode="HTML")
        return

    order_number = int(parts[1])
    order = get_order(order_number)
    if order is None:
        await message.answer("Заказ не найден.")
        return
    if order["status"] != "pending":
        await message.answer("Отменить можно только заказ, ожидающий оплаты.")
        return

    update_order_status(order_number, "cancelled")
    await bot.send_message(
        int(order["user_id"]),
        f"❌ Заказ №{order_number} отменён администратором.",
    )
    await message.answer(f"Заказ №{order_number} отменён.")


# ============================================================
# ФОНОВОЕ ИСТЕЧЕНИЕ ЗАКАЗОВ И ЗАПУСК
# ============================================================

async def expiry_worker():
    while True:
        try:
            expire_old_orders()
        except Exception:
            logger.exception("Ошибка обновления просроченных заказов")
        await asyncio.sleep(30)


async def main():
    init_db()
    logger.info("APHEX SHOP bot started")
    if ADMIN_ID is None:
        logger.warning("ADMIN_ID не задан: обращения не будут пересылаться администратору")
    if not PRODUCT_LINK:
        logger.warning("PRODUCT_LINK не задан: автоматическая отправка товара после ручного подтверждения отключена")

    expiry_task = asyncio.create_task(expiry_worker())
    try:
        await dp.start_polling(bot)
    finally:
        expiry_task.cancel()
        try:
            await expiry_task
        except asyncio.CancelledError:
            pass
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
