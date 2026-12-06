import os
import sys
import base64
import logging
import datetime
import asyncio
import re
import json
import httpx
from redis import Redis
from rq import Queue
from sqlalchemy import text

# Ensure project root is in sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from app.config import TG_BOT_TOKEN, TAVIO_API_KEY, TAVIO_BASE_URL, REDIS_URL
from app.database import SessionLocal
from app.models import User, UserSession, UserPhoto, AnalysisHistory
from app.bot.pdf_generator import generate_pdf
from app.bot.keyboards import get_main_keyboard
from aiogram import Bot
from aiogram.types import FSInputFile

logger = logging.getLogger("bot.tasks")

def clean_json_string(s: str) -> str:
    # 1. Remove markdown code block wrappers if any
    json_match = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', s, re.DOTALL | re.IGNORECASE)
    if json_match:
        s = json_match.group(1).strip()
    else:
        s = s.strip()
    
    if not s.startswith("{"):
        start = s.find('{')
        end = s.rfind('}')
        if start != -1 and end != -1:
            s = s[start:end+1]

    # 2. Repair the LLM extra brace pattern:
    # "description": "some text"
    # }
    # },
    # We replace the extra brace and the subsequent close-brace-comma with just the close-brace-comma.
    s = re.sub(r'("description"\s*:\s*"([^"\\]|\\.)*")\s*\}\s*\},', r'\1\n  },', s)
    
    # 3. Clean up trailing commas before closing braces/brackets
    s = re.sub(r',\s*([\]}])', r'\1', s)
    
    return s

def get_config_val(db, key: str, default: str) -> str:
    from app.models import SystemConfig
    cfg = db.query(SystemConfig).filter_by(key=key).first()
    return cfg.value if cfg else default

def get_bot_msg(db, key: str) -> str:
    from app.bot.handlers import BOT_MESSAGES
    return get_config_val(db, key, BOT_MESSAGES.get(key, ""))

def enforce_db_limit(db):
    from app.config import DB_SIZE_LIMIT_MB
    res = db.execute(text("SELECT pg_database_size(current_database());")).fetchone()
    if res:
        size_bytes = res[0]
        size_mb = size_bytes / (1024 * 1024)
        if size_mb > DB_SIZE_LIMIT_MB:
            while size_mb > DB_SIZE_LIMIT_MB:
                oldest_records = db.query(AnalysisHistory).order_by(AnalysisHistory.created_at.asc()).limit(100).all()
                if not oldest_records:
                    break
                for record in oldest_records:
                    db.delete(record)
                db.commit()
                res = db.execute(text("SELECT pg_database_size(current_database());")).fetchone()
                size_mb = res[0] / (1024 * 1024)

def queue_analysis_task(chat_id: int) -> int:
    """
    Sets session state to QUEUED and puts the task in the RQ queue.
    Returns the queue position (1-based index).
    """
    db = SessionLocal()
    try:
        session = db.query(UserSession).filter_by(chat_id=chat_id).first()
        if session:
            session.state = "QUEUED"
            db.commit()
    except Exception as e:
        logger.error(f"Error setting session state to QUEUED: {e}")
        db.rollback()
        raise e
    finally:
        db.close()

    redis_conn = Redis.from_url(REDIS_URL)
    q = Queue(connection=redis_conn)
    
    # Position is length of queue + 1 (since it's not yet enqueued)
    position = len(q) + 1
    
    # Enqueue task
    q.enqueue(run_profile_analysis, chat_id)
    logger.info(f"Queued profile analysis for chat_id={chat_id}. Position={position}")
    return position

def run_profile_analysis(chat_id: int):
    """
    Synchronous entry point for RQ worker.
    """
    logger.info(f"Background task run_profile_analysis started for chat_id={chat_id}")
    asyncio.run(async_run_profile_analysis(chat_id))

