import asyncio
import logging
import datetime
import httpx
from typing import Optional
from fastapi import APIRouter, Request, Depends, Form, HTTPException, status, BackgroundTasks, UploadFile, File
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, text, cast, String
from sqlalchemy.orm import Session
import bcrypt

from app.database import get_db, SessionLocal
from app.models import Admin, User, UserSession, UserPhoto, AnalysisHistory, SystemConfig, PromptHistory, Broadcast
from app.config import SUPER_ADMIN_EMAIL, SUPER_ADMIN_PASSWORD, TAVIO_API_KEY, TAVIO_BASE_URL
from app.bot.handlers import bot, DEFAULT_SUB_MESSAGE

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/admin")
templates = Jinja2Templates(directory="app/admin/templates")

# Helper to verify password
def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        return bcrypt.checkpw(
            plain_password.encode('utf-8'),
            hashed_password.encode('utf-8')
        )
    except Exception:
        return False

# Helper to hash password
def get_password_hash(password: str) -> str:
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(password.encode('utf-8'), salt).decode('utf-8')

# Dependency to get current admin from cookie session
def get_current_admin(request: Request, db: Session = Depends(get_db)) -> Admin:
    email = request.cookies.get("admin_email")
    if not email:
        raise HTTPException(
            status_code=status.HTTP_307_TEMPORARY_REDIRECT,
            headers={"Location": "/admin/login"}
        )
    admin = db.query(Admin).filter_by(email=email).first()
    if not admin:
        raise HTTPException(
            status_code=status.HTTP_307_TEMPORARY_REDIRECT,
            headers={"Location": "/admin/login"}
        )
    return admin

# Seed superadmin if not exists
def seed_super_admin():
    db = SessionLocal()
    try:
        super_admin = db.query(Admin).filter_by(email=SUPER_ADMIN_EMAIL).first()
        if not super_admin:
            logger.info("Seeding super admin from environment...")
            hashed_pwd = get_password_hash(SUPER_ADMIN_PASSWORD)
            super_admin = Admin(
                email=SUPER_ADMIN_EMAIL,
                password_hash=hashed_pwd,
                role="super_admin"
            )
            db.add(super_admin)
            db.commit()
    except Exception as e:
        logger.error(f"Error seeding super admin: {e}")
        db.rollback()
    finally:
        db.close()

@router.get("", response_class=RedirectResponse)
@router.get("/", response_class=RedirectResponse)
async def redirect_admin():
    return RedirectResponse(url="/admin/dashboard")

@router.get("/login", response_class=HTMLResponse)
async def login_get(request: Request, error: Optional[str] = None):
    return templates.TemplateResponse("login.html", {"request": request, "error": error})

@router.post("/login")
async def login_post(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db)
):
    admin = db.query(Admin).filter_by(email=email).first()
    if not admin or not verify_password(password, admin.password_hash):
        return RedirectResponse(
            url="/admin/login?error=Неверный email или пароль", 
            status_code=status.HTTP_303_SEE_OTHER
        )
    
    response = RedirectResponse(url="/admin/dashboard", status_code=status.HTTP_303_SEE_OTHER)
    response.set_cookie(key="admin_email", value=email, path="/")
    return response

