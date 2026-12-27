from __future__ import annotations

import json
from pathlib import Path

from app.config import BASE_DIR, DEFAULT_CLOUDFLARE_IMAGE_MODEL
from app.models import AlertItem, AppSettings, ScheduleRule

DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

SETTINGS_PATH = DATA_DIR / "settings.json"
SCHEDULES_PATH = DATA_DIR / "schedules.json"
ALERTS_PATH = DATA_DIR / "alerts.json"


def load_settings() -> AppSettings:
    if not SETTINGS_PATH.is_file():
        return AppSettings()
    try:
        raw = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        image_settings = raw.get("image_generation")
        if not isinstance(image_settings, dict):
            image_settings = {}
        model = image_settings.get("model", DEFAULT_CLOUDFLARE_IMAGE_MODEL)
        allowed_models = {
            DEFAULT_CLOUDFLARE_IMAGE_MODEL,
            "@cf/black-forest-labs/flux-2-klein-4b",
        }
        cloudflare_settings = {
            "account_id": image_settings.get("account_id", "")
            if isinstance(image_settings.get("account_id", ""), str)
            else "",
            "api_token": image_settings.get("api_token", "")
            if isinstance(image_settings.get("api_token", ""), str)
            else "",
            "model": (
                model
                if isinstance(model, str) and model in allowed_models
                else DEFAULT_CLOUDFLARE_IMAGE_MODEL
            ),
        }
        if cloudflare_settings != image_settings:
            raw["image_generation"] = cloudflare_settings
            SETTINGS_PATH.write_text(
                json.dumps(raw, indent=2),
                encoding="utf-8",
            )
        return AppSettings.model_validate(raw)
    except Exception:
        return AppSettings()


def save_settings(settings: AppSettings) -> AppSettings:
    SETTINGS_PATH.write_text(settings.model_dump_json(indent=2), encoding="utf-8")
    return settings


def mask_secret(val: str) -> str:
    if not val:
        return ""
    if len(val) <= 8:
        return "*" * len(val)
    return f"{val[:4]}...{val[-4:]}"


def load_schedules() -> list[ScheduleRule]:
    if not SCHEDULES_PATH.is_file():
        return []
    try:
        raw = json.loads(SCHEDULES_PATH.read_text(encoding="utf-8"))
        return [ScheduleRule.model_validate(item) for item in raw]
    except Exception:
        return []


def save_schedules(items: list[ScheduleRule]) -> list[ScheduleRule]:
    payload = [item.model_dump() for item in items]
    SCHEDULES_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return items


def load_alerts() -> list[AlertItem]:
    if not ALERTS_PATH.is_file():
        return []
    try:
        raw = json.loads(ALERTS_PATH.read_text(encoding="utf-8"))
        return [AlertItem.model_validate(item) for item in raw]
    except Exception:
        return []


def save_alerts(items: list[AlertItem]) -> list[AlertItem]:
    payload = [item.model_dump() for item in items]
    ALERTS_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return items