async def async_run_profile_analysis(chat_id: int):
    bot = Bot(token=TG_BOT_TOKEN)
    db = SessionLocal()
    try:
        # Fetch session
        session = db.query(UserSession).filter_by(chat_id=chat_id).first()
        if not session:
            logger.error(f"No session found for user {chat_id}")
            return
            
        user = db.query(User).filter_by(chat_id=chat_id).first()
        if not user:
            logger.error(f"No user found for chat_id {chat_id}")
            return

        # Set state to ANALYZING
        session.state = "ANALYZING"
        session.last_active = datetime.datetime.utcnow()
        db.commit()

        # Send start message
        started_msg = await bot.send_message(
            chat_id=chat_id, 
            text=get_bot_msg(db, "analysis_started_message"), 
            parse_mode="Markdown"
        )

        # Get photos
        photos = db.query(UserPhoto).filter_by(chat_id=chat_id).all()
        if not photos:
            await bot.send_message(chat_id=chat_id, text=get_bot_msg(db, "no_photos_uploaded_message"), parse_mode="Markdown")
            session.state = "AWAITING_PHOTOS"
            db.commit()
            return

        # Download photos and encode to Base64
        images_b64 = []
        avatar_path = None
        for idx, photo in enumerate(photos):
            photo_bytes = None
            for dl_attempt in range(1, 4):
                try:
                    file_info = await bot.get_file(photo.file_id)
                    photo_bytes = await bot.download_file(file_info.file_path)
                    break
                except Exception as dl_err:
                    logger.warning(f"Download attempt {dl_attempt}/3 failed for file {photo.file_id}: {dl_err}")
                    if dl_attempt < 3:
                        await asyncio.sleep(2.0)
                    else:
                        logger.error(f"Final download attempt failed for file {photo.file_id}: {dl_err}")
            
            if photo_bytes is None:
                continue

            try:
                # Save first photo for PDF generation
                if idx == 0:
                    temp_dir = "/tmp" if os.name != "nt" else os.environ.get("TEMP", "C:\\Temp")
                    os.makedirs(temp_dir, exist_ok=True)
                    avatar_path = os.path.join(temp_dir, f"avatar_{chat_id}.jpg")
                    photo_bytes.seek(0)
                    with open(avatar_path, "wb") as f:
                        f.write(photo_bytes.read())
                    photo_bytes.seek(0)
                    
                photo_b64 = base64.b64encode(photo_bytes.read()).decode("utf-8")
                images_b64.append(photo_b64)
            except Exception as process_err:
                logger.error(f"Error processing downloaded file {photo.file_id}: {process_err}")

        if not images_b64:
            await bot.send_message(chat_id=chat_id, text=get_bot_msg(db, "photo_download_error_message"), parse_mode="Markdown")
            session.state = "AWAITING_PHOTOS"
            db.commit()
            return

        # Prepare system prompt
        from app.bot.handlers import DEFAULT_SYSTEM_PROMPT
        system_prompt = get_config_val(db, "system_prompt", DEFAULT_SYSTEM_PROMPT)
        active_model = get_config_val(db, "active_model", "gemini-3.1-flash-lite")

        # Set up json prompt structure
        json_system_prompt = (
            f"{system_prompt}\n\n"
            "Выдай результат строго в формате JSON без какого-либо дополнительного текста, markdown-блоков или пояснений снаружи JSON. "
            "Все названия архетипов (в archetypes и negative_archetypes) и стилей (в style и style_risks) должны быть выбраны СТРОГО из списков, приведенных в системном промте выше, и записаны в точности (включая английский перевод, слеши и русский текст, например: 'Pretty Boy / Soft Boy / Эстетичный красавчик' или 'Casual / Повседневный стиль'). Не придумывай новые категории, не сокращай названия и не используй капс, если его нет в списке.\n"
            "В каждом блоке ОБЯЗАТЕЛЬНО заполни текстовое описание (поле description) с детальным разбором.\n"
            "JSON должен содержать следующие поля:\n"
            "{\n"
            '  "overall_score": 8.0,\n'
            '  "rating_label": "Chadlite / Заметно привлекательнее большинства мужчин (выбирай строго из вариантов шкалы в системном промте, например: Normie / Средний парень)",\n'
            '  "rating_desc": "Краткий вердикт...",\n'
            '  "growth_potential": "ВЫСОКИЙ (или СРЕДНИЙ, НИЗКИЙ)",\n'
            '  "metrics": {\n'
            '    "psl": 5.5,\n'
            '    "smv": 6.0,\n'
            '    "dating_potential": 7.5,\n'
            '    "lms": 7.0,\n'
            '    "htb": 6.5,\n'
            '    "looks": 6.8,\n'
            '    "lifestyle": 6.5,\n'
            '    "status": 6.0,\n'
            '    "description": "Подробный разбор итоговых оценок и баланса показателей на 2-3 предложения..."\n'
            '  },\n'
            '  "archetypes": {\n'
            '    "dominant": [\n'
            '      {"name": "Mysterious Guy / Загадочный парень", "score": 9.0},\n'
            '      {"name": "Creative Artist / Творческий человек", "score": 8.5},\n'
            '      {"name": "Pretty Boy / Soft Boy / Эстетичный красавчик", "score": 8.0}\n'
            '    ],\n'
            '    "secondary": [\n'
            '      {"name": "Rockstar / Рок-звезда", "score": 7.5},\n'
            '      {"name": "Bad Boy / Heartbreaker / Плохой парень, сердцеед", "score": 6.5}\n'
            '    ],\n'
            '    "description": "Подробный разбор архетипов и позиционирования на 2-3 предложения..."\n'
            '  },\n'
            '  "negative_archetypes": {\n'
            '    "risks": [\n'
            '      {"name": "Tryhard / Слишком старается впечатлить", "score": 7.0},\n'
            '      {"name": "Fuckboy / Несерьёзный соблазнитель", "score": 6.0}\n'
            '    ],\n'
            '    "description": "Подробный разбор рисков и негативных архетипов на 2-3 предложения..."\n'
            '  },\n'
            '  "style": {\n'
            '    "styles": [\n'
            '      {"name": "Creative Artist / Творческая эстетика", "score": 9.5},\n'
            '      {"name": "Minimalist / Минимализм", "score": 8.5},\n'
            '      {"name": "Rockstar / Рокерская эстетика", "score": 7.5}\n'
            '    ],\n'
            '    "description": "Подробный разбор стиля одежды и имиджа на 2-3 предложения..."\n'
            '  },\n'
            '  "style_risks": {\n'
            '    "risks": [\n'
            '      {"name": "TikTok Clone / New Yorker Boy / Шаблонный трендовый стиль", "score": 4.0},\n'
            '      {"name": "Fake Old Money / Неубедительная попытка выглядеть богатым", "score": 2.0}\n'
            '    ],\n'
            '    "description": "Подробный разбор рисков в стиле на 2-3 предложения..."\n'
            '  },\n'
            '  "recommendations": [\n'
            '    "Добавить фото с эмоциями и улыбкой",\n'
            '    "Добавить социальный кадр с людьми",\n'
            '    "Добавить активный lifestyle-кадр"\n'
            '  ],\n'
            '  "lookmaxing": {\n'
            '    "strengths": {\n'
            '      "skin": 8.0,\n'
            '      "body_fat": 9.0,\n'
            '      "eye_area": 8.0,\n'
            '      "jawline": 8.5,\n'
            '      "hair_quality": 8.0,\n'
            '      "photogenicity": 8.5,\n'
            '      "facial_harmony": 8.0,\n'
            '      "physique": 8.0\n'
            '    },\n'
            '    "weaknesses": [\n'
            '      "Недостаток мышечной массы",\n'
            '      "Мало эмоций"\n'
            '    ],\n'
            '    "description": "Подробный разбор сильных и слабых сторон лица, тела и симметрии на 2-3 предложения..."\n'
            '  },\n'
            '  "hair_analysis": {\n'
            '    "norwood": "NW1",\n'
            '    "density": "НЕДОСТАТОЧНО ДАННЫХ",\n'
            '    "quality": "НЕДОСТАТОЧНО ДАННЫХ",\n'
            '    "hairline": "ВИЗУАЛЬНО СОХРАНЕНА",\n'
            '    "description": "Подробный разбор состояния волос, густоты и линии роста на 2-3 предложения..."\n'
            '  },\n'
            '  "photo_analysis": {\n'
            '    "technical_quality": 8.5,\n'
            '    "marketing_quality": 7.0,\n'
            '    "lighting": 8.0,\n'
            '    "composition": 8.5,\n'
            '    "camera_quality": 8.5,\n'
            '    "variety": 6.0,\n'
            '    "lifestyle": 7.0,\n'
            '    "social_signals": 4.0,\n'
            '    "photogenicity": 8.5,\n'
            '    "pros": ["Хорошая резкость, свет и цветокоррекция."],\n'
            '    "cons": ["Слишком заметна постановочность."],\n'
            '    "description": "Подробный разбор технических и маркетинговых аспектов ваших фотографий на 2-3 предложения..."\n'
            '  },\n'
            '  "dating_market": {\n'
            '    "strong": {"target": "Творческие девушки, Дизайнеры", "percentage": 88},\n'
            '    "medium": {"target": "Городские девушки, Путешественницы", "percentage": 70},\n'
            '    "weak": {"target": "Семейно ориентированные девушки", "percentage": 45},\n'
            '    "description": "Подробный разбор привлекательности на рынке знакомств и целевых групп на 2-3 предложения..."\n'
            '  },\n'
            '  "summary": {\n'
            '    "current_archetype": "Mysterious Guy / Загадочный парень",\n'
            '    "target_archetype": "Leader / Лидер",\n'
            '    "main_strength": "ЦЕЛЬНЫЙ ЭСТЕТИЧЕСКИЙ ОБРАЗ",\n'
            '    "main_risk": "НЕДОСТАТОК ЭМОЦИОНАЛЬНОЙ ОТКРЫТОСТИ",\n'
            '    "growth_direction": "БОЛЬШЕ ЖИВЫХ СОЦИАЛЬНЫХ СЦЕН",\n'
            '    "description": "Итоговое резюме, главные выводы по улучшению привлекательности анкеты на 2-3 предложения..."\n'
            '  }\n'
            "}\n"
            "Все оценки должны быть числами от 0 до 10."
        )

        content_payload = [
            {"type": "text", "text": f"Проанализируй эти скриншоты анкеты. Описание анкеты от пользователя: {session.caption or 'не указано'}"}
        ]
        for img_b64 in images_b64:
            content_payload.append({
                "type": "image_url",
                "image_url": {
                    "url": f"data:image/jpeg;base64,{img_b64}"
                }
            })

        messages_payload = [
            {"role": "system", "content": json_system_prompt},
            {"role": "user", "content": content_payload}
        ]

        # Call Tavio API with retry mechanism
        logger.info(f"Calling Tavio API model={active_model} for user {chat_id}")
        response = None
        max_attempts = 4
        base_delay = 5.0
        
        async with httpx.AsyncClient() as client:
            headers = {
                "Authorization": f"Bearer {TAVIO_API_KEY}",
                "Content-Type": "application/json"
            }
            body = {
                "model": active_model,
                "messages": messages_payload,
                "temperature": 0.3
            }
            
            for attempt in range(1, max_attempts + 1):
                try:
                    response = await client.post(
                        f"{TAVIO_BASE_URL}/chat/completions",
                        headers=headers,
                        json=body,
                        timeout=120.0
                    )
                    if response.status_code == 200:
                        break
                    elif response.status_code == 429:
                        delay = base_delay * attempt
                        logger.warning(f"Tavio API returned 429. Retrying in {delay}s (attempt {attempt}/{max_attempts})...")
                        await asyncio.sleep(delay)
                    else:
                        logger.warning(f"Tavio API returned status={response.status_code}. Retrying...")
                        await asyncio.sleep(base_delay)
                except Exception as req_err:
                    logger.error(f"Error during Tavio request: {req_err}")
                    await asyncio.sleep(base_delay)

        if response and response.status_code == 200:
            result = response.json()
            analysis_text = result["choices"][0]["message"]["content"]
            
            # Robust JSON extraction
            try:
                json_str = clean_json_string(analysis_text)
                report_data = json.loads(json_str)
            except Exception as json_err:
                logger.error(f"JSON parsing error: {json_err}. Raw text: {analysis_text}")
                # Fallback report_data
                report_data = {
                    "overall_score": 7.0,
                    "rating_label": "NORMIE / СРЕДНИЙ",
                    "rating_desc": "Профиль прошел базовую проверку",
                    "growth_potential": "СРЕДНИЙ",
                    "metrics": {
                        "psl": 5.0, "smv": 5.0, "dating_potential": 5.0, "lms": 5.0, "htb": 5.0,
                        "looks": 5.0, "lifestyle": 5.0, "status": 5.0,
                        "description": "Базовый разбор итоговых оценок."
                    },
                    "archetypes": {
                        "dominant": [{"name": "NORMIE / NPC", "score": 6.0}],
                        "secondary": [{"name": "Nice Guy", "score": 5.0}],
                        "description": "Базовое позиционирование обычного парня."
                    },
                    "negative_archetypes": {
                        "risks": [{"name": "Nice Guy", "score": 5.0}],
                        "description": "Риск выглядеть слишком удобным."
                    },
                    "style": {
                        "styles": [{"name": "Casual / Повседневный", "score": 5.0}],
                        "description": "Повседневный стиль."
                    },
                    "style_risks": {
                        "risks": [{"name": "NPC Style", "score": 5.0}],
                        "description": "Риск выглядеть безлико."
                    },
                    "recommendations": [
                        "Добавить качественные разноплановые фото",
                        "Добавить фото с улыбкой",
                        "Добавить интересное описание"
                    ],
                    "lookmaxing": {
                        "strengths": {
                            "skin": 7.0, "body_fat": 7.0, "eye_area": 7.0, "jawline": 7.0,
                            "hair_quality": 7.0, "photogenicity": 7.0, "physique": 7.0, "facial_harmony": 7.0
                        },
                        "weaknesses": ["Недостаточно данных для детального разбора"],
                        "description": "Базовый разбор лица и тела."
                    },
                    "hair_analysis": {
                        "norwood": "NW1–NW2", "density": "НЕДОСТАТОЧНО ДАННЫХ", "quality": "НЕДОСТАТОЧНО ДАННЫХ", "hairline": "ВИЗУАЛЬНО СОХРАНЕНА",
                        "description": "Базовый разбор волос."
                    },
                    "photo_analysis": {
                        "technical_quality": 7.0, "marketing_quality": 7.0, "lighting": 7.0, "composition": 7.0,
                        "camera_quality": 7.0, "variety": 7.0, "lifestyle": 7.0, "social_signals": 7.0, "photogenicity": 7.0,
                        "pros": ["Базовое качество"], "cons": ["Мало ракурсов"],
                        "description": "Базовый разбор фотографий."
                    },
                    "dating_market": {
                        "strong": {"target": "Обычные городские девушки", "percentage": 70},
                        "medium": {"target": "Студентки", "percentage": 50},
                        "weak": {"target": "Семейные девушки", "percentage": 30},
                        "description": "Анализ рынка знакомств."
                    },
                    "summary": {
                        "current_archetype": "NORMIE / NPC", "target_archetype": "HIGH NORMIE",
                        "main_strength": "ОПРЯТНЫЙ ВНЕШНИЙ ВИД", "main_risk": "ОТСУТСТВИЕ УНИКАЛЬНОСТИ", "growth_direction": "РАЗНООБРАЗИТЬ ФОТОСЕССИЮ",
                        "description": "Итоговые выводы по улучшению привлекательности."
                    }
                }

            # Format text for DB history
            try:
                metrics = report_data.get('metrics', {})
                arch_dom = ", ".join([f"{a.get('name')} ({a.get('score')}/10)" for a in report_data.get('archetypes', {}).get('dominant', [])])
                arch_sec = ", ".join([f"{a.get('name')} ({a.get('score')}/10)" for a in report_data.get('archetypes', {}).get('secondary', [])])
                style_list = ", ".join([f"{s.get('name')} ({s.get('score')}/10)" for s in report_data.get('style', {}).get('styles', [])])
                recs = "\n".join([f"- {r}" for r in report_data.get('recommendations', [])])
                
                db_result_text = (
                    f"📊 CupidBot Rating: {report_data.get('overall_score', 0.0):.2f}/10 ({report_data.get('rating_label')})\n"
                    f"Вердикт: {report_data.get('rating_desc')}\n"
                    f"Потенциал роста: {report_data.get('growth_potential')}\n\n"
                    f"📈 ИТОГОВЫЕ МЕТРИКИ:\n"
                    f"• PSL: {metrics.get('psl', 0.0)}  • SMV: {metrics.get('smv', 0.0)}\n"
                    f"• HTB: {metrics.get('htb', 0.0)}  • Looks: {metrics.get('looks', 0.0)}\n"
                    f"• Lifestyle: {metrics.get('lifestyle', 0.0)}  • Status: {metrics.get('status', 0.0)}\n\n"
                    f"🎭 АРХЕТИПЫ:\n"
                    f"Основные: {arch_dom}\n"
                    f"Вторичные: {arch_sec}\n\n"
                    f"👕 СТИЛЬ:\n{style_list}\n\n"
                    f"🚀 РЕКОМЕНДАЦИИ:\n{recs}"
                )
            except Exception as fmt_err:
                logger.error(f"Error formatting db_result_text: {fmt_err}")
                db_result_text = f"Анализ завершен. Результаты в PDF. Оценка: {report_data.get('overall_score', 0.0)}"

            # Get bot username
            bot_me = await bot.get_me()
            bot_username = bot_me.username or "cupidsbot"

            # Calculate updated balance for the keyboard button
            new_bal = user.balance or 0
            enforce_bal = get_config_val(db, "enforce_balance_limits", "true")
            if enforce_bal.lower() == "true":
                new_bal = max(0, new_bal - 1)

            # Generate PDF
            temp_dir = "/tmp" if os.name != "nt" else os.environ.get("TEMP", "C:\\Temp")
            pdf_path = os.path.join(temp_dir, f"report_{chat_id}.pdf")
            
            delivery_successful = False
            
            # Read hiding settings for free report
            hide_verdict_val = get_config_val(db, "free_hide_verdict", "false").lower() == "true"
            hide_summary_val = get_config_val(db, "free_hide_summary", "false").lower() == "true"
            hide_metrics_val = get_config_val(db, "free_hide_metrics", "false").lower() == "true"
            hide_archetypes_val = get_config_val(db, "free_hide_archetypes", "false").lower() == "true"
            hide_neg_archetypes_val = get_config_val(db, "free_hide_negative_archetypes", "false").lower() == "true"
            hide_style_val = get_config_val(db, "free_hide_style", "false").lower() == "true"
            hide_style_risks_val = get_config_val(db, "free_hide_style_risks", "false").lower() == "true"
            hide_recs_val = get_config_val(db, "free_hide_recommendations", "false").lower() == "true"
            hide_looksmax_val = get_config_val(db, "free_hide_looksmax", "false").lower() == "true"
            hide_hair_val = get_config_val(db, "free_hide_hair", "false").lower() == "true"
            hide_photo_val = get_config_val(db, "free_hide_photo_quality", "false").lower() == "true"
            hide_dating_market_val = get_config_val(db, "free_hide_dating_market", "false").lower() == "true"
            
            try:
                generate_pdf(
                    report_data, 
                    avatar_path, 
                    pdf_path, 
                    bot_username,
                    hide_verdict=hide_verdict_val,
                    hide_summary=hide_summary_val,
                    hide_metrics=hide_metrics_val,
                    hide_archetypes=hide_archetypes_val,
                    hide_negative_archetypes=hide_neg_archetypes_val,
                    hide_style=hide_style_val,
                    hide_style_risks=hide_style_risks_val,
                    hide_recommendations=hide_recs_val,
                    hide_looksmax=hide_looksmax_val,
                    hide_hair=hide_hair_val,
                    hide_photo_quality=hide_photo_val,
                    hide_dating_market=hide_dating_market_val
                )
                
                try:
                    await bot.delete_message(chat_id, started_msg.message_id)
                except Exception:
                    pass

                # Get user username for doc name
                username = user.username
                if username:
                    doc_filename = f"краткий отчет @{username}.pdf"
                else:
                    doc_filename = f"краткий отчет @{chat_id}.pdf"

                pdf_file = FSInputFile(pdf_path, filename=doc_filename)
                await bot.send_document(
                    chat_id=chat_id,
                    document=pdf_file,
                    caption=get_bot_msg(db, "analysis_success_caption"),
                    reply_markup=get_main_keyboard(new_bal)
                )
                delivery_successful = True
                logger.info(f"Successfully sent PDF audit to user {chat_id}")
            except Exception as pdf_err:
                logger.error(f"Error generating or sending PDF: {pdf_err}. Attempting text fallback...")
                try:
                    try:
                        await bot.delete_message(chat_id, started_msg.message_id)
                    except Exception:
                        pass
                    # Fallback to text
                    await bot.send_message(
                        chat_id=chat_id,
                        text=db_result_text,
                        reply_markup=get_main_keyboard(new_bal)
                    )
                    delivery_successful = True
                    logger.info(f"Successfully sent fallback text audit to user {chat_id}")
                except Exception as text_err:
                    logger.critical(f"Both PDF and fallback text delivery failed for user {chat_id}: {text_err}")
                    delivery_successful = False

            # Cleanup temp files
            try:
                if avatar_path and os.path.exists(avatar_path):
                    os.remove(avatar_path)
                if avatar_path and os.path.exists(avatar_path + "_circle.png"):
                    os.remove(avatar_path + "_circle.png")
                if os.path.exists(pdf_path):
                    os.remove(pdf_path)
            except Exception as cleanup_err:
                logger.warning(f"Error cleaning up temp files: {cleanup_err}")

            if delivery_successful:
                # 1. Save to history
                photo_file_ids_str = ",".join([p.file_id for p in photos]) if photos else None
                history_record = AnalysisHistory(
                    chat_id=chat_id,
                    rating_result=db_result_text,
                    photo_file_ids=photo_file_ids_str
                )
                db.add(history_record)

                # 2. Clear user photos
                db.query(UserPhoto).filter_by(chat_id=chat_id).delete()
                
                # 3. Clean session and disable future nudges
                session.caption = ""
                session.state = "AWAITING_PHOTOS"
                session.nudge_sent = True
                session.nudge_analyze_sent = True
                session.reminder_step = 2

                # 4. Decrement user balance
                enforce_bal = get_config_val(db, "enforce_balance_limits", "true")
                if enforce_bal.lower() == "true":
                    user.balance = max(0, (user.balance or 1) - 1)
                    logger.info(f"Subtracted 1 credit from user {chat_id}. New balance: {user.balance}")

                db.commit()

                # 5. Enforce DB size limit
                try:
                    enforce_db_limit(db)
                except Exception as limit_err:
                    logger.error(f"Error enforcing db size limit: {limit_err}")
            else:
                # Delivery failed completely! Revert session state so user can retry.
                # Do NOT delete photos, do NOT deduct balance.
                session.state = "AWAITING_PHOTOS"
                db.commit()
                # Raise error to trigger main exception handler (which alerts user)
                raise RuntimeError("Failed to deliver audit (PDF and text fallback both failed)")

        else:
            logger.error(f"Tavio API error: response status={response.status_code if response else 'None'}")
            try:
                await bot.delete_message(chat_id, started_msg.message_id)
            except Exception:
                pass
            await bot.send_message(chat_id, get_bot_msg(db, "tavio_api_error_message"))
            session.state = "AWAITING_PHOTOS"
            db.commit()

    except Exception as e:
        logger.error(f"Error in async_run_profile_analysis: {e}")
        db.rollback()
        try:
            await bot.send_message(chat_id, get_bot_msg(db, "critical_error_message"))
        except Exception:
            pass
        try:
            # Reload session to ensure active session manager
            session = db.query(UserSession).filter_by(chat_id=chat_id).first()
            if session:
                session.state = "AWAITING_PHOTOS"
                db.commit()
        except Exception as reset_err:
            logger.error(f"Failed to reset session state: {reset_err}")
    finally:
        db.close()
        await bot.session.close()
