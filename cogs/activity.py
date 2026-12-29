"""Family activity, event outcomes and weekly summaries."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils import COLOR_GOLD, is_staff, now_iso, shelby_embed

log = logging.getLogger("shelby.activity")
MSK = timezone(timedelta(hours=3), "MSK")


def voice_eligible(member) -> bool:
    voice = member.voice
    return bool(not member.bot and voice and not (
        voice.self_deaf or voice.deaf or voice.self_mute or voice.mute or voice.suppress
    ))


def voice_channel_eligible(channel, guild, private_ids: set[int]) -> bool:
    if guild.afk_channel and channel.id == guild.afk_channel.id:
        return False
    if channel.id in private_ids:
        return not channel.user_limit and channel.overwrites_for(guild.default_role).connect is not False
    return True


async def staff_allowed(bot, interaction: discord.Interaction) -> bool:
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return False
    role = await bot.db.get_setting(interaction.guild.id, "staff_role_id")
    return is_staff(interaction.user, role or 0)


class OutcomeButton(discord.ui.DynamicItem[discord.ui.Button], template=r"shelby:outcome:(?P<id>\d+):(?P<result>won|lost)"):
    def __init__(self, card_id: int, result: str, *, item=None):
        super().__init__(item or discord.ui.Button(
            label="Выиграли / взяли" if result == "won" else "Провалили / не взяли",
            emoji="✅" if result == "won" else "❌",
            style=discord.ButtonStyle.success if result == "won" else discord.ButtonStyle.danger,
            custom_id=f"shelby:outcome:{card_id}:{result}",
        ))
        self.card_id, self.result = card_id, result

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(int(match["id"]), match["result"], item=item)

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        bot = interaction.client
        if not await staff_allowed(bot, interaction):
            await interaction.followup.send("Доступно старшему составу.", ephemeral=True)
            return
        db = bot.db
        row = await db.fetchone(
            "SELECT occurrence FROM reminder_cards WHERE guild_id=? AND message_id=? AND status='started'",
            (interaction.guild.id, self.card_id),
        )
        if not row:
            await interaction.followup.send("Результат уже записан или мероприятие недоступно.", ephemeral=True)
            return
        changed = await db.execute_changed(
            "UPDATE reminder_cards SET status=?,resolved_by=?,resolved_at=? WHERE guild_id=? AND message_id=? AND status='started'",
            (self.result, interaction.user.id, now_iso(), interaction.guild.id, self.card_id),
        ) == 1
        if not changed:
            await interaction.followup.send("Результат уже записан.", ephemeral=True)
            return
        if interaction.message:
            embed = interaction.message.embeds[0] if interaction.message.embeds else shelby_embed("Результат")
            embed.add_field(name="Результат", value=("✅ Победа" if self.result == "won" else "❌ Не взяли")
                            + f" · {interaction.user.mention}", inline=False)
            embed.colour = discord.Colour.green() if self.result == "won" else discord.Colour.red()
            try:
                await interaction.message.edit(embed=embed, view=None)
            except discord.HTTPException:
                log.exception("Could not update outcome message %s", self.card_id)
        await interaction.followup.send("Результат сохранён.", ephemeral=True)


def outcome_view(message_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    for result in ("won", "lost"):
        view.add_item(OutcomeButton(message_id, result))
    return view


async def activity_rows(db, guild_id: int, since: str, until: str):
    return await db.fetchall(
        """SELECT author_id AS user_id, COUNT(*) AS total, COUNT(*) AS attending FROM reports
           WHERE guild_id=? AND status IN ('approved','paid')
           AND reviewed_at>=? AND reviewed_at<? GROUP BY author_id""",
        (guild_id, since, until),
    )


class ActivityCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.weekly.start()
        self.voice_tracker.start()

    def cog_unload(self):
        self.weekly.cancel()
        self.voice_tracker.cancel()

    @tasks.loop(seconds=60)
    async def voice_tracker(self) -> None:
        minute = int(datetime.now(timezone.utc).timestamp()) // 60
        for guild in self.bot.guilds:
            if guild.unavailable:
                continue
            entries = []
            try:
                private_rows = await self.bot.db.fetchall(
                    "SELECT channel_id FROM temporary_voice_channels WHERE guild_id=?", (guild.id,)
                )
                private_ids = {row["channel_id"] for row in private_rows}
                for channel in guild.voice_channels + guild.stage_channels:
                    if not voice_channel_eligible(channel, guild, private_ids):
                        continue
                    eligible = [m for m in channel.members if voice_eligible(m)]
                    if len(eligible) >= 2:
                        entries.extend((guild.id, m.id, minute) for m in eligible)
                db = self.bot.db
                if entries:
                    await db.execute_many(
                        "INSERT OR IGNORE INTO voice_activity_minutes(guild_id,user_id,minute) VALUES(?,?,?)",
                        entries,
                    )
                await db.execute("DELETE FROM voice_activity_minutes WHERE guild_id=? AND minute<?",
                                 (guild.id, minute - 60*24*90))
            except Exception:
                log.exception("Voice activity tracking failed for guild %s", guild.id)

    @voice_tracker.before_loop
    async def before_voice_tracker(self):
        await self.bot.wait_until_ready()

    async def voice_minutes(self, guild_id: int, since: datetime, until: datetime) -> dict[int, int]:
        rows = await self.bot.db.fetchall(
            """SELECT user_id,COUNT(*) AS minutes FROM voice_activity_minutes
               WHERE guild_id=? AND minute>=? AND minute<? GROUP BY user_id""",
            (guild_id, int(since.timestamp())//60, int(until.timestamp())//60),
        )
        return {r["user_id"]: r["minutes"] for r in rows}

    async def _summary(self, guild: discord.Guild, since: datetime, until: datetime | None = None) -> discord.Embed:
        db = self.bot.db
        until = until or datetime.now(timezone.utc)
        rows = await activity_rows(db, guild.id, since.astimezone(timezone.utc).isoformat(),
                                   until.astimezone(timezone.utc).isoformat())
        counts: dict[int, int] = {}
        for row in rows:
            counts[row["user_id"]] = counts.get(row["user_id"], 0) + row["attending"]
        voice = await self.voice_minutes(guild.id, since, until)
        # One point per completed 30 voice minutes, capped at 6 per day.
        daily = await db.fetchall(
            """SELECT user_id, (minute+180)/1440 AS day, COUNT(*) AS minutes FROM voice_activity_minutes
               WHERE guild_id=? AND minute>=? AND minute<? GROUP BY user_id, (minute+180)/1440""",
            (guild.id, int(since.timestamp())//60, int(until.timestamp())//60),
        )
        voice_points: dict[int, int] = {}
        for row in daily:
            uid = row["user_id"]
            voice_points[uid] = voice_points.get(uid, 0) + min(6, row["minutes"] // 30)
        ids = counts.keys() | voice.keys()
        ranked = sorted(ids, key=lambda uid: (-(counts.get(uid, 0) + voice_points.get(uid, 0)), -voice.get(uid, 0), uid))[:15]
        outcomes = await db.fetchone(
            """SELECT SUM(status='won') AS won,SUM(status='lost') AS lost FROM reminder_cards
               WHERE guild_id=? AND starts_at>=? AND starts_at<?""",
            (guild.id, since.astimezone(MSK).isoformat(), until.astimezone(MSK).isoformat()),
        )
        return shelby_embed(
            "📊 Актив семьи",
            f"С {since.astimezone(MSK):%d.%m.%Y %H:%M} МСК\n"
            f"Побед: {outcomes['won'] or 0} · Не взяли: {outcomes['lost'] or 0}\n\n"
            + ("\n".join(
                f"{i}. <@{uid}> — **{counts.get(uid, 0) + voice_points.get(uid, 0)}** балл. · "
                f"войс {voice.get(uid, 0)//60}ч {voice.get(uid, 0)%60}м · одобренные отчёты {counts.get(uid, 0)}"
                for i, uid in enumerate(ranked, 1)
            ) or "Активности пока нет."),
            color=COLOR_GOLD,
        )

    @app_commands.command(name="activity", description="Актив семьи за последние 7 дней")
    @app_commands.guild_only()
    async def activity(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await staff_allowed(self.bot, interaction):
            await interaction.followup.send("Доступно старшему составу.", ephemeral=True)
            return
        await interaction.followup.send(embed=await self._summary(interaction.guild, datetime.now(MSK)-timedelta(days=7)), ephemeral=True)

    @app_commands.command(name="inactive", description="Состав без отметок о сборах и отчётов")
    @app_commands.guild_only()
    async def inactive(self, interaction: discord.Interaction, days: app_commands.Range[int, 1, 90] = 7) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await staff_allowed(self.bot, interaction):
            await interaction.followup.send("Доступно старшему составу.", ephemeral=True)
            return
        from config import RANK_ROLE_IDS
        guild = interaction.guild
        now = datetime.now(timezone.utc)
        rows = await activity_rows(self.bot.db, guild.id, (now-timedelta(days=days)).isoformat(), now.isoformat())
        active = {r["user_id"] for r in rows if r["attending"] > 0}
        voice = await self.voice_minutes(guild.id, now-timedelta(days=days), now)
        active.update(uid for uid, minutes in voice.items() if minutes >= 30)
        members = [m for m in guild.members if not m.bot and m.joined_at and
                   m.joined_at < datetime.now(timezone.utc)-timedelta(days=days) and
                   any(r.id in RANK_ROLE_IDS.values() for r in m.roles) and m.id not in active]
        text = "\n".join(m.mention for m in members[:100]) or "Не найдено."
        await interaction.followup.send(f"Без отметок за {days} дн. — {len(members)}\n{text[:3800]}", ephemeral=True,
                                        allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="weekly_setup", description="Настроить канал недельных итогов")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def weekly_setup(self, interaction: discord.Interaction, channel: discord.TextChannel) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.bot.db.set_setting(interaction.guild.id, "weekly_channel_id", channel.id)
        await interaction.followup.send(f"Итоги будут публиковаться в {channel.mention}.", ephemeral=True)

    @tasks.loop(minutes=5)
    async def weekly(self):
        now = datetime.now(MSK)
        monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        for guild in self.bot.guilds:
            try:
                channel_id = await self.bot.db.get_setting(guild.id, "weekly_channel_id")
                channel = guild.get_channel(channel_id) if channel_id else None
                if not isinstance(channel, discord.TextChannel):
                    continue
                key = monday.date().isoformat()
                row = await self.bot.db.fetchone("SELECT message_id FROM weekly_summaries WHERE guild_id=? AND week_start=?", (guild.id,key))
                embed = await self._summary(guild, monday-timedelta(days=7), monday)
                embed.title = "📋 Итоги прошлой недели"
                if row and row["message_id"]:
                    try:
                        await channel.get_partial_message(row["message_id"]).edit(embed=embed)
                        continue
                    except discord.NotFound:
                        pass
                message = await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                await self.bot.db.execute("INSERT OR REPLACE INTO weekly_summaries VALUES(?,?,?)", (guild.id,key,message.id))
            except discord.HTTPException:
                log.exception("Weekly summary failed for guild %s", guild.id)

    @weekly.before_loop
    async def before_weekly(self):
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ActivityCog(bot))
