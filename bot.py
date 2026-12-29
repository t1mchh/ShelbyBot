"""Bot bootstrap and extension registration."""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

import discord
from aiohttp import web
from discord import app_commands
from discord.ext import commands

from cogs.apply import ApplyButton, DecisionButton
from cogs.activity import OutcomeButton
from discipline import WarningThreadButton
from cogs.family_records import WorkoffButton
from cogs.moderation import KickWarningButton
from cogs.reports import LegacyPaidButton, ReportActionButton, ReportPanelView
from cogs.sbor import SborButton
from database import Database
from service_logs import DiscordErrorHandler, ensure_admin_channels

ROOT = Path(__file__).resolve().parent
log = logging.getLogger("shelby.http")
logger = logging.getLogger("shelby.bot")
EXTENSIONS = (
    "cogs.sbor",
    "cogs.reminders",
    "cogs.activity",
    "cogs.control",
    "cogs.family_records",
    "cogs.buyers",
    "cogs.diagnostics",
    "cogs.reports",
    "cogs.admin",
    "cogs.apply",
    #"cogs.members",
    "cogs.voice",
    "cogs.moderation",
    "cogs.system",
)


class ShelbyBot(commands.Bot):
    def __init__(self, *, intents: discord.Intents | None = None):
        if intents is None:
            intents = discord.Intents.none()
            intents.guilds = intents.members = intents.voice_states = True
            intents.guild_messages = True
            intents.message_content = True
        # Prefix commands are disabled; the buyers subscription reads guild messages.
        super().__init__(command_prefix=(), help_command=None, intents=intents)
        self.tree.on_error = self._on_app_command_error
        self.tree.interaction_check = self._command_access_check
        self.db = Database(str(ROOT / "data" / "shelby.sqlite3"))
        self._web_runner: web.AppRunner | None = None
        self._error_handler = DiscordErrorHandler()
        self._log_task: asyncio.Task | None = None
        self._admin_setup_lock = asyncio.Lock()

    async def _command_access_check(self, interaction: discord.Interaction) -> bool:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return True
        if interaction.user.guild_permissions.administrator or interaction.user.id == interaction.guild.owner_id:
            return True
        command = interaction.command
        if not command:
            return True
        rows = await self.db.fetchall("SELECT role_id FROM command_access WHERE guild_id=? AND command=?",
                                      (interaction.guild.id, command.qualified_name))
        if rows and not any(r["role_id"] in {role.id for role in interaction.user.roles} for r in rows):
            await interaction.response.send_message("Нет доступа к этой команде.", ephemeral=True)
            return False
        return True

    async def on_ready(self) -> None:
        async with self._admin_setup_lock:
            for guild in self.guilds:
                try:
                    channel = await ensure_admin_channels(guild, self.db)
                    if channel:
                        self._error_handler.channels[guild.id] = channel.id
                except discord.HTTPException:
                    logger.exception("Could not configure administration channels in guild %s", guild.id)
                except Exception:
                    logger.exception("Administration channel setup failed in guild %s", guild.id)

    async def _on_app_command_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError,
    ) -> None:
        if isinstance(error, app_commands.CheckFailure):
            message = getattr(error, "message", None) or "⛔ Недостаточно прав для этой команды."
            try:
                if interaction.response.is_done():
                    await interaction.followup.send(message, ephemeral=True)
                else:
                    await interaction.response.send_message(message, ephemeral=True)
            except discord.HTTPException:
                logger.exception("Could not send permission response")
            return
        logger.error(
            "Unhandled slash-command error for %s",
            interaction.command.qualified_name if interaction.command else "unknown command",
            exc_info=(type(error), error, error.__traceback__),
        )
        message = "Команда завершилась с ошибкой. Попробуйте позже; если проблема повторится, сообщите администрации."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            logger.exception("Could not send slash-command error response")

    @staticmethod
    async def _health(request: web.Request) -> web.Response:
        return web.Response(text="OK", status=200)

    async def _start_health_server(self) -> None:
        try:
            port = int(os.getenv("PORT", "10000"))
        except ValueError as exc:
            raise RuntimeError("PORT must be a valid TCP port number") from exc
        if not 1 <= port <= 65535:
            raise RuntimeError("PORT must be between 1 and 65535")

        app = web.Application()
        app.router.add_get("/", self._health)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, host="0.0.0.0", port=port)
        try:
            await site.start()
        except Exception:
            await runner.cleanup()
            raise
        self._web_runner = runner
        log.info("Render health endpoint listening on 0.0.0.0:%s", port)

    async def setup_hook(self) -> None:
        await self._start_health_server()
        await self.db.open(str(ROOT / "schema.sql"))
        self._error_handler.loop = asyncio.get_running_loop()
        logging.getLogger().addHandler(self._error_handler)
        self._log_task = asyncio.create_task(self._error_handler.deliver(self), name="discord-error-delivery")
        for extension in EXTENSIONS:
            await self.load_extension(extension)
        await self.db.execute("UPDATE applications SET review_claim_id=NULL WHERE status='pending'")
        self.add_dynamic_items(
            SborButton, ReportActionButton, LegacyPaidButton, ApplyButton,
            DecisionButton, KickWarningButton, OutcomeButton, WorkoffButton, WarningThreadButton,
        )
        self.add_view(ReportPanelView())
        try:
            await self.tree.sync()
        except discord.HTTPException:
            logger.exception("Slash command synchronization failed")

    async def close(self) -> None:
        try:
            logging.getLogger().removeHandler(self._error_handler)
            if self._log_task:
                self._log_task.cancel()
                try:
                    await self._log_task
                except asyncio.CancelledError:
                    pass
            if self._web_runner is not None:
                await self._web_runner.cleanup()
                self._web_runner = None
        finally:
            try:
                await self.db.close()
            finally:
                await super().close()
