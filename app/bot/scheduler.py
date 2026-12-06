import asyncio
import datetime
import logging
from sqlalchemy.orm import Session
from app.database import SessionLocal
from app.models import User, UserSession, UserPhoto
from app.bot.handlers import bot

logger = logging.getLogger(__name__)

async def start_scheduler():
    logger.info("Starting background reminders scheduler...")
    while True:
        try:
            await asyncio.sleep(1800)  # run every 30 minutes
            await check_reminders()
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Error in scheduler loop: {e}")

from app.models import User, UserSession, UserPhoto, SystemConfig

DEFAULT_NUDGE1_TEXT = (
    "😊 *Привет, {name}!* Ты запустил оценку анкеты, но еще не прислал фотографии.\n\n"
    "Загрузи от 1 до 5 скриншотов своей анкеты/профиля, чтобы получить разбор от ИИ!"
)
DEFAULT_NUDGE2_TEXT = (
    "📈 *Привет!* У тебя уже загружено {photo_count} фото.\n\n"
    "Отправь команду */analyze*, чтобы запустить ИИ и получить детальный аудит профиля!"
)

import random
import os
from aiogram.types import FSInputFile

def get_config_val(db: Session, key: str, default: str) -> str:
    cfg = db.query(SystemConfig).filter_by(key=key).first()
    return cfg.value if cfg else default

def get_random_meme(db: Session) -> tuple[FSInputFile | str | None, bool]:
    """
    Returns (meme, is_url)
    If is_url is True, the first element is a URL string.
    If is_url is False, it's an FSInputFile (local file).
    If no memes are found, returns (None, False).
    """
    # 1. Try local memes directory first
    local_dir = "app/static/memes"
    if os.path.exists(local_dir):
        try:
            files = [f for f in os.listdir(local_dir) if f.lower().endswith(('.png', '.jpg', '.jpeg', '.gif'))]
            if files:
                picked = random.choice(files)
                return FSInputFile(os.path.join(local_dir, picked)), False
        except Exception as e:
            logger.error(f"Error reading local memes directory: {e}")

    # 2. Try configured meme URLs/IDs
    cfg_pool = get_config_val(db, "meme_pool", "")
    if cfg_pool.strip():
        urls = [u.strip() for u in cfg_pool.split(",") if u.strip()]
        if urls:
            return random.choice(urls), True

    return None, False

async def check_reminders():
    db = SessionLocal()
    try:
        # Check if reminders are enabled globally
        reminders_enabled = get_config_val(db, "reminders_enabled", "true")
        if reminders_enabled.lower() != "true":
            logger.info("Auto nudges / reminders are globally disabled.")
            return

        now = datetime.datetime.utcnow()
        
        # 1. Nudge 1: Clicked /start, but sent no photos
        nudge1_hours = int(get_config_val(db, "nudge1_hours", "2"))
        nudge1_text_tpl = get_config_val(db, "nudge1_text", DEFAULT_NUDGE1_TEXT)
        nudge1_time = now - datetime.timedelta(hours=nudge1_hours)
        
        nudge1_sessions = db.query(UserSession).filter(
            UserSession.state == "AWAITING_PHOTOS",
            UserSession.nudge_sent == False,
            UserSession.reminder_step == 0,
            UserSession.last_active < nudge1_time
        ).all()
        
        for sess in nudge1_sessions:
            # Check if has photos
            photo_count = db.query(UserPhoto).filter_by(chat_id=sess.chat_id).count()
            if photo_count == 0:
                user = db.query(User).filter_by(chat_id=sess.chat_id).first()
                if user and user.status == "active":
                    try:
                        name = user.first_name or "друг"
                        message_text = nudge1_text_tpl.replace("{name}", name)
                        
                        # Try to send a meme
                        meme, is_url = get_random_meme(db)
                        if meme:
                            try:
                                await bot.send_photo(sess.chat_id, meme, caption=message_text, parse_mode="Markdown")
                                logger.info(f"Sent nudge 1 with meme to chat_id={sess.chat_id}")
                            except Exception as photo_err:
                                logger.warning(f"Could not send meme nudge 1 to {sess.chat_id}: {photo_err}. Falling back to text.")
                                await bot.send_message(sess.chat_id, message_text, parse_mode="Markdown")
                        else:
                            await bot.send_message(sess.chat_id, message_text, parse_mode="Markdown")
                            logger.info(f"Sent nudge 1 text fallback to chat_id={sess.chat_id}")
                    except Exception as send_err:
                        logger.warning(f"Could not send nudge 1 to {sess.chat_id}: {send_err}")
                        if "blocked" in str(send_err).lower() or "kicked" in str(send_err).lower():
                            user.status = "unsubscribed"
                    
                    # Update flags so we never send it again in this state
                    sess.nudge_sent = True
                    sess.reminder_step = 1
                    sess.last_active = now
            else:
                # User already has photos, skip Nudge 1 and advance to step 1
                sess.nudge_sent = True
                sess.reminder_step = 1
        db.commit()

        # 2. Nudge 2: Uploaded photos, but didn't run /analyze
        nudge2_hours = int(get_config_val(db, "nudge2_hours", "4"))
        nudge2_text_tpl = get_config_val(db, "nudge2_text", DEFAULT_NUDGE2_TEXT)
        nudge2_time = now - datetime.timedelta(hours=nudge2_hours)
        
        nudge2_sessions = db.query(UserSession).filter(
            UserSession.state == "AWAITING_PHOTOS",
            UserSession.nudge_analyze_sent == False,
            UserSession.reminder_step < 2,
            UserSession.last_active < nudge2_time
        ).all()
        
        for sess in nudge2_sessions:
            # Check if has photos
            photo_count = db.query(UserPhoto).filter_by(chat_id=sess.chat_id).count()
            if photo_count > 0:
                user = db.query(User).filter_by(chat_id=sess.chat_id).first()
                if user and user.status == "active":
                    try:
                        message_text = nudge2_text_tpl.replace("{photo_count}", str(photo_count))
                        
                        # Try to send a meme
                        meme, is_url = get_random_meme(db)
                        if meme:
                            try:
                                await bot.send_photo(sess.chat_id, meme, caption=message_text, parse_mode="Markdown")
                                logger.info(f"Sent nudge 2 with meme to chat_id={sess.chat_id}")
                            except Exception as photo_err:
                                logger.warning(f"Could not send meme nudge 2 to {sess.chat_id}: {photo_err}. Falling back to text.")
                                await bot.send_message(sess.chat_id, message_text, parse_mode="Markdown")
                        else:
                            await bot.send_message(sess.chat_id, message_text, parse_mode="Markdown")
                            logger.info(f"Sent nudge 2 text fallback to chat_id={sess.chat_id}")
                    except Exception as send_err:
                        logger.warning(f"Could not send nudge 2 to {sess.chat_id}: {send_err}")
                        if "blocked" in str(send_err).lower() or "kicked" in str(send_err).lower():
                            user.status = "unsubscribed"
                    
                    # Update flags so we never send it again in this state
                    sess.nudge_analyze_sent = True
                    sess.reminder_step = 2
                    sess.last_active = now
            else:
                # User has no photos but nudge 1 already fired or skipped.
                # Mark as step 2 so we don't query this session anymore.
                sess.nudge_analyze_sent = True
                sess.reminder_step = 2
        db.commit()

    except Exception as e:
        logger.error(f"Error checking reminders: {e}")
        db.rollback()
    finally:
        db.close()
