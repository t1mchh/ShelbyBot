"""Bot bootstrap and extension registration."""
from __future__ import annotations

from pathlib import Path

import discord
from discord.ext import commands

from config import cfg
from cogs.apply import ApplyButton
from cogs.reports import LegacyPaidButton, ReportActionButton, ReportPanelView
from cogs.sbor import SborButton
from database import Database

ROOT = Path(__file__).resolve().parent
EXTENSIONS = (
    "cogs.sbor",
    "cogs.reports",
    "cogs.admin",
    "cogs.automod",
    "cogs.apply",
    "cogs.core",
)


class ShelbyBot(commands.Bot):
    def __init__(self, *, intents: discord.Intents):
        super().__init__(command_prefix="!", intents=intents)
        self.db = Database(str(ROOT / "data" / "shelby.sqlite3"))

    async def setup_hook(self) -> None:
        await self.db.open(str(ROOT / "schema.sql"))
        for extension in EXTENSIONS:
            await self.load_extension(extension)
        await self.db.execute("UPDATE applications SET status='failed' WHERE status='creating'")
        self.add_dynamic_items(SborButton, ReportActionButton, LegacyPaidButton, ApplyButton)
        self.add_view(ReportPanelView())
        try:
            if cfg.guild_id:
                guild = discord.Object(id=cfg.guild_id)
                self.tree.copy_global_to(guild=guild)
                await self.tree.sync(guild=guild)
            else:
                await self.tree.sync()
        except discord.HTTPException:
            self.logger.exception("Slash command synchronization failed")

    async def close(self) -> None:
        await self.db.close()
        await super().close()
