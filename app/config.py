import os
from dotenv import load_dotenv

load_dotenv()

# Database Config
DATABASE_URL = os.getenv(
    "DATABASE_URL", 
    "postgresql://n8n:change_me_in_production@postgres:5432/cupidbot"
)

# Telegram Bot Config
TG_BOT_TOKEN = os.getenv("TG_BOT_TOKEN")

# Tavio AI Config
TAVIO_API_KEY = os.getenv("TAVIO_API_KEY")
TAVIO_BASE_URL = os.getenv("TAVIO_BASE_URL", "https://api.tavio.tech/v1")

# Super Admin Config (Seeded on startup)
SUPER_ADMIN_EMAIL = os.getenv("SUPER_ADMIN_EMAIL", "admin@example.com")
SUPER_ADMIN_PASSWORD = os.getenv("SUPER_ADMIN_PASSWORD", "change_me_in_production")

# Session Config
SESSION_SECRET_KEY = os.getenv("SESSION_SECRET_KEY", "super-secret-session-key-change-me")

# App Config
PORT = int(os.getenv("PORT", 8000))
DB_SIZE_LIMIT_MB = int(os.getenv("DB_SIZE_LIMIT_MB", 500))

# Redis Config
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
