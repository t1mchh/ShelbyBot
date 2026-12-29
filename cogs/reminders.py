"""Scheduled family event reminders in Moscow time."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands, tasks

from cogs.activity import outcome_view
from utils import COLOR_GOLD, shelby_embed, offer_channel_setup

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

DAY_MAP = {
    "пн": 0, "пон": 0, "mon": 0, "0": 0,
    "вт": 1, "вто": 1, "tue": 1, "1": 1,
    "ср": 2, "сре": 2, "wed": 2, "2": 2,
    "чт": 3, "чет": 3, "thu": 3, "3": 3,
    "пт": 4, "пят": 4, "fri": 4, "4": 4,
    "сб": 5, "суб": 5, "sat": 5, "5": 5,
    "вс": 6, "вос": 6, "sun": 6, "6": 6,
}
DAY_NAMES = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
CLOCK_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def parse_days(raw: str) -> str | None:
    """Return comma-separated weekday ints '0,2,4' or '' for every day; None if invalid."""
    text = raw.strip().lower()
    if not text or text in ("ежедневно", "каждый день", "все", "all", "daily", "*"):
        return ""
    parts = [p.strip() for p in re.split(r"[,;\s]+", text) if p.strip()]
    result: list[int] = []
    for p in parts:
        if p not in DAY_MAP:
            return None
        val = DAY_MAP[p]
        if val not in result:
            result.append(val)
    result.sort()
    return ",".join(str(d) for d in result)


def format_days(days_str: str) -> str:
    if not days_str:
        return "Ежедневно"
    nums = [int(x) for x in days_str.split(",") if x.isdigit()]
    return ", ".join(DAY_NAMES[n] for n in nums if 0 <= n <= 6)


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
        await db.set_text_setting(interaction.guild.id, "reminder_title_tpl", new_title)
        await db.set_text_setting(interaction.guild.id, "reminder_body_tpl", new_body)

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
        db = self.bot.db  # type: ignore[attr-defined]
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS custom_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                clock TEXT NOT NULL,
                days TEXT NOT NULL DEFAULT '',
                note TEXT NOT NULL DEFAULT '',
                enabled INTEGER NOT NULL DEFAULT 1
            )
            """
        )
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

    @app_commands.command(name="reminder_send", description="Вручную отправить семейное напоминание")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def reminder_send(
        self, interaction: discord.Interaction, event: app_commands.Range[str, 1, 100],
        time: str,
    ) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not interaction.guild or not CLOCK_RE.fullmatch(time):
            await interaction.followup.send("Укажите время в формате ЧЧ:ММ.", ephemeral=True)
            return
        db = self.bot.db  # type: ignore[attr-defined]
        settings = await db.get_all_settings(interaction.guild.id)
        channel_id = settings.get("reminder_channel_id", settings.get("sbor_channel_id"))
        channel = interaction.guild.get_channel(channel_id) if channel_id else None
        if not isinstance(channel, discord.TextChannel):
            await offer_channel_setup(interaction, "reminder_channel_id", "семейные-напоминания", staff_only=False)
            return
        role_id = settings.get("reminder_role_id", settings.get("staff_role_id"))
        role = interaction.guild.get_role(role_id) if role_id else None
        title_tpl = await db.get_text_setting(interaction.guild.id, "reminder_title_tpl") or DEFAULT_REMINDER_TITLE
        body_tpl = await db.get_text_setting(interaction.guild.id, "reminder_body_tpl") or DEFAULT_REMINDER_BODY
        now = datetime.now(MSK)
        hour, minute = map(int, time.split(":"))
        target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if target < now:
            target += timedelta(days=1)
        minutes = max(0, int((target - now).total_seconds() // 60 + 0.999))
        title = format_reminder_text(title_tpl, DEFAULT_REMINDER_TITLE, event=event, time=time, minutes=minutes)
        body = format_reminder_text(body_tpl, DEFAULT_REMINDER_BODY, event=event, time=time, minutes=minutes)
        try:
            await channel.send(content=role.mention if role else None,
                               embed=shelby_embed(title, body, color=COLOR_GOLD),
                               allowed_mentions=discord.AllowedMentions(roles=[role] if role else [], everyone=False))
        except discord.HTTPException:
            log.exception("Manual reminder failed in guild %s", interaction.guild.id)
            await interaction.followup.send("Не удалось отправить напоминание.", ephemeral=True)
        else:
            await interaction.followup.send("Напоминание отправлено.", ephemeral=True)

    @app_commands.command(name="reminder_text", description="Изменить заголовок и текст автонапоминаний")
    @app_commands.default_permissions(administrator=True)
    @app_commands.guild_only()
    async def reminder_text(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("Команда доступна только администраторам.", ephemeral=True)
            return
        db = self.bot.db  # type: ignore[attr-defined]
        current_title = await db.get_text_setting(guild.id, "reminder_title_tpl") or DEFAULT_REMINDER_TITLE
        current_body = await db.get_text_setting(guild.id, "reminder_body_tpl") or DEFAULT_REMINDER_BODY
        await interaction.response.send_modal(ReminderTextModal(str(current_title), str(current_body)))

    # --- Кастомные МП (хранятся в БД, без правки кода) ---

    @app_commands.command(name="event_add", description="Добавить кастомное МП в автонапоминания (без правки кода)")
    @app_commands.default_permissions(administrator=True)
    @app_commands.guild_only()
    @app_commands.describe(
        name="Название МП (например: Рейд)",
        time="Время начала по МСК в формате ЧЧ:ММ (например: 21:00)",
        days="Дни недели: пн,ср,пт или 0,2,4 или 'ежедневно'",
        note="Дополнительная заметка (необязательно)",
    )
    async def event_add(
        self,
        interaction: discord.Interaction,
        name: str,
        time: str,
        days: str = "ежедневно",
        note: str = "",
    ) -> None:
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("Команда доступна только администраторам.", ephemeral=True)
            return
        clock = time.strip()
        if not CLOCK_RE.match(clock):
            await interaction.response.send_message("Неверный формат времени. Используйте `ЧЧ:ММ`, например `21:00`.", ephemeral=True)
            return
        parsed_days = parse_days(days)
        if parsed_days is None:
            await interaction.response.send_message(
                "Не удалось распознать дни. Укажите например: `пн,ср,пт`, `сб,вс` или `ежедневно`.",
                ephemeral=True,
            )
            return
        db = self.bot.db  # type: ignore[attr-defined]
        event_id = await db.execute(
            "INSERT INTO custom_events(guild_id, name, clock, days, note, enabled) VALUES(?,?,?,?,?,1)",
            (guild.id, name.strip()[:100], clock, parsed_days, note.strip()[:300]),
        )
        embed = shelby_embed(
            "Кастомное МП добавлено",
            f"**ID:** `{event_id}`\n"
            f"**Название:** {name.strip()}\n"
            f"**Время:** {clock} МСК\n"
            f"**Дни:** {format_days(parsed_days)}"
            + (f"\n**Заметка:** {note.strip()}" if note.strip() else ""),
            color=COLOR_GOLD,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="event_list", description="Показать список кастомных МП")
    @app_commands.default_permissions(administrator=True)
    @app_commands.guild_only()
    async def event_list(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("Команда доступна только администраторам.", ephemeral=True)
            return
        db = self.bot.db  # type: ignore[attr-defined]
        rows = await db.fetchall(
            "SELECT id, name, clock, days, note FROM custom_events WHERE guild_id=? AND enabled=1 ORDER BY clock, id",
            (guild.id,),
        )
        if not rows:
            await interaction.response.send_message(
                "Кастомных МП пока нет. Добавить — `/event_add`.",
                ephemeral=True,
            )
            return
        lines = []
        for r in rows:
            line = f"**`#{r['id']}`** • **{r['name']}** — `{r['clock']} МСК` ({format_days(r['days'])})"
            if r["note"]:
                line += f"\n> {r['note']}"
            lines.append(line)
        embed = shelby_embed("Кастомные МП", "\n".join(lines), color=COLOR_GOLD)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="event_remove", description="Удалить кастомное МП по ID")
    @app_commands.default_permissions(administrator=True)
    @app_commands.guild_only()
    @app_commands.describe(event_id="ID кастомного МП из /event_list")
    async def event_remove(self, interaction: discord.Interaction, event_id: int) -> None:
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("Команда доступна только администраторам.", ephemeral=True)
            return
        db = self.bot.db  # type: ignore[attr-defined]
        row = await db.fetchone(
            "SELECT name FROM custom_events WHERE guild_id=? AND id=?",
            (guild.id, event_id),
        )
        if not row:
            await interaction.response.send_message(f"Кастомное МП с ID `{event_id}` не найдено.", ephemeral=True)
            return
        await db.execute("DELETE FROM custom_events WHERE guild_id=? AND id=?", (guild.id, event_id))
        await interaction.response.send_message(
            f"Кастомное МП **`#{event_id}` {row['name']}** удалено из автонапоминаний.",
            ephemeral=True,
        )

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
                title_tpl = await self.bot.db.get_text_setting(guild.id, "reminder_title_tpl") or DEFAULT_REMINDER_TITLE  # type: ignore[attr-defined]
                body_tpl = await self.bot.db.get_text_setting(guild.id, "reminder_body_tpl") or DEFAULT_REMINDER_BODY  # type: ignore[attr-defined]
                await self._send_due(guild, channel, role, now, lead, repeat, title_tpl, body_tpl)
            except Exception:
                log.exception("Could not send family reminder in guild %s", guild.id)

    async def _custom_events_for(self, guild_id: int, day: datetime) -> list[tuple[str, str, str]]:
        db = self.bot.db  # type: ignore[attr-defined]
        rows = await db.fetchall(
            "SELECT name, clock, days, note FROM custom_events WHERE guild_id=? AND enabled=1",
            (guild_id,),
        )
        wd = str(day.weekday())
        result: list[tuple[str, str, str]] = []
        for r in rows:
            days_str = str(r["days"] or "")
            if not days_str or wd in days_str.split(","):
                result.append((r["name"], r["clock"], r["note"] or ""))
        return result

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
        db = self.bot.db  # type: ignore[attr-defined]
        for day_offset in range(3):
            day = now + timedelta(days=day_offset)
            overrides = await self.bot.db.fetchall(
                "SELECT * FROM event_overrides WHERE guild_id=?", (guild.id,)
            )
            mapping = {r["event_key"]: r for r in overrides}
            base = []
            used = set()
            for name, clock, note in events_for(day):
                key = f"{name}@{clock}" if f"{name}@{clock}" in mapping else name
                row = mapping.get(key)
                if row:
                    used.add(key)
                    if row["enabled"] and (not row["days"] or str(day.weekday()) in row["days"].split(",")):
                        base.append((row["name"], row["clock"], row["note"]))
                else:
                    base.append((name, clock, note))
            for key, row in mapping.items():
                if key not in used and key not in {n for n, _ in DAILY} | {"Ограбление банка", "Захват авианосца"} and "@" not in key and row["enabled"] and (
                    not row["days"] or str(day.weekday()) in row["days"].split(",")
                ):
                    base.append((row["name"], row["clock"], row["note"]))
            all_events = base + await self._custom_events_for(guild.id, day)
            for name, clock, note in all_events:
                hour, minute = map(int, clock.split(":"))
                start = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
                if not start - timedelta(minutes=lead) <= now < start + timedelta(hours=2):
                    continue
                occurrence = f"{start.date()}|{clock}|{name}"
                row = await db.fetchone(
                    "SELECT * FROM reminder_cards WHERE guild_id=? AND occurrence=?", (guild.id, occurrence)
                )
                if row and row["status"] in ("won", "lost"):
                    continue
                started = now >= start
                if row and row["status"] == "started":
                    continue
                minutes = max(0, int((start - now).total_seconds() // 60 + 0.999))
                extra = note or event_note(name, clock, day)
                title = format_reminder_text(title_tpl, DEFAULT_REMINDER_TITLE, event=name, time=clock, minutes=minutes)
                body = format_reminder_text(body_tpl, DEFAULT_REMINDER_BODY, event=name, time=clock, minutes=minutes)
                if extra:
                    body += f"\n\n{extra}"
                embed = shelby_embed(title, body, color=COLOR_GOLD)
                if started:
                    embed.add_field(name="Статус", value="🟢 Мероприятие началось. Отметьте результат.")
                try:
                    if row and row["message_id"]:
                        old_channel = guild.get_channel(row["channel_id"])
                        if isinstance(old_channel, discord.TextChannel):
                            try:
                                await old_channel.get_partial_message(row["message_id"]).edit(
                                    embed=embed, view=outcome_view(row["message_id"]) if started else None,
                                    allowed_mentions=discord.AllowedMentions.none(),
                                )
                                await db.execute("UPDATE reminder_cards SET status=? WHERE guild_id=? AND occurrence=?",
                                                 ("started" if started else "upcoming", guild.id, occurrence))
                                continue
                            except discord.NotFound:
                                pass
                    message = await channel.send(
                        content=role.mention if role else None, embed=embed,
                        allowed_mentions=discord.AllowedMentions(roles=[role] if role else [], everyone=False),
                    )
                    await db.execute(
                        """INSERT INTO reminder_cards(guild_id,occurrence,channel_id,message_id,starts_at,event_name,status)
                           VALUES(?,?,?,?,?,?,?) ON CONFLICT(guild_id,occurrence) DO UPDATE SET
                           channel_id=excluded.channel_id,message_id=excluded.message_id,status=excluded.status""",
                        (guild.id, occurrence, channel.id, message.id, start.isoformat(), name,
                         "started" if started else "upcoming"),
                    )
                    if started:
                        await message.edit(view=outcome_view(message.id))
                except discord.HTTPException:
                    log.exception("Could not update reminder %s in guild %s", occurrence, guild.id)

    @reminders.before_loop
    async def before_reminders(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(RemindersCog(bot))
