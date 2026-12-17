
import asyncio
import os

from aiogram import Bot, Dispatcher, types
from aiogram.filters import CommandStart
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

TOKEN = os.getenv("BOT_TOKEN")
CHANNEL = "@aphexshoplink"

bot = Bot(token=TOKEN)
dp = Dispatcher()


def get_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="📢 Подписаться на канал",
            url="https://t.me/aphexshoplink"
        )],
        [InlineKeyboardButton(
            text="✅ Проверить подписку",
            callback_data="check"
        )]
    ])


@dp.message(CommandStart())
async def start(message: types.Message):
    await message.answer(
        "👋 Добро пожаловать!\n\n"
        "Чтобы пользоваться ботом, подпишись на наш канал!",
        reply_markup=get_keyboard()
    )


@dp.callback_query(lambda c: c.data == "check")
async def check_subscription(callback: types.CallbackQuery):
    try:
        member = await bot.get_chat_member(
            CHANNEL,
            callback.from_user.id
        )

        if member.status in ("member", "administrator", "creator"):
            await callback.message.edit_text(
                "✅ Подписка подтверждена!\n\n"
                "Добро пожаловать! 🎉"
            )
        else:
            await callback.answer(
                "❌ Сначала подпишись на канал!",
                show_alert=True
            )

    except Exception:
        await callback.answer(
            "Не удалось проверить подписку. Попробуй позже.",
            show_alert=True
        )


async def main():
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN не задан")

    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
