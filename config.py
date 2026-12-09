"""Names and labels for per-guild SQLite settings."""
from __future__ import annotations

CHANNEL_SETTINGS = {
    "sbor_channel_id": "Канал семейных сборов",
    "reports_channel_id": "Канал отчётов",
    "apply_channel_id": "Канал заявок",
    "mod_log_channel_id": "Канал логов и аудита",
    "welcome_channel_id": "Канал приветствий",
    "voice_trigger_channel_id": "Триггер временных войсов",
    "temp_voice_category_id": "Категория временных войсов",
}
ROLE_SETTINGS = {
    "staff_role_id": "Роль старшего состава",
    "starter_role_id": "Стартовая роль",
}
SETTING_LABELS = CHANNEL_SETTINGS | ROLE_SETTINGS
