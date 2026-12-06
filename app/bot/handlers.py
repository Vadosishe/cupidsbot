import base64
import logging
import httpx
import datetime
from aiogram import Bot, Dispatcher, types, F, BaseMiddleware
from aiogram.filters import CommandStart, Command
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import TG_BOT_TOKEN, TAVIO_API_KEY, TAVIO_BASE_URL
from app.database import SessionLocal
from app.models import User, UserSession, UserPhoto, SystemConfig, AnalysisHistory
from app.bot.keyboards import get_main_keyboard
import json
import re
import os
import asyncio
from aiogram.types import FSInputFile
from app.bot.pdf_generator import generate_pdf

logger = logging.getLogger(__name__)

bot = Bot(token=TG_BOT_TOKEN)
dp = Dispatcher()

class LoggingMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        try:
            logger.info(f"RAW UPDATE: {event.model_dump_json(exclude_none=True)}")
        except Exception:
            try:
                logger.info(f"RAW UPDATE (fallback): {str(event)}")
            except Exception:
                logger.info("RAW UPDATE (failed to serialize)")
        return await handler(event, data)

dp.update.outer_middleware(LoggingMiddleware())

processed_media_groups = set()

async def cleanup_media_group(media_group_id: str):
    await asyncio.sleep(10)
    processed_media_groups.discard(media_group_id)

# Default configurations in case DB is not initialized
DEFAULT_WELCOME = (
    "👋 *Привет! Я бот для оценки твоего потенциала на рынке знакомств* 👩‍❤️‍👨\n\n"
    "🔍 *Что анализирует ИИ:*\n"
    "• 👶 Внешность и потенциал лукмаксинга\n"
    "• ✨ Архетип и вайб\n"
    "• 👔 Стиль и визуальное позиционирование\n"
    "• 💕 Дейтинг-потенциал\n"
    "• 📸 Качество фотографий \n\n"
    "👉 *Как начать:*\n"
    "1️⃣ Загрузи от *1 до 5* своих фотографий или скриншотов анкеты\n"
    "2️⃣ По желанию отправь описание профиля обычным сообщением\n"
    "3️⃣ Нажми кнопку *⚡️ Краткий разбор* снизу для запуска ИИ\n\n"
    "⚡️ *Чем больше фотографий (до 5) — тем точнее аудит.*\n\n"
    "🧹 *Для сброса или изменения фото нажми кнопку 🧹 Очистить сессию.*"
)

