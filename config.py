"""Names and labels for per-guild SQLite settings."""
from __future__ import annotations

# Existing Shelby Family Discord roles, keyed by rank number.
SHELBY_ROLE_ID = 1582826302329720914
RANK_ROLE_IDS: dict[int, int] = {
    1: 1580262964550963223,
    2: 1580262964550963224,
    3: 1580262964550963225,
    4: 1580262964550963226,
    5: 1580262964550963227,
    6: 1580262964550963228,
    7: 1580262964550963229,
    8: 1580262964773265549,
    9: 1580262964773265550,
    10: 1580262964773265551,
}

CHANNEL_SETTINGS = {
    "discipline_channel_id": "Канал дисциплины",
    "workoff_channel_id": "Канал отработок",
    "sbor_channel_id": "Канал семейных сборов",
    "reports_channel_id": "Канал отчётов",
    "apply_channel_id": "Канал заявок",
    "apply_review_channel_id": "Канал проверки заявок",
    "mod_log_channel_id": "Канал логов и аудита",
    "welcome_channel_id": "Канал приветствий",
    "voice_trigger_channel_id": "Триггер временных войсов",
    "temp_voice_category_id": "Категория временных войсов",
}
ROLE_SETTINGS = {
    "leader_role_id": "Роль главы",
    "deputy_role_id": "Роль заместителя",
    "staff_role_id": "Роль старшего состава",
    "starter_role_id": "Стартовая роль",
}
SETTING_LABELS = CHANNEL_SETTINGS | ROLE_SETTINGS
