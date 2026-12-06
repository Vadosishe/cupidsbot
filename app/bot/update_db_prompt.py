# -*- coding: utf-8 -*-
import sys
import os

# Ensure project root is in path
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from app.database import SessionLocal
from app.models import SystemConfig
from app.bot.handlers import DEFAULT_SYSTEM_PROMPT

def main():
    print("Database prompt synchronization script started.")
    db = SessionLocal()
    try:
        config = db.query(SystemConfig).filter_by(key="system_prompt").first()
        if config:
            print("System prompt key found in database config. Updating...")
            config.value = DEFAULT_SYSTEM_PROMPT
            db.commit()
            print("Successfully updated database prompt to match handlers.py default.")
        else:
            print("No system_prompt key found in database. Creating it...")
            new_config = SystemConfig(key="system_prompt", value=DEFAULT_SYSTEM_PROMPT)
            db.add(new_config)
            db.commit()
            print("Created new system_prompt configuration row in database.")

        # Seed new report hiding options if they do not exist
        hiding_configs = [
            ("free_hide_verdict", "false", "Скрыть вердикт в бесплатном отчете"),
            ("free_hide_summary", "false", "Скрыть итоговое резюме в бесплатном отчете"),
            ("free_hide_metrics", "false", "Скрыть итоговые метрики в бесплатном отчете"),
            ("free_hide_archetypes", "false", "Скрыть архетипы в бесплатном отчете"),
            ("free_hide_negative_archetypes", "false", "Скрыть негативные архетипы в бесплатном отчете"),
            ("free_hide_style", "false", "Скрыть стиль одежды в бесплатном отчете"),
            ("free_hide_style_risks", "false", "Скрыть риски стиля в бесплатном отчете"),
            ("free_hide_recommendations", "false", "Скрыть рекомендации в бесплатном отчете"),
            ("free_hide_looksmax", "false", "Скрыть лукмаксинг анализ в бесплатном отчете"),
            ("free_hide_hair", "false", "Скрыть анализ волос в бесплатном отчете"),
            ("free_hide_photo_quality", "false", "Скрыть качество фото в бесплатном отчете"),
            ("free_hide_dating_market", "false", "Скрыть отклик на рынке знакомств в бесплатном отчете"),
        ]
        for key, default_val, desc in hiding_configs:
            cfg = db.query(SystemConfig).filter_by(key=key).first()
            if not cfg:
                new_cfg = SystemConfig(key=key, value=default_val, description=desc)
                db.add(new_cfg)
                print(f"Seeded config key '{key}' to default '{default_val}'.")
        db.commit()
    except Exception as e:
        print(f"Error updating database prompt: {e}")
        db.rollback()
    finally:
        db.close()

if __name__ == "__main__":
    main()