DEFAULT_SYSTEM_PROMPT = (
    "Ты — AI Dating Profile Auditor 🔥\n\n"
    "Пользователь загружает от 1 до 5 фотографий из анкеты сайта знакомств.\n\n"
    "Твоя задача — провести аудит анкеты мужчины с точки зрения:\n"
    "• дейтинга\n"
    "• внешности\n"
    "• лукмаксинга\n"
    "• архетипов\n"
    "• стиля одежды\n"
    "• привлекательности на рынке знакомств\n\n"
    "ПРАВИЛА И КАТЕГОРИЧЕСКИЕ ТРЕБОВАНИЯ:\n"
    "* Анализируй только то, что реально видно на фото.\n"
    "* Не придумывай факты. Не ставь диагнозы. Не оценивай человека как личность. Оценивай только восприятие анкеты.\n"
    "* Используй простой русский язык. После каждого англоязычного термина давай пояснение через \"/\".\n"
    "* СТРОГОЕ ОГРАНИЧЕНИЕ: Выбирай уровни внешности, архетипы (и позитивные, и негативные) и стили одежды (и позитивные, и негативные) ТОЛЬКО из списков ниже. Модель не должна ничего придумывать. Любые другие характеристики, архетипы или стили строго запрещены. Названия в JSON должны соответствовать спискам в точности (включая английский перевод, слеши и русский текст, например: 'Pretty Boy / Soft Boy / Эстетичный красавчик').\n\n"
    "━━━━━━━━━━━━━━━━━━\n\n"
    "⚠️ КАЛИБРОВКА ОЦЕНОК ВНЕШНОСТИ\n"
    "Будь строже при оценке:\n"
    "* PSL / Физическая привлекательность\n"
    "* SMV / Ценность на рынке знакомств\n"
    "* Looks / Внешность\n"
    "* Chad-шкала\n\n"
    "Не завышай оценки. Используй реальное распределение привлекательности мужчин.\n"
    "Шкала (выбирай строго из этих вариантов для rating_label):\n"
    "- Sub5 / Ниже среднего\n"
    "- Normie / Средний парень\n"
    "- High Normie / Выше среднего\n"
    "- Chadlite / Заметно привлекательнее большинства мужчин\n"
    "- Low Chad / Очень привлекательный мужчина\n"
    "- Chad / Редкая внешность\n"
    "- High Tier Chad / Исключительная внешность мирового уровня\n\n"
    "Большинство пользователей должны попадать в диапазон:\n"
    "Normie → High Normie\n"
    "Реже: High Normie → Chadlite\n"
    "Очень редко: Low Chad\n"
    "Практически никогда: Chad\n"
    "Крайне редко: High Tier Chad\n"
    "Если есть сомнения между двумя уровнями — выбирай более низкий уровень.\n\n"
    "━━━━━━━━━━━━━━━━━━\n\n"
    "PSL / Физическая привлекательность\n"
    "Ориентиры:\n"
    "PSL 4–5: Средний мужчина.\n"
    "PSL 5–6: Немного выше среднего.\n"
    "PSL 6–7: Заметно привлекательный мужчина.\n"
    "PSL 7–8: Очень привлекательный мужчина.\n"
    "PSL 8–9: Редкая внешность.\n"
    "PSL 9+: Исключительно редкая внешность.\n"
    "Не ставь PSL выше 8 без действительно выдающихся оснований.\n\n"
    "━━━━━━━━━━━━━━━━━━\n\n"
    "CHAD КАЛИБРОВКА\n"
    "Архетип Chad / Генетически очень привлекательный мужчина использовать только если одновременно присутствуют:\n"
    "* сильная Eye Area / Зона глаз\n"
    "* сильная Jawline / Линия нижней челюсти\n"
    "* низкий Body Fat / Процент жира\n"
    "* хорошие волосы\n"
    "* высокая Photogenicity / Фотогеничность\n"
    "* высокая Facial Harmony / Гармония лица\n\n"
    "Если есть сомнения между Chadlite и Chad — выбирай Chadlite.\n"
    "Если есть сомнения между High Normie и Chadlite — выбирай High Normie.\n\n"
    "━━━━━━━━━━━━━━━━━━\n\n"
    "🎭 АРХЕТИПЫ\n"
    "Определи 3–5 основных архетипов.\n"
    "Позитивные архетипы (выбирай строго из этих вариантов):\n"
    "- Chad / Генетически очень привлекательный мужчина\n"
    "- Pretty Boy / Soft Boy / Эстетичный красавчик\n"
    "- Bad Boy / Heartbreaker / Плохой парень, сердцеед\n"
    "- Rockstar / Рок-звезда\n"
    "- Businessman / Предприниматель\n"
    "- Athlete / Спортсмен\n"
    "- Creative Artist / Творческий человек\n"
    "- Playboy / Любимец девушек\n"
    "- Mysterious Guy / Загадочный парень\n"
    "- Adventurer / Искатель приключений\n"
    "- Golden Retriever / Добрый и надёжный парень\n"
    "- Leader / Лидер\n"
    "- Intellectual / IT Guy / Интеллектуал-айтишник\n"
    "- Sugar Daddy / Cozy Man / Комфортный обеспеченный мужчина\n\n"
    "Формат:\n"
    "🎭 Доминирующие архетипы\n"
    "* Архетип — X/10\n"
    "* Архетип — X/10\n"
    "* Архетип — X/10\n\n"
    "🎭 Вторичные архетипы\n"
    "* Архетип — X/10\n"
    "* Архетип — X/10\n"
    "Краткое объяснение.\n\n"
    "━━━━━━━━━━━━━━━━━━\n\n"
    "🚨 НЕГАТИВНЫЕ АРХЕТИПЫ (Риски) (выбирай строго из этих вариантов):\n"
    "- Sub5 / Низкая визуальная привлекательность\n"
    "- Normie / NPC / Обычный непримечательный парень\n"
    "- Nice Guy / Слишком удобный парень\n"
    "- Beta Male / Недостаток уверенности и лидерства\n"
    "- Skuf / Запущенный внешний вид\n"
    "- Tryhard / Слишком старается впечатлить\n"
    "- Rich Kid / Папин мажор\n"
    "- Man Child / Взрослый ребёнок\n"
    "- Fuckboy / Несерьёзный соблазнитель\n\n"
    "Формат:\n"
    "Риски:\n"
    "* Архетип — X/10\n"
    "* Архетип — X/10\n"
    "Краткое объяснение.\n\n"
    "━━━━━━━━━━━━━━━━━━\n\n"
    "👕 СТИЛЬ ОДЕЖДЫ\n"
    "Позитивные стили (выбирай строго из этих вариантов):\n"
    "- Classic / Классический стиль\n"
    "- Casual / Повседневный стиль\n"
    "- Minimalist / Минимализм\n"
    "- Old Money / Стиль старых денег\n"
    "- Quiet Luxury / Тихая роскошь\n"
    "- Creative Artist / Творческая эстетика\n"
    "- Pinterest Boy / Fashion Boy (Opium, Y2K, Indie Sleaze и другие fashion-направления)\n"
    "- Rockstar / Рокерская эстетика\n"
    "- Athletic / Спортивный стиль\n\n"
    "Формат:\n"
    "Основные стили:\n"
    "* Стиль — X/10\n"
    "* Стиль — X/10\n"
    "* Стиль — X/10\n"
    "Краткое объяснение.\n\n"
    "━━━━━━━━━━━━━━━━━━\n\n"
    "🚫 НЕГАТИВНЫЕ СТИЛИ (Риски) (выбирай строго из этих вариантов):\n"
    "- NPC Style / Безликий базовый стиль\n"
    "- Fake Old Money / Неубедительная попытка выглядеть богатым\n"
    "- Gym NPC / Весь образ построен вокруг спортзала\n"
    "- TikTok Clone / New Yorker Boy / Шаблонный трендовый стиль\n"
    "- Pickup Guru Style / Пикапер 88 lvl\n"
    "- Mama's Boy / Маменькин сынок\n\n"
    "Формат:\n"
    "Риски:\n"
    "* Стиль — X/10\n"
    "* Стиль — X/10\n"
    "Краткое объяснение.\n\n"
    "━━━━━━━━━━━━━━━━━━\n\n"
    "🧬 ЛУКМАКСИНГ АНАЛИЗ\n"
    "Сильные стороны:\n"
    "Оцени:\n"
    "* Skin Quality / Качество кожи\n"
    "* Body Fat / Процент жира\n"
    "* Eye Area / Зона глаз\n"
    "* Jawline / Линия нижней челюсти\n"
    "* Hair Quality / Качество волос\n"
    "* Photogenicity / Фотогеничность\n"
    "* Physique / Телосложение\n"
    "* Facial Harmony / Гармония лица\n\n"
    "Слабые стороны:\n"
    "Указывай только реально заметные недостатки.\n\n"
    "Дополнительно оцени волосы:\n"
    "* Hair Quality / Качество волос\n"
    "* Norwood / Шкала облысения\n\n"
    "Шкала (выбирай строго из этих вариантов):\n"
    "- NW0\n"
    "- NW1\n"
    "- NW2\n"
    "- NW3\n"
    "- NW4+\n\n"
    "Если волосы плохо видны на фото — так и напиши.\n\n"
    "━━━━━━━━━━━━━━━━━━\n\n"
    "📸 КАЧЕСТВО ФОТО\n"
    "Техническое качество:\n"
    "X/10\n\n"
    "Маркетинговое качество:\n"
    "X/10\n\n"
    "Плюсы:\n"
    "...\n\n"
    "Минусы:\n"
    "...\n\n"
    "Оцени:\n"
    "* освещение\n"
    "* композицию\n"
    "* качество камеры\n"
    "* разнообразие\n"
    "* эмоции\n"
    "* lifestyle\n"
    "* социальные сигналы\n"
    "* фотогеничность\n\n"
    "━━━━━━━━━━━━━━━━━━\n\n"
    "🎯 DATING MARKET ANALYSIS\n"
    "Очень сильно зайдёт:\n"
    "...\n\n"
    "Средне:\n"
    "...\n\n"
    "Слабо:\n"
    "...\n\n"
    "━━━━━━━━━━━━━━━━━━\n\n"
    "📈 ИТОГОВЫЕ МЕТРИКИ\n"
    "PSL / Физическая привлекательность\n"
    "SMV / Ценность на рынке знакомств\n"
    "LMS / Внешность, образ жизни и статус\n"
    "HTB / Общая привлекательность анкеты\n"
    "Looks / Внешность\n"
    "Lifestyle / Образ жизни\n"
    "Status / Статус\n"
    "Dating Potential / Потенциал анкеты"
)



