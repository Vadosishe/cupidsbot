import os
import logging
import copy
from jinja2 import Environment, FileSystemLoader
from weasyprint import HTML

logger = logging.getLogger(__name__)

def fix_grammar(val, target_gender):
    if not isinstance(val, str):
        return val
    val_clean = val.strip()
    val_lower = val_clean.lower()
    
    # Prevent double replacement if suffix is already correct
    if target_gender == "neuter" and (val_lower.endswith("ое") or val_lower.endswith("ее")):
        return val_clean
    if target_gender == "feminine" and (val_lower.endswith("а") or val_lower.endswith("я")):
        return val_clean
    
    # Common mappings for Russian grammar normalization (ordered from longest to shortest)
    mappings = {
        "neuter": { # quality / качество (neuter)
            "густые и ухоженные": "Густое и ухоженное",
            "ухоженные и густые": "Ухоженное и густое",
            "очень хорошая": "Очень хорошее",
            "очень хорошая ": "Очень хорошее",
            "очень хорошее": "Очень хорошее",
            "хорошая": "Хорошее",
            "отличная": "Отличное",
            "высокая": "Высокое",
            "средняя": "Среднее",
            "плохая": "Плохое",
            "ухоженная": "Ухоженное",
            "ухоженные": "Ухоженное",
            "здоровая": "Здоровое",
            "здоровые": "Здоровое",
            "густая": "Густое",
            "густые": "Густое",
            "блестящие": "Блестящее",
        },
        "feminine": { # hairline, density / линия, густота (feminine)
            "визуально сохранен": "визуально сохранена",
            "сохранен": "сохранена",
            "очень хороший": "очень хорошая",
            "хороший": "хорошая",
            "отличный": "отличная",
            "высокий": "высокая",
            "средний": "средняя",
            "плохой": "плохая",
        }
    }
    
    # Check exact match
    if val_lower in mappings[target_gender]:
        res = mappings[target_gender][val_lower]
        if val_clean.isupper():
            return res.upper()
        return res
        
    # Check substring replacements (order-sensitive)
    res = val_clean
    for k, v in mappings[target_gender].items():
        if k in val_lower:
            if val_clean.isupper():
                res = res.replace(k.upper(), v.upper())
            else:
                idx = val_lower.find(k)
                res = res[:idx] + v + res[idx+len(k):]
            # Break after first match to prevent cascading replacements
            break
    return res

def map_text_to_score(text, default=7.0):
    if not isinstance(text, str):
        return default
    t = text.lower().strip()
    if "высокая" in t or "отличная" in t or "очень хорошая" in t or "очень хорошее" in t or "густые" in t:
        return 8.5
    if "средняя" in t or "хорошая" in t or "хорошее" in t:
        return 6.5
    if "низкая" in t or "редкие" in t or "плохая" in t or "плохое" in t:
        return 4.0
    if "сохранена" in t or "идеальная" in t:
        return 9.0
    if "незначительные изменения" in t or "минимальные" in t:
        return 7.0
    if "заметное" in t or "алопеция" in t:
        return 3.0
    return default

