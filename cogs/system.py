"""Private host maintenance commands for the Discord server owner."""
from __future__ import annotations

import asyncio
import io
import logging
import platform
import sqlite3
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import discord
import psutil
from discord import app_commands
from discord.ext import commands

from utils import is_guild_owner, shelby_embed

log = logging.getLogger("shelby.system")
STARTED = time.monotonic()
OWNER_DENIED = "⛔ Эта команда доступна исключительно владельцу сервера."
ROOT = Path(__file__).resolve().parents[1]


async def owner_check(interaction: discord.Interaction) -> bool:
    if not is_guild_owner(interaction):
        raise app_commands.CheckFailure(OWNER_DENIED)
    return True


async def run_command(*args: str, timeout: float = 5) -> tuple[int, str]:
    process = await asyncio.create_subprocess_exec(
        *args, cwd=ROOT, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError):
        if process.returncode is None:
            process.kill()
        await process.communicate()
        raise
    return process.returncode or 0, (stdout or stderr).decode(errors="replace").strip()


def duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return f"{days} д. {hours} ч. {minutes} мин. {seconds} с."


def backup_database(path: Path) -> bytes:
    # SQLite's backup API includes committed WAL data in a consistent snapshot.
    with tempfile.TemporaryDirectory() as directory:
        target = Path(directory) / "shelby-backup.sqlite3"
        with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as source:
            with sqlite3.connect(target) as destination:
                source.backup(destination)
        return target.read_bytes()


class SystemCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db_path = ROOT / "data" / "shelby.sqlite3"

    async def audit(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if not guild:
            return
        channel_id = await self.bot.db.get_setting(guild.id, "mod_log_channel_id")
        channel = guild.get_channel(channel_id) if channel_id else None
        if isinstance(channel, discord.TextChannel):
            try:
                await channel.send(
                    f"🛠️ Владелец <@{interaction.user.id}> вызвал /{interaction.command.name if interaction.command else 'system'}.",
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except discord.HTTPException:
                log.exception("Could not audit system command in guild %s", guild.id, extra={"guild_id": guild.id})

    @app_commands.command(name="bot_status", description="Статус процесса ShelbyBot")
    @app_commands.check(owner_check)
    async def process_status(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        service = "Локальный запуск / не systemd"
        if platform.system() == "Linux":
            try:
                code, output = await run_command("systemctl", "is-active", "shelbybot")
                if code == 0:
                    service = output
                elif output in {"inactive", "failed", "activating", "deactivating"}:
                    service = output
            except (OSError, TimeoutError):
                log.info("systemd status unavailable")
        try:
            size = self.db_path.stat().st_size
        except OSError:
            size = 0
        embed = shelby_embed("Статус ShelbyBot")
        embed.add_field(name="Пинг Discord", value=f"{round(self.bot.latency * 1000)} мс")
        embed.add_field(name="Аптайм", value=duration(time.monotonic() - STARTED))
        embed.add_field(name="Служба", value=service)
        embed.add_field(name="Коги", value="\n".join(self.bot.cogs) or "Нет", inline=False)
        embed.add_field(name="SQLite", value=f"{size / 1024:.1f} КБ")
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="host_status", description="Ресурсы хоста ShelbyBot")
    @app_commands.check(owner_check)
    async def host_status(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        def collect() -> tuple[float, int, float, float, float, float, float, float]:
            memory = psutil.virtual_memory()
            disk = psutil.disk_usage("/")
            return (psutil.cpu_percent(interval=0.2), psutil.cpu_count() or 0,
                    memory.used / 2**20, memory.total / 2**20, memory.percent,
                    disk.used / 2**30, disk.total / 2**30, disk.percent)
        cpu, cores, used, total, percent, disk_used, disk_total, disk_pct = await asyncio.to_thread(collect)
        embed = shelby_embed("Состояние хоста")
        embed.add_field(name="ОС", value=f"{platform.system()} {platform.release()} · {platform.machine()}", inline=False)
        embed.add_field(name="Аптайм ОС", value=duration(time.time() - psutil.boot_time()), inline=False)
        embed.add_field(name="CPU", value=f"{cpu:.1f}% · {cores} ядер", inline=False)
        embed.add_field(name="RAM", value=f"{used:.0f} / {total:.0f} МБ · {percent}%", inline=False)
        embed.add_field(name="Диск /", value=f"{disk_used:.1f} / {disk_total:.1f} ГБ · {disk_pct}%", inline=False)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="git_status", description="Версия проекта на хосте")
    @app_commands.check(owner_check)
    async def git_status(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            branch_code, branch = await run_command("git", "rev-parse", "--abbrev-ref", "HEAD")
            commit_code, commit = await run_command("git", "log", "-1", "--format=%h|%s|%ci|%cr")
            if branch_code or commit_code:
                raise RuntimeError("Git repository unavailable")
            sha, title, date, relative = commit.split("|", 3)
        except (OSError, TimeoutError, ValueError, RuntimeError):
            log.exception("Could not read git status")
            await interaction.followup.send("Не удалось получить сведения Git на хосте.", ephemeral=True)
            return
        embed = shelby_embed("Версия ShelbyBot")
        for name, value in (("Ветка", branch), ("Коммит", sha), ("Название", title),
                            ("Дата коммита", date), ("Давность коммита", relative)):
            embed.add_field(name=name, value=value[:1024] or "—", inline=False)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="db_backup", description="Скачать консистентную копию SQLite")
    @app_commands.check(owner_check)
    async def db_backup(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        await self.audit(interaction)
        try:
            data = await asyncio.to_thread(backup_database, self.db_path)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            await interaction.followup.send(
                f"Копия создана {stamp} UTC · {len(data) / 1024:.1f} КБ",
                file=discord.File(io.BytesIO(data), filename=f"shelby-{stamp}.sqlite3"), ephemeral=True,
            )
        except (OSError, sqlite3.Error, discord.HTTPException):
            log.exception("Database backup failed")
            await interaction.followup.send("Не удалось создать или отправить копию базы.", ephemeral=True)

    @app_commands.command(name="bot_restart", description="Перезапустить службу ShelbyBot")
    @app_commands.check(owner_check)
    async def restart_service(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        await self.audit(interaction)
        if platform.system() != "Linux":
            await interaction.followup.send("Локальный запуск / не systemd.", ephemeral=True)
            return
        try:
            code, _ = await run_command("systemctl", "is-active", "shelbybot")
            if code:
                await interaction.followup.send("Служба shelbybot не активна или systemd недоступен.", ephemeral=True)
                return
            await interaction.followup.send("🔄 Перезапускаю службу shelbybot...", ephemeral=True)
            code, _ = await run_command("systemctl", "restart", "shelbybot", timeout=15)
            if code:
                log.error("systemctl restart exited with code %s", code)
        except (OSError, TimeoutError):
            log.exception("Could not restart shelbybot")
            if not interaction.is_expired():
                await interaction.followup.send("Не удалось перезапустить службу.", ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SystemCog(bot))