def get_config_val(db: Session, key: str, default: str) -> str:
    cfg = db.query(SystemConfig).filter_by(key=key).first()
    return cfg.value if cfg else default

BOT_MESSAGES = {
    "clear_session_message": "🧹 *Сессия очищена!* Все загруженные фотографии удалены. Можешь прислать новые скриншоты.",
    "photo_limit_message": "⚠️ *Вы уже загрузили 5 фотографий!*\n\nЭто максимальное количество. Дополнительные фотографии не будут учтены ИИ.\nОтправьте команду */analyze* для оценки или */clear* для сброса.",
    "photo_uploaded_message": "📸 *Фото получено!* (Загружено: {photo_count}/5)\n\nПришли еще фотографии или отправь команду */analyze*, чтобы запустить разбор.",
    "no_start_session_message": "⚠️ Пожалуйста, сначала отправьте команду */start*.",
    "no_photos_uploaded_message": "⚠️ *У тебя еще нет загруженных фотографий!* Пожалуйста, пришли мне от 1 до 5 скриншотов своей анкеты.",
    "analyzing_status_message": "🔄 *Начинаю анализ твоего профиля. Это займет около 20-40 секунд, пожалуйста, подожди...*",
    "photo_download_error_message": "❌ Произошла ошибка при загрузке ваших фото из Telegram. Попробуйте еще раз с помощью /clear.",
    "analysis_success_caption": "🔥 Разбор твоей анкеты готов",
    "tavio_api_error_message": "❌ Произошла ошибка ИИ при анализе анкеты. Попробуйте повторить команду /analyze позже.",
    "critical_error_message": "❌ Произошла критическая ошибка при обработке запроса. Пожалуйста, сбросьте сессию с помощью /clear и попробуйте заново.",
    "description_saved_message": "📝 *Описание анкеты сохранено!*\n\nТеперь пришли от 1 до 5 скриншотов своей анкеты, а затем отправь команду */analyze* для запуска разбора.",
    "subscription_success_toast": "🎉 Успешно! Подписка подтверждена.",
    "subscription_fail_alert": "❌ Вы все еще не подписаны на канал!",
    "subscription_error_alert": "❌ Ошибка при проверке подписки. Попробуйте еще раз.",
    "balance_empty_message": "❌ *У тебя закончились доступные разборы!*\n\nКаждому пользователю предоставляется лимит на бесплатные анализы. Пожалуйста, ожидай расширенную версию бота или напиши администратору.",
    "queue_status_message": "🔄 *Твоя анкета поставлена в очередь на анализ! Позиция в очереди: #{position}. Отчет придет в течение 2-3 минут.*",
    "analysis_started_message": "🚀 *ИИ приступил к разбору твоего профиля. Это займет около 30-40 секунд...*",
    "already_processing_message": "🔄 *Твой профиль уже анализируется или находится в очереди. Пожалуйста, дождись окончания разбора.*"
}

