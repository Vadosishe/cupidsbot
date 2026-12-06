import asyncio
import logging
import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from contextlib import asynccontextmanager

from app.config import PORT
from app.database import engine, Base
from app.admin.routes import router as admin_router
from app.bot.handlers import dp, bot
from app.bot.scheduler import start_scheduler

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

# Create database tables
logger.info("Initializing database schemas...")
Base.metadata.create_all(bind=engine)

# Migration: add balance column if it doesn't exist
try:
    from sqlalchemy import text
    with engine.connect() as conn:
        conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS balance INTEGER DEFAULT 1;"))
        conn.execute(text("ALTER TABLE user_sessions ADD COLUMN IF NOT EXISTS reminder_step INTEGER DEFAULT 0;"))
        conn.commit()
    logger.info("Database migrations (balance and reminder_step columns) succeeded.")
except Exception as e:
    logger.error(f"Failed to execute database migration: {e}")

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup actions
    logger.info("Starting up CupidBot services...")
    
    # 1. Seed super admin
    from app.admin.routes import seed_super_admin
    try:
        seed_super_admin()
        logger.info("Super admin seeding completed.")
    except Exception as e:
        logger.error(f"Failed to seed super admin: {e}")
    
    # 2. Clear Telegram webhook if active
    try:
        await bot.delete_webhook(drop_pending_updates=True)
        logger.info("Telegram webhook deleted successfully.")
    except Exception as e:
        logger.warning(f"Failed to delete Telegram webhook: {e}")
    
    # 3. Start Bot Polling as background task
    bot_task = asyncio.create_task(dp.start_polling(bot))
    logger.info("aiogram Telegram Bot long-polling started.")

    # 4. Start Reminder Scheduler as background task
    scheduler_task = asyncio.create_task(start_scheduler())
    logger.info("Background reminders scheduler task started.")
    
    yield
    
    # Shutdown actions
    logger.info("Shutting down CupidBot services...")
    bot_task.cancel()
    scheduler_task.cancel()
    await bot.session.close()
    logger.info("Cleanup completed.")

# Initialize FastAPI with lifespan manager
app = FastAPI(title="CupidBot Admin Panel", lifespan=lifespan)

# Mount static files for memes
import os
os.makedirs("app/static/memes", exist_ok=True)
app.mount("/static", StaticFiles(directory="app/static"), name="static")

# Include Admin Panel routes
app.include_router(admin_router)

# Redirect root to admin dashboard
from fastapi.responses import RedirectResponse
@app.get("/")
async def redirect_to_admin():
    return RedirectResponse(url="/admin/dashboard")

if __name__ == "__main__":
    uvicorn.run("app.main:app", host="0.0.0.0", port=PORT, reload=False)
