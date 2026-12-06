from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

def get_main_keyboard(balance: int = 1):
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=f"⚡️ Краткий разбор ({balance})", callback_data="run_short_audit", style="primary"),
                InlineKeyboardButton(text="🧠 Полный разбор (0)", callback_data="run_full_audit", style="success")
            ],
            [
                InlineKeyboardButton(text="🧹 Очистить сессию", callback_data="clear_session", style="danger")
            ]
        ]
    )
    return keyboard