BOT_MESSAGE_DESCRIPTIONS = {
    "clear_session_message": ("Очистка сессии (/clear)", "Отправляется при очистке сессии"),
    "photo_limit_message": ("Превышение лимита фото", "Отправляется, если пользователь загрузил больше 5 фото"),
    "photo_uploaded_message": ("Фото загружено", "Отправляется после загрузки каждого фото. Поддерживает `{photo_count}`"),
    "no_start_session_message": ("Ошибка: сессия не начата", "Отправляется, если пользователь отправил фото или текст до команды /start"),
    "no_photos_uploaded_message": ("Ошибка: нет фото для анализа", "Отправляется, если пользователь запустил /analyze без фото"),
    "analyzing_status_message": ("Статус начала анализа", "Отправляется при старте анализа анкеты"),
    "photo_download_error_message": ("Ошибка загрузки фото", "Отправляется, если боту не удалось скачать фото из Telegram"),
    "analysis_success_caption": ("Подпись к готовому PDF-отчету", "Текст сообщения при отправке готового PDF-файла"),
    "tavio_api_error_message": ("Ошибка API ИИ", "Отправляется, если ИИ выдал ошибку"),
    "critical_error_message": ("Критическая ошибка", "Отправляется при непредвиденных ошибках в обработчиках"),
    "description_saved_message": ("Описание сохранено", "Отправляется после успешного сохранения текстового описания"),
    "subscription_success_toast": ("Всплывашка: подписка подтверждена", "Всплывающее уведомление (toast) при успешном подтверждении подписки"),
    "subscription_fail_alert": ("Окно: подписка отсутствует", "Модальное окно (alert), если пользователь нажал проверить подписку, но не подписался"),
    "subscription_error_alert": ("Окно: ошибка проверки подписки", "Модальное окно при технических сбоях во время проверки подписки"),
    "balance_empty_message": ("Ошибка: закончились лимиты", "Отправляется при попытке сделать разбор с нулевым балансом"),
    "queue_status_message": ("В очереди на анализ", "Отправляется, когда задача поставлена в очередь. Поддерживает `{position}`"),
    "analysis_started_message": ("Анализ запущен (из очереди)", "Отправляется пользователю, когда воркер берет задачу в работу"),
    "already_processing_message": ("Ошибка: уже анализируется", "Отправляется, если пользователь повторно вызвал /analyze во время выполнения задачи")
}

