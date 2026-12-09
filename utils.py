"""Shared helpers used by bot extensions."""
from __future__ import annotations

from datetime import datetime, timezone

import discord

COLOR_GRAPHITE = discord.Colour(0x282828)
COLOR_GOLD = discord.Colour(0xC6A052)
FOOTER = "Shelby Family • Nova RP"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def shelby_embed(
    title: str,
    description: str | None = None,
    *,
    color: discord.Colour = COLOR_GRAPHITE,
) -> discord.Embed:
    embed = discord.Embed(title=title, description=description, color=color, timestamp=datetime.now(timezone.utc))
    embed.set_footer(text=FOOTER)
    return embed


def is_staff(member: discord.Member, staff_role_id: int) -> bool:
    return member.guild_permissions.administrator or any(role.id == staff_role_id for role in member.roles)
