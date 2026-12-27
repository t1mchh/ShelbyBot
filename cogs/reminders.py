"""Scheduled family event reminders in Moscow time."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils import COLOR_GOLD, shelby_embed

log = logging.getLogger("shelby.reminders")
MSK = timezone(timedelta(hours=3), "MSK")
DEFAULT_MINUTES_BEFORE = 15
DEFAULT_REPEAT_MINUTES = 0

DEFAULT_REMINDER_TITLE = "🥃 {event} | Сбор семьи"
DEFAULT_REMINDER_BODY = (
    "Старт в **{time} МСК** (осталось ~**{minutes} мин.**).\n\n"
    "Заряжаемся, берём всё нужное и заходим в войс. "
    "Подтягивайтесь без опозданий — работаем слаженно!"
)

DAILY = (
    ("Война за ресурсы", ("00:00", "02:00", "05:00", "07:00", "09:00", "13:15", "14:05", "17:15")),
    ("Захват литейного завода", ("14:55",)),
    ("Оставленные компоненты", ("16:05",)),
    ("Захват завода РП-тикетов", ("16:35", "20:55")),
    ("Ограбление оружейного завода", ("18:05", "19:45")),
    ("Теневая лаборатория", ("18:45",)),
    ("Захват бизнеса", ("22:30",)),
)


def events_for(day: datetime) -> list[tuple[str, str, str]]:
    events = [(name, clock, "") for name, times in DAILY for clock in times]
    if day.weekday() in (0, 2, 5):
        events.append(("Ограбление банка", "21:55", "Регистрация с 21:25 до 21:55."))
    else:
        events.append(("Захват авианосца", "21:55", ""))
    return events


def event_note(name: str, clock: str, day: datetime) -> str:
    if name != "Война за ресурсы":
        return ""
    if clock in ("13:15", "14:05", "17:15") and day.weekday() in (0, 2, 4, 6):
        return "Рейтинговая ВЗР · победа приносит 30 очков."
    return "Без рейтинга."


def format_reminder_text(template: str, fallback: str, *, event: str, time: str, minutes: int) -> str:
    try:
        return template.format(event=event, time=time, minutes=minutes)
    except (KeyError, ValueError, IndexError):
        log.warning("Invalid reminder template syntax, falling back to default: %r", template)
        return fallback.format(event=event, time=time, minutes=minutes)


class ReminderTextModal(discord.ui.Modal, title="Текст автонапоминаний"):
    title_input = discord.ui.TextInput(
        label="Заголовок ({event}, {time}, {minutes})",
        max_length=200,
    )
    body_input = discord.ui.TextInput(
        label="Основной текст ({event}, {time}, {minutes})",
        style=discord.TextStyle.paragraph,
        max_length=1500,
    )

    def __init__(self, current_title: str, current_body: str):
        super().__init__(timeout=300)
        self.title_input.default = current_title
        self.body_input.default = current_body

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            await interaction.response.send_message("Команда доступна только на сервере.", ephemeral=True)
            return
        new_title = str(self.title_input.value).strip()
        new_body = str(self.body_input.value).strip()
        db = interaction.client.db  # type: ignore[attr-defined]
        await db.set_setting(interaction.guild.id, "reminder_title_tpl", new_title)
        await db.set_setting(interaction.guild.id, "reminder_body_tpl", new_body)

        preview_title = format_reminder_text(
            new_title, DEFAULT_REMINDER_TITLE, event="Захват завода РП-тикетов", time="20:55", minutes=5
        )
        preview_body = format_reminder_text(
            new_body, DEFAULT_REMINDER_BODY, event="Захват завода РП-тикетов", time="20:55", minutes=5
        )
        embed = shelby_embed(preview_title, preview_body, color=COLOR_GOLD)
        await interaction.response.send_message(
            "Текст напоминаний обновлён! Вот как это будет выглядеть:",
            embed=embed,
            ephemeral=True,
        )


class RemindersCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        self.reminders.start()

    def cog_unload(self) -> None:
        self.reminders.cancel()

    @app_commands.command(name="reminder_setup", description="Настроить уведомления о семейных событиях")
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(
        channel="Канал уведомлений",
        role="Роль для упоминания",
        minutes_before="За сколько минут начать уведомления",
        repeat_minutes="Интервал повторов в минутах, 0 — один раз",
        enabled="Включить уведомления",
    )
    async def reminder_setup(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
        role: discord.Role | None = None,
        minutes_before: app_commands.Range[int, 1, 1440] | None = None,
        repeat_minutes: app_commands.Range[int, 0, 1440] | None = None,
        enabled: bool | None = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
            await interaction.followup.send("Команда доступна администраторам сервера.", ephemeral=True)
            return
        if role and role.is_default():
            await interaction.followup.send("Выберите роль кроме @everyone.", ephemeral=True)
            return
        values = {
            "reminder_channel_id": channel.id if channel else None,
            "reminder_role_id": role.id if role else None,
            "reminder_minutes_before": minutes_before,
            "reminder_repeat_minutes": repeat_minutes,
            "reminder_enabled": int(enabled) if enabled is not None else None,
        }
        db = self.bot.db  # type: ignore[attr-defined]
        for key, value in values.items():
            if value is not None:
                await db.set_setting(guild.id, key, value)
        settings = await db.get_all_settings(guild.id)
        channel_id = settings.get("reminder_channel_id", settings.get("sbor_channel_id"))
        role_id = settings.get("reminder_role_id", settings.get("staff_role_id"))
        embed = shelby_embed(
            "Настройки напоминаний",
            f"Канал — {f'<#{channel_id}>' if channel_id else 'не настроен'}\n"
            f"Роль — {f'<@&{role_id}>' if role_id else 'не настроена'}\n"
            f"Начать за {settings.get('reminder_minutes_before', DEFAULT_MINUTES_BEFORE)} мин.\n"
            f"Повтор — {settings.get('reminder_repeat_minutes', DEFAULT_REPEAT_MINUTES)} мин. (0 — один раз)\n"
            f"Уведомления — {'включены' if settings.get('reminder_enabled', 1) else 'выключены'}",
            color=COLOR_GOLD,
        )
        await interaction.followup.send(embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="reminder_text", description="Изменить заголовок и текст автонапоминаний")
    @app_commands.default_permissions(administrator=True)
    @app_commands.guild_only()
    async def reminder_text(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("Команда доступна только администраторам.", ephemeral=True)
            return
        db = self.bot.db  # type: ignore[attr-defined]
        current_title = await db.get_setting(guild.id, "reminder_title_tpl") or DEFAULT_REMINDER_TITLE
        current_body = await db.get_setting(guild.id, "reminder_body_tpl") or DEFAULT_REMINDER_BODY
        await interaction.response.send_modal(ReminderTextModal(str(current_title), str(current_body)))

    @tasks.loop(seconds=30)
    async def reminders(self) -> None:
        now = datetime.now(MSK)
        for guild in self.bot.guilds:
            try:
                settings = await self.bot.db.get_all_settings(guild.id)  # type: ignore[attr-defined]
                if not settings.get("reminder_enabled", 1):
                    continue
                channel_id = settings.get("reminder_channel_id", settings.get("sbor_channel_id"))
                channel = guild.get_channel(channel_id) if channel_id else None
                if not isinstance(channel, discord.TextChannel):
                    continue
                role_id = settings.get("reminder_role_id", settings.get("staff_role_id"))
                role = guild.get_role(role_id) if role_id else None
                lead = settings.get("reminder_minutes_before", DEFAULT_MINUTES_BEFORE)
                repeat = settings.get("reminder_repeat_minutes", DEFAULT_REPEAT_MINUTES)
                title_tpl = str(settings.get("reminder_title_tpl") or DEFAULT_REMINDER_TITLE)
                body_tpl = str(settings.get("reminder_body_tpl") or DEFAULT_REMINDER_BODY)
                await self._send_due(guild, channel, role, now, lead, repeat, title_tpl, body_tpl)
            except Exception:
                log.exception("Could not send family reminder in guild %s", guild.id)

    async def _send_due(
        self,
        guild: discord.Guild,
        channel: discord.TextChannel,
        role: discord.Role | None,
        now: datetime,
        lead: int,
        repeat: int,
        title_tpl: str,
        body_tpl: str,
    ) -> None:
        # The next event may be tomorrow when the reminder falls before midnight.
        for day_offset in range(3):
            day = now + timedelta(days=day_offset)
            for name, clock, note in events_for(day):
                hour, minute = map(int, clock.split(":"))
                start = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
                offsets = range(lead, 0, -repeat) if repeat > 0 else (lead,)
                # Only send the latest due reminder after a short interruption.
                due_offsets = [offset for offset in offsets if start - timedelta(minutes=offset) <= now < start]
                if not due_offsets:
                    continue
                offset = min(due_offsets)
                occurrence = f"{start.date()}|{clock}|{name}|{offset}"
                db = self.bot.db  # type: ignore[attr-defined]
                async with db.connection.execute(
                    "INSERT OR IGNORE INTO scheduled_reminders(guild_id,occurrence) VALUES(?,?)",
                    (guild.id, occurrence),
                ) as cursor:
                    claimed = cursor.rowcount == 1
                await db.connection.commit()
                if not claimed:
                    continue
                minutes = max(1, int((start - now).total_seconds() // 60 + 0.999))
                extra = note or event_note(name, clock, day)
                title = format_reminder_text(title_tpl, DEFAULT_REMINDER_TITLE, event=name, time=clock, minutes=minutes)
                body = format_reminder_text(body_tpl, DEFAULT_REMINDER_BODY, event=name, time=clock, minutes=minutes)
                if extra:
                    body += f"\n\n{extra}"
                embed = shelby_embed(title, body, color=COLOR_GOLD)
                await channel.send(
                    content=role.mention if role else None,
                    embed=embed,
                    allowed_mentions=discord.AllowedMentions(roles=[role] if role else [], everyone=False),
                )

    @reminders.before_loop
    async def before_reminders(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(RemindersCog(bot))