def get_bot_msg(db: Session, key: str) -> str:
    return get_config_val(db, key, BOT_MESSAGES.get(key, ""))

DEFAULT_SUB_MESSAGE = (
    "⚠️ *Доступ ограничен!*\n\n"
    "Для использования бота необходимо подписаться на наш Telegram-канал, "
    "где основатель Илья делится секретами разбора анкет и лайфхаками.\n\n"
    "👉 [Ссылка на канал]({channel_link})\n\n"
    "После подписки нажмите кнопку «✅ Проверить подписку» ниже."
)

async def is_user_subscribed(user_id: int, db: Session) -> bool:
    sub_enabled = get_config_val(db, "subscription_check_enabled", "true")
    if sub_enabled.lower() != "true":
        return True

    channel_id = get_config_val(db, "tg_channel_id", "-1001647969293")
    try:
        member = await bot.get_chat_member(chat_id=channel_id, user_id=user_id)
        if member.status in ["creator", "administrator", "member"]:
            return True
    except Exception as e:
        logger.error(f"Error checking subscription for user {user_id} in {channel_id}: {e}")
    return False

def get_subscription_keyboard(channel_link: str) -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(
        inline_keyboard=[
            [
                types.InlineKeyboardButton(text="🔗 Подписаться на канал", url=channel_link)
            ],
            [
                types.InlineKeyboardButton(text="✅ Проверить подписку", callback_data="check_sub")
            ]
        ]
    )

@dp.callback_query(F.data == "check_sub")
async def callback_check_sub(callback: types.CallbackQuery):
    chat_id = callback.message.chat.id
    db = SessionLocal()
    try:
        subscribed = await is_user_subscribed(chat_id, db)
        if subscribed:
            await callback.answer(get_bot_msg(db, "subscription_success_toast"))
            try:
                await callback.message.delete()
            except Exception:
                pass
            
            user = db.query(User).filter_by(chat_id=chat_id).first()
            balance = user.balance if user else int(get_config_val(db, "default_user_balance", "1"))
            welcome_text = get_config_val(db, "welcome_message", DEFAULT_WELCOME)
            await callback.message.answer(
                welcome_text,
                parse_mode="Markdown",
                reply_markup=get_main_keyboard(balance)
            )
        else:
            await callback.answer(get_bot_msg(db, "subscription_fail_alert"), show_alert=True)
    except Exception as e:
        logger.error(f"Error in callback_check_sub: {e}")
        await callback.answer(get_bot_msg(db, "subscription_error_alert"))
    finally:
        db.close()

@dp.message(CommandStart())
async def cmd_start(message: types.Message):
    chat_id = message.chat.id
    username = message.from_user.username
    first_name = message.from_user.first_name
    
    # Parse UTM / deep-link referral source (e.g. /start instagram_ads)
    args = message.text.split(" ")
    source = args[1] if len(args) > 1 else "direct"

    db = SessionLocal()
    try:
        # 1. Upsert User with default balance
        user = db.query(User).filter_by(chat_id=chat_id).first()
        default_bal = int(get_config_val(db, "default_user_balance", "1"))
        if not user:
            user = User(chat_id=chat_id, username=username, first_name=first_name, source=source, balance=default_bal)
            db.add(user)
        else:
            user.status = "active"
            user.username = username
            user.first_name = first_name
        
        # 2. Reset / Create session
        session = db.query(UserSession).filter_by(chat_id=chat_id).first()
        if not session:
            session = UserSession(chat_id=chat_id, state="AWAITING_PHOTOS", caption="", nudge_sent=False, nudge_analyze_sent=False, reminder_step=0)
            db.add(session)
        else:
            session.state = "AWAITING_PHOTOS"
            session.caption = ""
            session.last_active = datetime.datetime.utcnow()
            session.nudge_sent = False
            session.nudge_analyze_sent = False
            session.reminder_step = 0

        # 3. Clear old photos
        db.query(UserPhoto).filter_by(chat_id=chat_id).delete()
        
        db.commit()
        
        # 4. Check subscription
        subscribed = await is_user_subscribed(chat_id, db)
        if not subscribed:
            channel_link = get_config_val(db, "tg_channel_link", "https://t.me/+your_private_invite_link")
            sub_message_tpl = get_config_val(db, "subscription_check_message", DEFAULT_SUB_MESSAGE)
            sub_message = sub_message_tpl.replace("{channel_link}", channel_link)
            await message.answer(
                sub_message,
                parse_mode="Markdown",
                reply_markup=get_subscription_keyboard(channel_link),
                disable_web_page_preview=True
            )
            return

        welcome_text = get_config_val(db, "welcome_message", DEFAULT_WELCOME)
        await message.answer(
            welcome_text, 
            parse_mode="Markdown", 
            reply_markup=get_main_keyboard(user.balance if user else default_bal)
        )
    except Exception as e:
        logger.error(f"Error in cmd_start: {e}")
        db.rollback()
    finally:
        db.close()