@router.get("/logout")
async def logout():
    response = RedirectResponse(url="/admin/login", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(key="admin_email", path="/")
    return response

@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard_get(request: Request, admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    # Statistics
    total_users = db.query(User).count()
    active_users = db.query(User).filter_by(status="active").count()
    unsubscribed_users = db.query(User).filter_by(status="unsubscribed").count()
    total_analyses = db.query(AnalysisHistory).count()
    
    # Traffic sources
    sources_data = db.query(User.source, func.count(User.chat_id)).group_by(User.source).all()
    sources = {s[0]: s[1] for s in sources_data}
    
    # Database size
    res = db.execute(text("SELECT pg_database_size(current_database());")).fetchone()
    db_size_mb = res[0] / (1024 * 1024) if res else 0.0

    # Fetch Tavio API balance
    tavio_balance = None
    tavio_credits = None
    tavio_error = None
    if TAVIO_API_KEY:
        try:
            async with httpx.AsyncClient() as client:
                headers = {"Authorization": f"Bearer {TAVIO_API_KEY}"}
                resp = await client.get(f"{TAVIO_BASE_URL}/me", headers=headers, timeout=4.0)
                if resp.status_code == 200:
                    data = resp.json()
                    if data.get("success") and "data" in data:
                        billing = data["data"].get("billing", {})
                        tavio_balance = billing.get("balance_usd")
                        tavio_credits = billing.get("total_credits_available")
                else:
                    tavio_error = f"Ошибка API: {resp.status_code}"
        except Exception as e:
            logger.error(f"Error fetching Tavio balance: {e}")
            tavio_error = "Таймаут подключения"
    else:
        tavio_error = "Ключ API отсутствует"

    return templates.TemplateResponse(
        "dashboard.html", 
        {
            "request": request, 
            "admin": admin,
            "total_users": total_users,
            "active_users": active_users,
            "unsubscribed_users": unsubscribed_users,
            "total_analyses": total_analyses,
            "sources": sources,
            "db_size_mb": f"{db_size_mb:.2f}",
            "tavio_balance": tavio_balance,
            "tavio_credits": tavio_credits,
            "tavio_error": tavio_error
        }
    )

@router.get("/config", response_class=HTMLResponse)
async def config_get(
    request: Request, 
    admin: Admin = Depends(get_current_admin), 
    db: Session = Depends(get_db)
):
    import os
    from app.bot.handlers import DEFAULT_WELCOME, DEFAULT_SYSTEM_PROMPT, BOT_MESSAGE_DESCRIPTIONS, BOT_MESSAGES
    from app.bot.scheduler import DEFAULT_NUDGE1_TEXT, DEFAULT_NUDGE2_TEXT
    
    welcome = db.query(SystemConfig).filter_by(key="welcome_message").first()
    system_prompt = db.query(SystemConfig).filter_by(key="system_prompt").first()
    active_model = db.query(SystemConfig).filter_by(key="active_model").first()
    
    reminders_enabled = db.query(SystemConfig).filter_by(key="reminders_enabled").first()
    nudge1_hours = db.query(SystemConfig).filter_by(key="nudge1_hours").first()
    nudge1_text = db.query(SystemConfig).filter_by(key="nudge1_text").first()
    nudge2_hours = db.query(SystemConfig).filter_by(key="nudge2_hours").first()
    nudge2_text = db.query(SystemConfig).filter_by(key="nudge2_text").first()

    subscription_check_enabled = db.query(SystemConfig).filter_by(key="subscription_check_enabled").first()
    tg_channel_id = db.query(SystemConfig).filter_by(key="tg_channel_id").first()
    tg_channel_link = db.query(SystemConfig).filter_by(key="tg_channel_link").first()
    subscription_check_message = db.query(SystemConfig).filter_by(key="subscription_check_message").first()
    enforce_balance_limits = db.query(SystemConfig).filter_by(key="enforce_balance_limits").first()
    default_user_balance = db.query(SystemConfig).filter_by(key="default_user_balance").first()
    meme_pool = db.query(SystemConfig).filter_by(key="meme_pool").first()
    free_hide_verdict = db.query(SystemConfig).filter_by(key="free_hide_verdict").first()
    free_hide_summary = db.query(SystemConfig).filter_by(key="free_hide_summary").first()
    free_hide_metrics = db.query(SystemConfig).filter_by(key="free_hide_metrics").first()
    free_hide_archetypes = db.query(SystemConfig).filter_by(key="free_hide_archetypes").first()
    free_hide_negative_archetypes = db.query(SystemConfig).filter_by(key="free_hide_negative_archetypes").first()
    free_hide_style = db.query(SystemConfig).filter_by(key="free_hide_style").first()
    free_hide_style_risks = db.query(SystemConfig).filter_by(key="free_hide_style_risks").first()
    free_hide_recommendations = db.query(SystemConfig).filter_by(key="free_hide_recommendations").first()
    free_hide_looksmax = db.query(SystemConfig).filter_by(key="free_hide_looksmax").first()
    free_hide_hair = db.query(SystemConfig).filter_by(key="free_hide_hair").first()
    free_hide_photo_quality = db.query(SystemConfig).filter_by(key="free_hide_photo_quality").first()
    free_hide_dating_market = db.query(SystemConfig).filter_by(key="free_hide_dating_market").first()

    welcome_val = welcome.value if welcome else DEFAULT_WELCOME
    prompt_val = system_prompt.value if system_prompt else DEFAULT_SYSTEM_PROMPT
    model_val = active_model.value if active_model else "gemini-3.1-flash-lite"
    
    reminders_enabled_val = reminders_enabled.value if reminders_enabled else "true"
    nudge1_hours_val = int(nudge1_hours.value) if nudge1_hours else 2
    nudge1_text_val = nudge1_text.value if nudge1_text else DEFAULT_NUDGE1_TEXT
    nudge2_hours_val = int(nudge2_hours.value) if nudge2_hours else 4
    nudge2_text_val = nudge2_text.value if nudge2_text else DEFAULT_NUDGE2_TEXT

    sub_enabled_val = subscription_check_enabled.value if subscription_check_enabled else "true"
    channel_id_val = tg_channel_id.value if tg_channel_id else "-1001647969293"
    channel_link_val = tg_channel_link.value if tg_channel_link else "https://t.me/+your_private_invite_link"
    sub_message_val = subscription_check_message.value if subscription_check_message else DEFAULT_SUB_MESSAGE
    enforce_bal_val = enforce_balance_limits.value if enforce_balance_limits else "true"
    default_bal_val = int(default_user_balance.value) if default_user_balance else 1
    meme_pool_val = meme_pool.value if meme_pool else ""
    free_hide_verdict_val = free_hide_verdict.value if free_hide_verdict else "false"
    free_hide_summary_val = free_hide_summary.value if free_hide_summary else "false"
    free_hide_metrics_val = free_hide_metrics.value if free_hide_metrics else "false"
    free_hide_archetypes_val = free_hide_archetypes.value if free_hide_archetypes else "false"
    free_hide_negative_archetypes_val = free_hide_negative_archetypes.value if free_hide_negative_archetypes else "false"
    free_hide_style_val = free_hide_style.value if free_hide_style else "false"
    free_hide_style_risks_val = free_hide_style_risks.value if free_hide_style_risks else "false"
    free_hide_recommendations_val = free_hide_recommendations.value if free_hide_recommendations else "false"
    free_hide_looksmax_val = free_hide_looksmax.value if free_hide_looksmax else "false"
    free_hide_hair_val = free_hide_hair.value if free_hide_hair else "false"
    free_hide_photo_quality_val = free_hide_photo_quality.value if free_hide_photo_quality else "false"
    free_hide_dating_market_val = free_hide_dating_market.value if free_hide_dating_market else "false"

    # Load BOT_MESSAGE_DESCRIPTIONS values
    messages_list = []
    for key, (label, desc) in BOT_MESSAGE_DESCRIPTIONS.items():
        cfg = db.query(SystemConfig).filter_by(key=key).first()
        val = cfg.value if cfg else BOT_MESSAGES.get(key, "")
        messages_list.append({
            "key": key,
            "label": label,
            "description": desc,
            "value": val
        })

    # Read current memes directory
    memes_list = []
    memes_dir = "app/static/memes"
    if os.path.exists(memes_dir):
        try:
            memes_list = [f for f in os.listdir(memes_dir) if f.lower().endswith(('.png', '.jpg', '.jpeg', '.gif'))]
        except Exception as e:
            logger.error(f"Error reading memes directory: {e}")

    # Fetch prompt versions
    prompt_history = db.query(PromptHistory).order_by(PromptHistory.created_at.desc()).limit(10).all()

    # Fetch models from Tavio API dynamically
    tavio_models = ["gemini-3.1-flash-lite", "gpt-4o-mini"]
    try:
        import httpx
        async with httpx.AsyncClient() as client:
            headers = {"Authorization": f"Bearer {TAVIO_API_KEY}"}
            res = await client.get(f"{TAVIO_BASE_URL}/models", headers=headers, timeout=5.0)
            if res.status_code == 200:
                # Tavio returns list of models
                model_list = res.json().get("data", [])
                tavio_models = [m.get("id") for m in model_list if m.get("id")]
    except Exception as e:
        logger.error(f"Error fetching Tavio models: {e}")

    return templates.TemplateResponse(
        "config.html", 
        {
            "request": request, 
            "admin": admin,
            "welcome_message": welcome_val,
            "system_prompt": prompt_val,
            "active_model": model_val,
            "prompt_history": prompt_history,
            "tavio_models": tavio_models,
            "reminders_enabled": reminders_enabled_val,
            "nudge1_hours": nudge1_hours_val,
            "nudge1_text": nudge1_text_val,
            "nudge2_hours": nudge2_hours_val,
            "nudge2_text": nudge2_text_val,
            "subscription_check_enabled": sub_enabled_val,
            "tg_channel_id": channel_id_val,
            "tg_channel_link": channel_link_val,
            "subscription_check_message": sub_message_val,
            "enforce_balance_limits": enforce_bal_val,
            "default_user_balance": default_bal_val,
            "meme_pool": meme_pool_val,
            "free_hide_verdict": free_hide_verdict_val,
            "free_hide_summary": free_hide_summary_val,
            "free_hide_metrics": free_hide_metrics_val,
            "free_hide_archetypes": free_hide_archetypes_val,
            "free_hide_negative_archetypes": free_hide_negative_archetypes_val,
            "free_hide_style": free_hide_style_val,
            "free_hide_style_risks": free_hide_style_risks_val,
            "free_hide_recommendations": free_hide_recommendations_val,
            "free_hide_looksmax": free_hide_looksmax_val,
            "free_hide_hair": free_hide_hair_val,
            "free_hide_photo_quality": free_hide_photo_quality_val,
            "free_hide_dating_market": free_hide_dating_market_val,
            "bot_messages": messages_list,
            "memes": memes_list
        }
    )

@router.post("/config")
async def config_post(
    request: Request,
    welcome_message: str = Form(...),
    system_prompt: str = Form(...),
    active_model: str = Form(...),
    reminders_enabled: Optional[str] = Form(None),
    nudge1_hours: int = Form(2),
    nudge1_text: str = Form(...),
    nudge2_hours: int = Form(4),
    nudge2_text: str = Form(...),
    subscription_check_enabled: Optional[str] = Form(None),
    tg_channel_id: str = Form(...),
    tg_channel_link: str = Form(...),
    subscription_check_message: str = Form(...),
    enforce_balance_limits: Optional[str] = Form(None),
    default_user_balance: int = Form(1),
    meme_pool: Optional[str] = Form(""),
    free_hide_verdict: Optional[str] = Form(None),
    free_hide_summary: Optional[str] = Form(None),
    free_hide_metrics: Optional[str] = Form(None),
    free_hide_archetypes: Optional[str] = Form(None),
    free_hide_negative_archetypes: Optional[str] = Form(None),
    free_hide_style: Optional[str] = Form(None),
    free_hide_style_risks: Optional[str] = Form(None),
    free_hide_recommendations: Optional[str] = Form(None),
    free_hide_looksmax: Optional[str] = Form(None),
    free_hide_hair: Optional[str] = Form(None),
    free_hide_photo_quality: Optional[str] = Form(None),
    free_hide_dating_market: Optional[str] = Form(None),
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    from app.bot.handlers import BOT_MESSAGE_DESCRIPTIONS

    def set_cfg(key, val, desc=None):
        cfg = db.query(SystemConfig).filter_by(key=key).first()
        if not cfg:
            cfg = SystemConfig(key=key, value=val, description=desc)
            db.add(cfg)
        else:
            cfg.value = val

    # Update Welcome Message
    set_cfg("welcome_message", welcome_message, "Приветственное сообщение бота (/start)")

    # Update System Prompt (and log history if changed)
    cfg_prompt = db.query(SystemConfig).filter_by(key="system_prompt").first()
    prompt_changed = False
    if not cfg_prompt:
        cfg_prompt = SystemConfig(key="system_prompt", value=system_prompt, description="Системный промпт ИИ для анализа анкет")
        db.add(cfg_prompt)
        prompt_changed = True
    else:
        if cfg_prompt.value != system_prompt:
            cfg_prompt.value = system_prompt
            prompt_changed = True

    if prompt_changed:
        history_entry = PromptHistory(prompt_text=system_prompt)
        db.add(history_entry)

    # Update Active Model
    set_cfg("active_model", active_model, "Активная ИИ модель")

    # Update Reminders Enabled
    reminders_enabled_val = "true" if reminders_enabled == "true" else "false"
    set_cfg("reminders_enabled", reminders_enabled_val, "Включены ли автодожимы (true/false)")

    # Update Nudge 1 Hours & Text
    set_cfg("nudge1_hours", str(nudge1_hours), "Интервал первого автодожима в часах")
    set_cfg("nudge1_text", nudge1_text, "Шаблон сообщения первого автодожима")

    # Update Nudge 2 Hours & Text
    set_cfg("nudge2_hours", str(nudge2_hours), "Интервал второго автодожима в часах")
    set_cfg("nudge2_text", nudge2_text, "Шаблон сообщения второго автодожима")

    # Update Subscription Configs
    sub_enabled_val = "true" if subscription_check_enabled == "true" else "false"
    set_cfg("subscription_check_enabled", sub_enabled_val, "Включена ли обязательная подписка (true/false)")
    set_cfg("tg_channel_id", tg_channel_id, "Telegram ID/username канала")
    set_cfg("tg_channel_link", tg_channel_link, "Ссылка на Telegram канал")
    set_cfg("subscription_check_message", subscription_check_message, "Сообщение о требовании подписаться")

    # Update Balance Configs
    enforce_bal_val = "true" if enforce_balance_limits == "true" else "false"
    set_cfg("enforce_balance_limits", enforce_bal_val, "Включены ли ограничения по балансу (true/false)")
    set_cfg("default_user_balance", str(default_user_balance), "Стартовый баланс новых пользователей")
    set_cfg("meme_pool", meme_pool or "", "Список URL картинок мемов через запятую")

    # Update Free Report Configs
    free_hide_verdict_val = "true" if free_hide_verdict == "true" else "false"
    free_hide_summary_val = "true" if free_hide_summary == "true" else "false"
    free_hide_metrics_val = "true" if free_hide_metrics == "true" else "false"
    free_hide_archetypes_val = "true" if free_hide_archetypes == "true" else "false"
    free_hide_negative_archetypes_val = "true" if free_hide_negative_archetypes == "true" else "false"
    free_hide_style_val = "true" if free_hide_style == "true" else "false"
    free_hide_style_risks_val = "true" if free_hide_style_risks == "true" else "false"
    free_hide_recommendations_val = "true" if free_hide_recommendations == "true" else "false"
    free_hide_looksmax_val = "true" if free_hide_looksmax == "true" else "false"
    free_hide_hair_val = "true" if free_hide_hair == "true" else "false"
    free_hide_photo_quality_val = "true" if free_hide_photo_quality == "true" else "false"
    free_hide_dating_market_val = "true" if free_hide_dating_market == "true" else "false"

    set_cfg("free_hide_verdict", free_hide_verdict_val, "Скрыть вердикт в бесплатном отчете")
    set_cfg("free_hide_summary", free_hide_summary_val, "Скрыть итоговое резюме в бесплатном отчете")
    set_cfg("free_hide_metrics", free_hide_metrics_val, "Скрыть итоговые метрики в бесплатном отчете")
    set_cfg("free_hide_archetypes", free_hide_archetypes_val, "Скрыть архетипы в бесплатном отчете")
    set_cfg("free_hide_negative_archetypes", free_hide_negative_archetypes_val, "Скрыть негативные архетипы в бесплатном отчете")
    set_cfg("free_hide_style", free_hide_style_val, "Скрыть стиль одежды в бесплатном отчете")
    set_cfg("free_hide_style_risks", free_hide_style_risks_val, "Скрыть риски стиля в бесплатном отчете")
    set_cfg("free_hide_recommendations", free_hide_recommendations_val, "Скрыть рекомендации в бесплатном отчете")
    set_cfg("free_hide_looksmax", free_hide_looksmax_val, "Скрыть лукмаксинг анализ в бесплатном отчете")
    set_cfg("free_hide_hair", free_hide_hair_val, "Скрыть анализ волос в бесплатном отчете")
    set_cfg("free_hide_photo_quality", free_hide_photo_quality_val, "Скрыть качество фото в бесплатном отчете")
    set_cfg("free_hide_dating_market", free_hide_dating_market_val, "Скрыть отклик на рынке знакомств в бесплатном отчете")

    # Update bot messages dynamically
    form_data = await request.form()
    for key in BOT_MESSAGE_DESCRIPTIONS.keys():
        if key in form_data:
            set_cfg(key, str(form_data[key]), BOT_MESSAGE_DESCRIPTIONS[key][1])

    db.commit()
    return RedirectResponse(url="/admin/config?success=1", status_code=status.HTTP_303_SEE_OTHER)

@router.post("/memes/upload")
async def upload_meme(
    file: UploadFile = File(...),
    admin: Admin = Depends(get_current_admin)
):
    import os
    import shutil
    if file.filename:
        filename = os.path.basename(file.filename)
        os.makedirs("app/static/memes", exist_ok=True)
        file_path = os.path.join("app/static/memes", filename)
        with open(file_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
        logger.info(f"Meme {filename} uploaded by admin {admin.email}")
    return RedirectResponse(url="/admin/config?success=meme_uploaded", status_code=status.HTTP_303_SEE_OTHER)

@router.post("/memes/delete")
async def delete_meme(
    filename: str = Form(...),
    admin: Admin = Depends(get_current_admin)
):
    import os
    filename = os.path.basename(filename)
    file_path = os.path.join("app/static/memes", filename)
    if os.path.exists(file_path):
        os.remove(file_path)
        logger.info(f"Meme {filename} deleted by admin {admin.email}")
    return RedirectResponse(url="/admin/config?success=meme_deleted", status_code=status.HTTP_303_SEE_OTHER)

@router.post("/config/revert")
async def config_revert(
    prompt_id: int = Form(...),
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    history_entry = db.query(PromptHistory).filter_by(id=prompt_id).first()
    if history_entry:
        cfg_prompt = db.query(SystemConfig).filter_by(key="system_prompt").first()
        if cfg_prompt:
            cfg_prompt.value = history_entry.prompt_text
            db.commit()
    return RedirectResponse(url="/admin/config?success=reverted", status_code=status.HTTP_303_SEE_OTHER)

@router.post("/config/purge-history")
async def purge_history(
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    db.query(AnalysisHistory).delete()
    db.commit()
    return RedirectResponse(url="/admin/dashboard?success=purged", status_code=status.HTTP_303_SEE_OTHER)

@router.post("/config/reset-sessions")
async def reset_sessions(
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    db.query(UserPhoto).delete()
    db.execute(text("UPDATE user_sessions SET state = 'AWAITING_PHOTOS', caption = '';"))
    db.commit()
    return RedirectResponse(url="/admin/dashboard?success=reset", status_code=status.HTTP_303_SEE_OTHER)

@router.get("/broadcast", response_class=HTMLResponse)
async def broadcast_get(
    request: Request, 
    admin: Admin = Depends(get_current_admin), 
    db: Session = Depends(get_db)
):
    broadcasts = db.query(Broadcast).order_by(Broadcast.created_at.desc()).limit(10).all()
    return templates.TemplateResponse("broadcast.html", {"request": request, "admin": admin, "broadcasts": broadcasts})

async def run_broadcast_task(broadcast_id: int, target_filter: str):
    db = SessionLocal()
    try:
        broadcast = db.query(Broadcast).filter_by(id=broadcast_id).first()
        if not broadcast:
            return
        
        broadcast.status = "sending"
        db.commit()

        # Fetch targets
        if target_filter == "all":
            users = db.query(User).all()
        elif target_filter == "active":
            users = db.query(User).filter_by(status="active").all()
        else: # not_analyzed (users who have sessions but no logs in AnalysisHistory)
            users = db.query(User).filter(
                ~User.chat_id.in_(db.query(AnalysisHistory.chat_id))
            ).all()

        sent = 0
        failed = 0

        for user in users:
            try:
                await bot.send_message(user.chat_id, broadcast.message_text, parse_mode="Markdown")
                sent += 1
                if user.status != "active":
                    user.status = "active"
            except Exception as e:
                logger.warning(f"Failed to send broadcast to {user.chat_id}: {e}")
                failed += 1
                if "blocked" in str(e).lower() or "kicked" in str(e).lower():
                    user.status = "unsubscribed"
            
            # Commit progress every 20 messages
            if (sent + failed) % 20 == 0:
                broadcast.sent_count = sent
                broadcast.failed_count = failed
                db.commit()
            
            # Avoid hitting Telegram rate limits (max 30 msgs per sec)
            await asyncio.sleep(0.05)

        broadcast.sent_count = sent
        broadcast.failed_count = failed
        broadcast.status = "completed"
        db.commit()

    except Exception as e:
        logger.error(f"Error executing broadcast: {e}")
        if 'broadcast' in locals():
            broadcast.status = "failed"
            db.commit()
    finally:
        db.close()

@router.post("/broadcast")
async def broadcast_post(
    message_text: str = Form(...),
    targets: str = Form(...), # all, active, not_analyzed
    background_tasks: BackgroundTasks = BackgroundTasks(),
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    broadcast = Broadcast(message_text=message_text, status="pending")
    db.add(broadcast)
    db.commit()

    # Add task to background executor
    background_tasks.add_task(run_broadcast_task, broadcast.id, targets)
    return RedirectResponse(url="/admin/broadcast?success=1", status_code=status.HTTP_303_SEE_OTHER)

@router.get("/history", response_class=HTMLResponse)
async def history_get(
    request: Request, 
    admin: Admin = Depends(get_current_admin), 
    db: Session = Depends(get_db),
    page: int = 1
):
    limit = 20
    offset = (page - 1) * limit
    
    total_logs = db.query(AnalysisHistory).count()
    total_pages = (total_logs + limit - 1) // limit
    
    logs = db.query(AnalysisHistory).order_by(AnalysisHistory.created_at.desc()).offset(offset).limit(limit).all()
    
    # We join with User to get names
    logs_with_users = []
    for log in logs:
        user = db.query(User).filter_by(chat_id=log.chat_id).first()
        logs_with_users.append({
            "id": log.id,
            "chat_id": log.chat_id,
            "username": user.username if user else "Unknown",
            "first_name": user.first_name if user else "Unknown",
            "rating_result": log.rating_result,
            "created_at": log.created_at
        })

    return templates.TemplateResponse(
        "history.html", 
        {
            "request": request, 
            "admin": admin, 
            "logs": logs_with_users,
            "page": page,
            "total_pages": total_pages
        }
    )

@router.get("/users", response_class=HTMLResponse)
async def users_get(
    request: Request,
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
    status_filter: Optional[str] = None,
    source_filter: Optional[str] = None,
    search: Optional[str] = None,
    page: int = 1
):
    limit = 20
    offset = (page - 1) * limit

    # Base query
    query = db.query(User)

    # Apply filters
    if status_filter and status_filter != "all":
        query = query.filter(User.status == status_filter)
    if source_filter and source_filter != "all":
        query = query.filter(User.source == source_filter)
    if search:
        search_term = f"%{search}%"
        query = query.filter(
            (User.username.ilike(search_term)) | 
            (User.first_name.ilike(search_term)) | 
            (cast(User.chat_id, String).like(search_term))
        )

    total_users = query.count()
    total_pages = (total_users + limit - 1) // limit

    users = query.order_by(User.created_at.desc()).offset(offset).limit(limit).all()

    # Get unique sources for the filter dropdown
    unique_sources = [r[0] for r in db.query(User.source).distinct().all() if r[0]]

    # Enhance user data with analysis count and active/historical photo IDs
    enhanced_users = []
    for u in users:
        analysis_count = db.query(AnalysisHistory).filter_by(chat_id=u.chat_id).count()
        
        # Get active photos if any
        active_photos = db.query(UserPhoto).filter_by(chat_id=u.chat_id).all()
        photo_ids = [p.file_id for p in active_photos]
        
        # Get historical photos from analysis logs
        hist_analyses = db.query(AnalysisHistory).filter_by(chat_id=u.chat_id).all()
        historical_photo_ids = []
        for ha in hist_analyses:
            if ha.photo_file_ids:
                ids = ha.photo_file_ids.split(",")
                for file_id in ids:
                    if file_id.strip() and file_id not in historical_photo_ids:
                        historical_photo_ids.append(file_id)

        enhanced_users.append({
            "chat_id": u.chat_id,
            "username": u.username,
            "first_name": u.first_name,
            "source": u.source,
            "status": u.status,
            "created_at": u.created_at,
            "analysis_count": analysis_count,
            "photo_ids": photo_ids,
            "historical_photo_ids": historical_photo_ids,
            "balance": u.balance or 0
        })

    return templates.TemplateResponse(
        "users.html",
        {
            "request": request,
            "admin": admin,
            "users": enhanced_users,
            "unique_sources": unique_sources,
            "status_filter": status_filter or "all",
            "source_filter": source_filter or "all",
            "search": search or "",
            "page": page,
            "total_pages": total_pages,
            "total_users": total_users
        }
    )

@router.post("/users/{chat_id}/update_balance")
async def update_user_balance(
    chat_id: int,
    balance: int = Form(...),
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    user = db.query(User).filter_by(chat_id=chat_id).first()
    if user:
        user.balance = balance
        db.commit()
        logger.info(f"Admin {admin.email} updated balance of user {chat_id} to {balance}")
    return RedirectResponse(
        url="/admin/users?success=balance_updated",
        status_code=status.HTTP_303_SEE_OTHER
    )

@router.get("/admins", response_class=HTMLResponse)
async def admins_get(
    request: Request, 
    admin: Admin = Depends(get_current_admin), 
    db: Session = Depends(get_db)
):
    # Only super_admin can see/manage admins
    if admin.role != "super_admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Доступ запрещен")
        
    admin_list = db.query(Admin).order_by(Admin.created_at.asc()).all()
    return templates.TemplateResponse("admins.html", {"request": request, "admin": admin, "admins": admin_list})

@router.post("/admins")
async def admins_post(
    email: str = Form(...),
    password: str = Form(...),
    role: str = Form("admin"),
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    if admin.role != "super_admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Доступ запрещен")
        
    # Check if exists
    existing = db.query(Admin).filter_by(email=email).first()
    if existing:
        return RedirectResponse(url="/admin/admins?error=Email уже зарегистрирован", status_code=status.HTTP_303_SEE_OTHER)
        
    hashed_password = get_password_hash(password)
    new_admin = Admin(email=email, password_hash=hashed_password, role=role)
    db.add(new_admin)
    db.commit()
    
    return RedirectResponse(url="/admin/admins?success=created", status_code=status.HTTP_303_SEE_OTHER)

@router.post("/admins/delete")
async def admins_delete(
    admin_id: int = Form(...),
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    if admin.role != "super_admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Доступ запрещен")
        
    target_admin = db.query(Admin).filter_by(id=admin_id).first()
    if target_admin:
        # Prevent self deletion of super_admin
        if target_admin.email == admin.email:
            return RedirectResponse(url="/admin/admins?error=Вы не можете удалить самого себя", status_code=status.HTTP_303_SEE_OTHER)
        db.delete(target_admin)
        db.commit()
        
    return RedirectResponse(url="/admin/admins?success=deleted", status_code=status.HTTP_303_SEE_OTHER)

@router.get("/templates", response_class=HTMLResponse)
async def templates_get(
    request: Request,
    admin: Admin = Depends(get_current_admin)
):
    import io
    import os
    html_path = "app/templates/pdf_report.html"
    css_path = "app/static/pdf_style.css"
    
    pdf_html = ""
    pdf_css = ""
    
    if os.path.exists(html_path):
        with io.open(html_path, "r", encoding="utf-8") as f:
            pdf_html = f.read()
            
    if os.path.exists(css_path):
        with io.open(css_path, "r", encoding="utf-8") as f:
            pdf_css = f.read()
            
    return templates.TemplateResponse(
        "templates.html",
        {
            "request": request,
            "admin": admin,
            "pdf_html": pdf_html,
            "pdf_css": pdf_css
        }
    )

@router.post("/templates")
async def templates_post(
    pdf_html: str = Form(...),
    pdf_css: str = Form(...),
    admin: Admin = Depends(get_current_admin)
):
    import io
    import os
    html_path = "app/templates/pdf_report.html"
    css_path = "app/static/pdf_style.css"
    
    try:
        with io.open(html_path, "w", encoding="utf-8") as f:
            f.write(pdf_html)
            
        with io.open(css_path, "w", encoding="utf-8") as f:
            f.write(pdf_css)
            
        logger.info(f"Admin {admin.email} updated PDF report HTML and CSS templates.")
        return RedirectResponse(url="/admin/templates?success=1", status_code=status.HTTP_303_SEE_OTHER)
    except Exception as e:
        logger.error(f"Error saving PDF templates: {e}")
        return RedirectResponse(url=f"/admin/templates?error={str(e)}", status_code=status.HTTP_303_SEE_OTHER)