def generate_pdf(
    data, 
    avatar_path, 
    pdf_path, 
    bot_username="cupidsbot", 
    hide_verdict=False,
    hide_summary=False,
    hide_metrics=False,
    hide_archetypes=False,
    hide_negative_archetypes=False,
    hide_style=False,
    hide_style_risks=False,
    hide_recommendations=False,
    hide_looksmax=False,
    hide_hair=False,
    hide_photo_quality=False,
    hide_dating_market=False
):
    """
    Generates a premium 3-page PDF report using Jinja2 HTML template and WeasyPrint.
    """
    try:
        # 1. Resolve paths
        current_dir = os.path.dirname(os.path.abspath(__file__))
        app_dir = os.path.dirname(current_dir)
        templates_dir = os.path.join(app_dir, "templates")
        
        # 2. Setup Jinja2 environment with extensions
        env = Environment(
            loader=FileSystemLoader(templates_dir),
            extensions=['jinja2.ext.do']
        )
        template = env.get_template("pdf_report.html")
        
        # 3. Format avatar_url for WeasyPrint
        avatar_url = None
        if avatar_path and os.path.exists(avatar_path):
            # Convert to absolute file URI for WeasyPrint
            abs_avatar_path = os.path.abspath(avatar_path)
            avatar_url = f"file:///{abs_avatar_path.replace(os.sep, '/')}"
            logger.info(f"Avatar path resolved to URL: {avatar_url}")
        else:
            logger.info("No avatar path provided or file does not exist")
            
        # 4. Prepare data / context for rendering (with grammar corrections)
        hair_analysis = copy.deepcopy(data.get("hair_analysis", {}))
        if isinstance(hair_analysis, dict):
            # Clean grammar
            hair_analysis["quality"] = fix_grammar(hair_analysis.get("quality", "НЕДОСТАТОЧНО ДАННЫХ"), "neuter")
            hair_analysis["hairline"] = fix_grammar(hair_analysis.get("hairline", "ВИЗУАЛЬНО СОХРАНЕНА"), "feminine")
            hair_analysis["density"] = fix_grammar(hair_analysis.get("density", "НЕДОСТАТОЧНО ДАННЫХ"), "feminine")
            
            # Add scores for graphs
            hair_analysis["hairline_score"] = map_text_to_score(hair_analysis.get("hairline", ""), 8.0)
            hair_analysis["density_score"] = map_text_to_score(hair_analysis.get("density", ""), 7.5)
            hair_analysis["quality_score"] = map_text_to_score(hair_analysis.get("quality", ""), 7.5)

        context = {
            "overall_score": data.get("overall_score", 0.0),
            "rating_label": data.get("rating_label", "NORMIE / СРЕДНИЙ"),
            "rating_desc": data.get("rating_desc", ""),
            "growth_potential": data.get("growth_potential", "ВЫСОКИЙ"),
            "metrics": data.get("metrics", {}),
            "summary": data.get("summary", {}),
            "archetypes": data.get("archetypes", {}),
            "negative_archetypes": data.get("negative_archetypes", {}),
            "style": data.get("style", {}),
            "style_risks": data.get("style_risks", {}),
            "recommendations": data.get("recommendations", []),
            "lookmax": data.get("lookmaxing", {}),
            "hair_analysis": hair_analysis,
            "photo_analysis": data.get("photo_analysis", {}),
            "dating_market": data.get("dating_market", {}),
            "bot_username": bot_username,
            "avatar_url": avatar_url,
            "hide_verdict": hide_verdict,
            "hide_summary": hide_summary,
            "hide_metrics": hide_metrics,
            "hide_archetypes": hide_archetypes,
            "hide_negative_archetypes": hide_negative_archetypes,
            "hide_style": hide_style,
            "hide_style_risks": hide_style_risks,
            "hide_recommendations": hide_recommendations,
            "hide_looksmax": hide_looksmax,
            "hide_hair": hide_hair,
            "hide_photo_quality": hide_photo_quality,
            "hide_dating_market": hide_dating_market
        }
        
        # 5. Render HTML
        html_content = template.render(**context)
        
        # 6. Set base_url to app_dir so WeasyPrint can resolve static/ and fonts/
        base_url = f"file:///{os.path.abspath(app_dir).replace(os.sep, '/')}/"
        logger.info(f"Rendering WeasyPrint PDF with base_url: {base_url}")
        
        # 7. Compile HTML to PDF
        HTML(string=html_content, base_url=base_url).write_pdf(pdf_path)
        logger.info(f"PDF successfully generated at {pdf_path}")
        return True
        
    except Exception as e:
        logger.error(f"Failed to generate PDF via WeasyPrint: {e}", exc_info=True)
        raise e