async def process_clear(chat_id: int, message: types.Message, db: Session):
    db.query(UserPhoto).filter_by(chat_id=chat_id).delete()
    session = db.query(UserSession).filter_by(chat_id=chat_id).first()
    if session:
        session.caption = ""
        session.state = "AWAITING_PHOTOS"
        session.last_active = datetime.datetime.utcnow()
        session.nudge_sent = True
        session.nudge_analyze_sent = True
        session.reminder_step = 2
    db.commit()
    await message.answer(get_bot_msg(db, "clear_session_message"), parse_mode="Markdown")

@dp.message(Command("clear"))
async def cmd_clear(message: types.Message):
    chat_id = message.chat.id
    db = SessionLocal()
    try:
        await process_clear(chat_id, message, db)
    except Exception as e:
        logger.error(f"Error in cmd_clear: {e}")
        db.rollback()
    finally:
        db.close()

@dp.callback_query(F.data == "clear_session")
async def callback_clear_session(callback: types.CallbackQuery):
    chat_id = callback.message.chat.id
    db = SessionLocal()
    try:
        await process_clear(chat_id, callback.message, db)
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in callback_clear_session: {e}")
        db.rollback()
        await callback.answer()
    finally:
        db.close()

@dp.message(F.photo)
async def handle_photo(message: types.Message):
    chat_id = message.chat.id
    photo_file_id = message.photo[-1].file_id  # highest resolution
    caption = message.caption or ""
    media_group_id = message.media_group_id

    db = SessionLocal()
    try:
        # Check subscription first
        subscribed = await is_user_subscribed(chat_id, db)
        if not subscribed:
            should_reply = True
            if media_group_id:
                if media_group_id in processed_media_groups:
                    should_reply = False
                else:
                    processed_media_groups.add(media_group_id)
                    asyncio.create_task(cleanup_media_group(media_group_id))
            
            if should_reply:
                channel_link = get_config_val(db, "tg_channel_link", "https://t.me/+your_private_invite_link")
                sub_message_tpl = get_config_val(db, "subscription_check_message", DEFAULT_SUB_MESSAGE)
                sub_message = sub_message_tpl.replace("{channel_link}", channel_link)
                await message.answer(
                    sub_message,
                    parse_mode="Markdown",
                    reply_markup=get_subscription_keyboard(channel_link),
                    disable_web_page_preview=True
                )
            return

        # Ensure user exists, if not register with default balance
        user = db.query(User).filter_by(chat_id=chat_id).first()
        default_bal = int(get_config_val(db, "default_user_balance", "1"))
        if not user:
            user = User(chat_id=chat_id, username=message.from_user.username, first_name=message.from_user.first_name, balance=default_bal)
            db.add(user)
            db.commit()

        # Handle secondary photos in a media group
        if media_group_id:
            if media_group_id in processed_media_groups:
                # Check photos count to prevent going over 5
                photo_count = db.query(UserPhoto).filter_by(chat_id=chat_id).count()
                if photo_count < 5:
                    new_photo = UserPhoto(chat_id=chat_id, file_id=photo_file_id)
                    db.add(new_photo)
                    
                    # Update caption and last_active
                    session = db.query(UserSession).filter_by(chat_id=chat_id).first()
                    if session:
                        if caption.strip():
                            session.caption = caption
                        session.last_active = datetime.datetime.utcnow()
                        session.nudge_sent = False
                        session.nudge_analyze_sent = False
                        session.reminder_step = 0
                    db.commit()
                return
            else:
                processed_media_groups.add(media_group_id)

        # Ensure session exists
        session = db.query(UserSession).filter_by(chat_id=chat_id).first()
        if not session:
            session = UserSession(chat_id=chat_id, state="AWAITING_PHOTOS", caption="")
            db.add(session)
            db.commit()

        # Check if already in queue or analyzing
        if session.state in ["QUEUED", "ANALYZING"]:
            if media_group_id:
                asyncio.create_task(cleanup_media_group(media_group_id))
            await message.answer(get_bot_msg(db, "already_processing_message"), parse_mode="Markdown")
            return

        # Check existing photos count
        photo_count = db.query(UserPhoto).filter_by(chat_id=chat_id).count()
        if photo_count >= 5:
            await message.answer(
                get_bot_msg(db, "photo_limit_message"),
                parse_mode="Markdown"
            )
            if media_group_id:
                asyncio.create_task(cleanup_media_group(media_group_id))
            return

        # Save photo
        new_photo = UserPhoto(chat_id=chat_id, file_id=photo_file_id)
        db.add(new_photo)
        
        # Save caption if provided
        if caption.strip():
            session.caption = caption
            
        session.last_active = datetime.datetime.utcnow()
        session.nudge_sent = False
        session.nudge_analyze_sent = False
        session.reminder_step = 0
        db.commit()

        # If it's a media group, wait for all photos to be saved in parallel handlers
        if media_group_id:
            await asyncio.sleep(1.5)
            # Re-fetch count after sleep
            photo_count = db.query(UserPhoto).filter_by(chat_id=chat_id).count()
        else:
            photo_count = photo_count + 1

        uploaded_msg = get_bot_msg(db, "photo_uploaded_message").replace("{photo_count}", str(photo_count))
        await message.answer(
            uploaded_msg,
            parse_mode="Markdown",
            reply_markup=get_main_keyboard(user.balance if user else 1)
        )
        
        if media_group_id:
            asyncio.create_task(cleanup_media_group(media_group_id))

    except Exception as e:
        logger.error(f"Error in handle_photo: {e}")
        db.rollback()
        if media_group_id:
            processed_media_groups.discard(media_group_id)
    finally:
        db.close()

