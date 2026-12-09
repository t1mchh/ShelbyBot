"""Server-specific IDs. Replace zero values with your Discord IDs."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Config:
    guild_id: int = 0
    starter_role_id: int = 0
    welcome_channel_id: int = 0
    sbor_channel_id: int = 0
    staff_role_id: int = 0
    reports_channel_id: int = 0
    voice_trigger_channel_id: int = 0
    temp_voice_category_id: int = 0
    mod_log_channel_id: int = 0
    apply_channel_id: int = 0


cfg = Config()