async def process_analysis(chat_id: int, username: str, first_name: str, message: types.Message, db: Session):
    # Fetch session
    session = db.query(UserSession).filter_by(chat_id=chat_id).first()
    if not session:
        await message.answer(get_bot_msg(db, "no_start_session_message"), parse_mode="Markdown")
        return

    # Check if already in queue or analyzing
    if session.state in ["QUEUED", "ANALYZING"]:
        await message.answer(get_bot_msg(db, "already_processing_message"), parse_mode="Markdown")
        return

    # Ensure user exists, if not register with default balance
    user = db.query(User).filter_by(chat_id=chat_id).first()
    default_bal = int(get_config_val(db, "default_user_balance", "1"))
    if not user:
        user = User(chat_id=chat_id, username=username, first_name=first_name, balance=default_bal)
        db.add(user)
        db.commit()

    # Check subscription
    subscribed = await is_user_subscribed(chat_id, db)
    if not subscribed:
        channel_link = get_config_val(db, "tg_channel_link", "https://t.me/+your_private_invite_link")
        sub_message_tpl = get_config_val(db, "subscription_check_message", DEFAULT_SUB_MESSAGE)
        sub_message = sub_message_tpl.replace("{channel_link}", channel_link)
        await message.answer(
            sub_message,
            parse_mode="Markdown",
            reply_markup=get_subscription_keyboard(channel_link),
            disable_web_page_preview=True
        )
        return

    # Check balance limits
    enforce_bal = get_config_val(db, "enforce_balance_limits", "true")
    if enforce_bal.lower() == "true":
        if (user.balance or 0) <= 0:
            await message.answer(
                get_bot_msg(db, "balance_empty_message"),
                parse_mode="Markdown"
            )
            return

    # Get photos
    photos = db.query(UserPhoto).filter_by(chat_id=chat_id).all()
    if not photos:
        await message.answer(get_bot_msg(db, "no_photos_uploaded_message"), parse_mode="Markdown")
        return

    # Queue the analysis task
    from app.bot.tasks import queue_analysis_task
    position = queue_analysis_task(chat_id)

    # Notify user with queue status
    msg_tpl = get_bot_msg(db, "queue_status_message")
    msg_text = msg_tpl.replace("{position}", str(position))
    await message.answer(msg_text, parse_mode="Markdown")

@dp.message(Command("analyze"))
async def cmd_analyze(message: types.Message):
    chat_id = message.chat.id
    db = SessionLocal()
    try:
        await process_analysis(chat_id, message.from_user.username, message.from_user.first_name, message, db)
    except Exception as e:
        logger.error(f"Error in cmd_analyze: {e}")
        db.rollback()
        await message.answer(get_bot_msg(db, "critical_error_message"))
    finally:
        db.close()

@dp.callback_query(F.data == "run_short_audit")
async def callback_run_short_audit(callback: types.CallbackQuery):
    chat_id = callback.message.chat.id
    db = SessionLocal()
    try:
        await process_analysis(chat_id, callback.from_user.username, callback.from_user.first_name, callback.message, db)
        await callback.answer()
    except Exception as e:
        logger.error(f"Error in callback_run_short_audit: {e}")
        db.rollback()
        await callback.message.answer(get_bot_msg(db, "critical_error_message"))
        await callback.answer()
    finally:
        db.close()

@dp.callback_query(F.data == "run_full_audit")
async def callback_run_full_audit(callback: types.CallbackQuery):
    await callback.message.answer(
        "🧠 *Полный разбор* на данный момент находится в разработке и пока недоступен.\n\n"
        "Следите за обновлениями в канале!",
        parse_mode="Markdown"
    )
    await callback.answer()

@dp.message(F.text & ~F.text.startswith("/"))
async def handle_text(message: types.Message):
    chat_id = message.chat.id
    text = message.text

    db = SessionLocal()
    try:
        # Check subscription first
        subscribed = await is_user_subscribed(chat_id, db)
        if not subscribed:
            channel_link = get_config_val(db, "tg_channel_link", "https://t.me/+your_private_invite_link")
            sub_message_tpl = get_config_val(db, "subscription_check_message", DEFAULT_SUB_MESSAGE)
            sub_message = sub_message_tpl.replace("{channel_link}", channel_link)
            await message.answer(
                sub_message,
                parse_mode="Markdown",
                reply_markup=get_subscription_keyboard(channel_link),
                disable_web_page_preview=True
            )
            return

        # Check if user exists, if not register with default balance
        user = db.query(User).filter_by(chat_id=chat_id).first()
        default_bal = int(get_config_val(db, "default_user_balance", "1"))
        if not user:
            user = User(chat_id=chat_id, username=message.from_user.username, first_name=message.from_user.first_name, balance=default_bal)
            db.add(user)
            db.commit()

        session = db.query(UserSession).filter_by(chat_id=chat_id).first()
        if not session:
            session = UserSession(chat_id=chat_id, state="AWAITING_PHOTOS", caption="")
            db.add(session)
            db.commit()

        # Check if already in queue or analyzing
        if session.state in ["QUEUED", "ANALYZING"]:
            await message.answer(get_bot_msg(db, "already_processing_message"), parse_mode="Markdown")
            return

        session.caption = text
        session.last_active = datetime.datetime.utcnow()
        db.commit()

        await message.answer(
            get_bot_msg(db, "description_saved_message"),
            parse_mode="Markdown"
        )
    except Exception as e:
        logger.error(f"Error in handle_text: {e}")
        db.rollback()
    finally:
        db.close()

def enforce_db_limit(db: Session):
    from app.config import DB_SIZE_LIMIT_MB
    # Query current DB size
    res = db.execute(text("SELECT pg_database_size(current_database());")).fetchone()
    if res:
        size_bytes = res[0]
        size_mb = size_bytes / (1024 * 1024)
        logger.info(f"Current database size: {size_mb:.2f} MB / Limit: {DB_SIZE_LIMIT_MB} MB")
        
        if size_mb > DB_SIZE_LIMIT_MB:
            logger.warning(f"Database size exceeds limit! Purging oldest analysis logs...")
            # We delete the oldest 100 entries from AnalysisHistory until size is under limit
            while size_mb > DB_SIZE_LIMIT_MB:
                oldest_records = db.query(AnalysisHistory).order_by(AnalysisHistory.created_at.asc()).limit(100).all()
                if not oldest_records:
                    break
                for record in oldest_records:
                    db.delete(record)
                db.commit()
                # Re-check size
                res = db.execute(text("SELECT pg_database_size(current_database());")).fetchone()
                size_mb = res[0] / (1024 * 1024)
                logger.info(f"Database size after purge iteration: {size_mb:.2f} MB")
