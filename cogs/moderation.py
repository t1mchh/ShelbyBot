"""Family warning records, role tiers, and three-strike kick review."""
from __future__ import annotations

from discipline import create_warning_thread, due_date, warning_text, WarningThreadView, grant_warning_access
from datetime import datetime, timedelta, timezone

import asyncio
import logging
import re

import discord
from discord import app_commands
from discord.ext import commands

from utils import COLOR_GOLD, is_staff, now_iso, shelby_embed

log = logging.getLogger("shelby.moderation")
WARN_ROLE_TIERS: tuple[tuple[int, str, int, bool], ...] = (
    (1, "⚠️ Выговор [1/3]", 0xFFCC00, False),
    (2, "🚨 Выговор [2/3]", 0xFF4500, False),
    (3, "💀 На кик [3/3]", 0x990000, True),
)
KICK_BUTTON_TEMPLATE = r"shelby:warn:kick:(?P<guild_id>\d+):(?P<member_id>\d+)"


class KickWarningButton(discord.ui.DynamicItem[discord.ui.Button], template=KICK_BUTTON_TEMPLATE):
    """Persistent staff-only kick action on a 3/3 warning log."""

    def __init__(
        self,
        guild_id: int,
        member_id: int,
        *,
        item: discord.ui.Button | None = None,
    ):
        super().__init__(item or discord.ui.Button(
            label="Кикнуть с сервера",
            emoji="👢",
            style=discord.ButtonStyle.danger,
            custom_id=f"shelby:warn:kick:{guild_id}:{member_id}",
        ))
        self.guild_id = guild_id
        self.member_id = member_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Item,
        match: re.Match[str], /,
    ) -> KickWarningButton:
        return cls(int(match["guild_id"]), int(match["member_id"]), item=item)  # type: ignore[arg-type]

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        if not guild or guild.id != self.guild_id:
            await interaction.followup.send("Эта кнопка относится к другому серверу.", ephemeral=True)
            return

        staff_role_id = await interaction.client.db.get_setting(guild.id, "staff_role_id")  # type: ignore[attr-defined]
        if not isinstance(interaction.user, discord.Member) or not is_staff(interaction.user, staff_role_id or 0):
            await interaction.followup.send("Кикнуть по этой кнопке может только старший состав.", ephemeral=True)
            return

        count_row = await interaction.client.db.fetchone(  # type: ignore[attr-defined]
            "SELECT COUNT(*) AS count FROM warnings WHERE guild_id=? AND user_id=?",
            (guild.id, self.member_id),
        )
        count = int(count_row["count"]) if count_row else 0
        if count < 3:
            if interaction.message:
                try:
                    await interaction.message.edit(view=None)
                except discord.HTTPException:
                    log.exception("Could not remove stale kick button for member %s", self.member_id)
            await interaction.followup.send("У участника уже меньше трёх активных выговоров; кнопка отключена.", ephemeral=True)
            return

        member = guild.get_member(self.member_id)
        if member is None:
            try:
                member = await guild.fetch_member(self.member_id)
            except discord.NotFound:
                await interaction.followup.send("Участник уже покинул сервер.", ephemeral=True)
                return
            except (discord.Forbidden, discord.HTTPException):
                log.exception("Could not fetch member %s for three-strike kick", self.member_id)
                await interaction.followup.send("Не удалось получить участника. Проверьте права бота.", ephemeral=True)
                return

        try:
            await member.kick(reason="3/3 семейных выговоров")
        except discord.Forbidden:
            log.warning("Bot cannot kick member %s from guild %s", member.id, guild.id)
            await interaction.followup.send("У бота нет права кикнуть участника или его роль стоит ниже.", ephemeral=True)
            return
        except discord.HTTPException:
            log.exception("Discord failed to kick member %s from guild %s", member.id, guild.id)
            await interaction.followup.send("Discord не выполнил кик. Попробуйте позже.", ephemeral=True)
            return

        if interaction.message:
            try:
                embed = interaction.message.embeds[0] if interaction.message.embeds else shelby_embed(
                    "Семейный выговор", color=COLOR_GOLD,
                )
                embed.add_field(
                    name="Исключение подтверждено",
                    value=f"{interaction.user.mention}\n{now_iso()}",
                    inline=False,
                )
                await interaction.message.edit(embeds=[embed], view=None)
            except discord.NotFound:
                log.info("Warning log message was deleted after kicking member %s", member.id)
            except discord.HTTPException:
                log.exception("Could not mark warning log after kicking member %s", member.id)
        await interaction.followup.send(f"{member.mention} исключён с сервера за 3/3 семейных выговоров.", ephemeral=True)


class KickWarningView(discord.ui.View):
    def __init__(self, guild_id: int, member_id: int):
        super().__init__(timeout=None)
        self.add_item(KickWarningButton(guild_id, member_id))


class NukeConfirmView(discord.ui.View):
    def __init__(self, cog: ModerationCog, actor_id: int, channel: discord.TextChannel):
        super().__init__(timeout=60)
        self.cog = cog
        self.actor_id = actor_id
        self.channel = channel
        self.used = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.actor_id:
            await interaction.response.send_message("Подтверждение доступно только инициатору.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Подтвердить полную очистку", emoji="✅", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        if self.used:
            await interaction.followup.send("Подтверждение уже обработано.", ephemeral=True)
            return
        self.used = True
        guild = interaction.guild
        if not guild or not await self.cog._can_moderate(interaction):
            await interaction.followup.send("Недостаточно прав.", ephemeral=True)
            return
        channel = guild.get_channel(self.channel.id)
        if not isinstance(channel, discord.TextChannel) or interaction.channel_id != channel.id:
            await interaction.followup.send("Канал больше недоступен.", ephemeral=True)
            return
        settings = await self.cog.bot.db.get_all_settings(guild.id)  # type: ignore[attr-defined]
        protected = {"mod_log_channel_id", "error_log_channel_id", "reports_channel_id",
                     "apply_review_channel_id", "weekly_channel_id", "buyers_target_channel_id",
                     "buyers_source_channel_id", "sbor_channel_id", "reminder_channel_id"}
        if any(settings.get(key) == channel.id for key in protected):
            await interaction.followup.send(
                "Это служебный канал с карточками или журналами. Сначала перенастройте его через команды настройки.",
                ephemeral=True,
            )
            return
        replacement = None
        try:
            replacement = await channel.clone(reason=f"Очистка по запросу {self.actor_id}")
            await replacement.edit(position=channel.position, reason="Восстановление позиции канала")
            await self.cog.bot.db.replace_channel_id(guild.id, channel.id, replacement.id)  # type: ignore[attr-defined]
            await channel.delete(reason=f"Очистка по запросу {self.actor_id}")
        except Exception:
            log.exception("Could not replace channel %s", channel.id)
            if replacement:
                try:
                    await self.cog.bot.db.replace_channel_id(guild.id, replacement.id, channel.id)  # type: ignore[attr-defined]
                    await replacement.delete(reason="Отмена незавершённой очистки")
                except Exception:
                    log.exception("Could not remove replacement channel %s", replacement.id)
            await interaction.followup.send("Очистка не завершена. Проверьте права бота.", ephemeral=True)
            return
        try:
            await replacement.send("Канал очищен старшим составом.")
        except discord.HTTPException:
            log.exception("Could not notify replacement channel %s", replacement.id)
        await self.cog._write_log(guild, shelby_embed(
            "Канал очищен", f"{interaction.user.mention} пересоздал канал <#{replacement.id}> (старый ID {channel.id}).",
            color=COLOR_GOLD,
        ))
        await interaction.followup.send(f"Канал пересоздан: {replacement.mention}.", ephemeral=True)

    @discord.ui.button(label="Отмена", emoji="❌", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.used = True
        await interaction.response.edit_message(content="Очистка отменена.", view=None)


class ModerationCog(commands.Cog):
    @app_commands.command(name="discipline_repair", description="Восстановить доступ к ветке выговора")
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.guild_only()
    async def discipline_repair(self, interaction: discord.Interaction, warning_id: int) -> None:
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        row = await self.bot.db.fetchone("SELECT user_id,thread_id FROM warnings WHERE guild_id=? AND id=?",
                                         (guild.id, warning_id))
        if not row or not row["thread_id"]:
            await interaction.followup.send("Ветка не найдена в базе.", ephemeral=True)
            return
        try:
            thread = guild.get_thread(row["thread_id"]) or await guild.fetch_channel(row["thread_id"])
            member = guild.get_member(row["user_id"]) or await guild.fetch_member(row["user_id"])
            if not isinstance(thread, discord.Thread) or not thread.is_private() or not thread.parent:
                await interaction.followup.send("Приватная ветка недоступна.", ephemeral=True)
                return
            settings = await self.bot.db.get_all_settings(guild.id)
            staff_roles = [role for role in guild.roles if not role.is_default() and
                           (role.id == settings.get("staff_role_id") or thread.parent.permissions_for(role).manage_threads)]
            await grant_warning_access(thread.parent, member, warning_id, staff_roles)
            await thread.add_user(member)
        except discord.HTTPException:
            log.exception("Could not repair warning thread %s", warning_id, extra={"guild_id": guild.id})
            await interaction.followup.send("Не удалось восстановить доступ. Проверьте права бота и существование ветки.", ephemeral=True)
            return
        await interaction.followup.send("Доступ к ветке восстановлен.", ephemeral=True)

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._warn_role_lock = asyncio.Lock()

    async def _can_moderate(self, interaction: discord.Interaction) -> bool:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return False
        staff_id = await self.bot.db.get_setting(interaction.guild.id, "staff_role_id")  # type: ignore[attr-defined]
        return is_staff(interaction.user, staff_id or 0)

    @app_commands.command(name="clear", description="Удалить сообщения из текущего канала")
    async def clear(self, interaction: discord.Interaction, amount: app_commands.Range[int, 1, 100],
                    user: discord.Member | None = None) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._can_moderate(interaction) or not isinstance(interaction.channel, discord.TextChannel):
            await interaction.followup.send("Доступно старшему составу и администраторам в текстовом канале.", ephemeral=True)
            return
        try:
            messages = await interaction.channel.purge(
                limit=amount, check=lambda message: user is None or message.author.id == user.id,
                reason=f"Очистка по запросу {interaction.user.id}",
            )
        except discord.Forbidden:
            await interaction.followup.send("Боту не хватает прав удалять сообщения.", ephemeral=True)
            return
        except discord.HTTPException:
            log.exception("Could not purge channel %s", interaction.channel_id)
            await interaction.followup.send("Discord не завершил очистку. Проверьте журнал канала.", ephemeral=True)
            return
        await self._write_log(interaction.guild, shelby_embed(
            "Очистка сообщений", f"{interaction.user.mention} удалил {len(messages)} сообщений в {interaction.channel.mention}.",
            color=COLOR_GOLD,
        ))
        await interaction.followup.send(f"Удалено сообщений: **{len(messages)}**.", ephemeral=True)

    @app_commands.command(name="nuke_channel", description="Пересоздать текущий текстовый канал")
    async def nuke_channel(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._can_moderate(interaction) or not isinstance(interaction.channel, discord.TextChannel):
            await interaction.followup.send("Доступно старшему составу и администраторам в текстовом канале.", ephemeral=True)
            return
        await interaction.followup.send(
            "Удалить текущий канал и всю его историю? Это действие необратимо.",
            view=NukeConfirmView(self, interaction.user.id, interaction.channel), ephemeral=True,
        )

    @app_commands.command(name="slowmode", description="Установить медленный режим")
    async def slowmode(self, interaction: discord.Interaction, seconds: app_commands.Range[int, 0, 21600]) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await self._can_moderate(interaction) or not isinstance(interaction.channel, discord.TextChannel):
            await interaction.followup.send("Доступно старшему составу и администраторам в текстовом канале.", ephemeral=True)
            return
        try:
            await interaction.channel.edit(slowmode_delay=seconds, reason=f"Изменил {interaction.user.id}")
        except discord.Forbidden:
            await interaction.followup.send("Боту не хватает прав изменить канал.", ephemeral=True)
            return
        except discord.HTTPException:
            log.exception("Could not update slowmode")
            await interaction.followup.send("Не удалось изменить медленный режим.", ephemeral=True)
            return
        await self._write_log(interaction.guild, shelby_embed(
            "Медленный режим", f"{interaction.user.mention} установил {seconds} с в {interaction.channel.mention}.",
            color=COLOR_GOLD,
        ))
        await interaction.followup.send(f"Медленный режим установлен на **{seconds} с**.", ephemeral=True)

    async def _staff_check(self, interaction: discord.Interaction) -> bool:
        guild = interaction.guild
        staff_id = await self.bot.db.get_setting(guild.id, "staff_role_id") if guild else None  # type: ignore[attr-defined]
        if guild and isinstance(interaction.user, discord.Member) and is_staff(interaction.user, staff_id or 0):
            return True
        await interaction.followup.send("Команда доступна старшему составу и администраторам.", ephemeral=True)
        return False

    async def _sync_warn_roles(self, guild: discord.Guild, member: discord.Member) -> tuple[int, bool]:
        """Reconcile a member's warning role against the durable warning count."""
        async with self._warn_role_lock:
            return await self._sync_warn_roles_locked(guild, member)

    async def _sync_warn_roles_locked(self, guild: discord.Guild, member: discord.Member) -> tuple[int, bool]:
        row = await self.bot.db.fetchone(  # type: ignore[attr-defined]
            "SELECT COUNT(*) AS count FROM warnings WHERE guild_id=? AND user_id=?",
            (guild.id, member.id),
        )
        count = int(row["count"]) if row else 0
        active_tier = min(count, 3)
        roles_by_name = {role.name: role for role in guild.roles}
        target_role: discord.Role | None = None

        if active_tier:
            tier = WARN_ROLE_TIERS[active_tier - 1]
            target_role = roles_by_name.get(tier[1])
            if target_role is None:
                try:
                    target_role = await guild.create_role(
                        name=tier[1],
                        colour=discord.Colour(tier[2]),
                        hoist=tier[3],
                        reason=f"Автоматическая роль за {count} активных семейных выговоров",
                    )
                except discord.Forbidden:
                    log.warning("Missing Manage Roles permission to create warning role %s", tier[1])
                    return count, False
                except discord.HTTPException:
                    log.exception("Could not create warning role %s in guild %s", tier[1], guild.id)
                    return count, False

        warning_role_names = {item[1] for item in WARN_ROLE_TIERS}
        stale_roles = [
            role for role in member.roles
            if role.name in warning_role_names and (target_role is None or role.id != target_role.id)
        ]
        try:
            if stale_roles:
                await member.remove_roles(*stale_roles, reason="Синхронизация семейных выговоров")
            if target_role and target_role not in member.roles:
                await member.add_roles(target_role, reason=f"Активных семейных выговоров: {count}")
        except discord.Forbidden:
            log.warning("Missing permission or role hierarchy to sync warning roles for member %s", member.id)
            return count, False
        except discord.HTTPException:
            log.exception("Could not sync warning roles for member %s", member.id)
            return count, False
        return count, True

    async def _write_log(
        self,
        guild: discord.Guild,
        embed: discord.Embed,
        *,
        view: discord.ui.View | None = None,
    ) -> None:
        channel_id = await self.bot.db.get_setting(guild.id, "mod_log_channel_id")  # type: ignore[attr-defined]
        channel = guild.get_channel(channel_id) if channel_id else None
        if not isinstance(channel, discord.TextChannel):
            log.warning("Moderation log is not configured in guild %s", guild.id)
            return
        try:
            await channel.send(embed=embed, view=view)
        except discord.Forbidden:
            log.warning("Missing permission to write in mod log channel %s", channel.id)
        except discord.HTTPException:
            log.exception("Could not write warning log in guild %s", guild.id)

    @app_commands.command(name="warn", description="Выдать семейный выговор участнику")
    @app_commands.rename(member="участник", reason="причина")
    async def warn(self, interaction: discord.Interaction, member: discord.Member, reason: str,
                   workoff_condition: app_commands.Range[str, 1, 500],
                   workoff_days: app_commands.Range[int, 1, 90] = 7) -> None:
        if not interaction.guild:
            await interaction.response.send_message("Команда доступна только на сервере.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await self._staff_check(interaction):
            return
        guild = interaction.guild
        active_count = await self.bot.db.fetchone(
            "SELECT COUNT(*) AS cnt FROM warnings WHERE guild_id=? AND user_id=?",
            (guild.id, member.id),
        )
        if active_count and active_count["cnt"] >= 3:
            await interaction.followup.send(
                f"У {member.mention} уже максимальное количество выговоров (**3/3**). "
                "Сначала снимите лишние через `/unwarn` или `/clear_warns`, либо кикните участника.",
                ephemeral=True,
            )
            return
        warning_id = await self.bot.db.execute(  # type: ignore[attr-defined]
            "INSERT INTO warnings(guild_id,user_id,moderator_id,reason,created_at) VALUES(?,?,?,?,?)",
            (guild.id, member.id, interaction.user.id, reason[:1000], now_iso()),
        )
        due = (datetime.now(timezone.utc) + timedelta(days=workoff_days)).isoformat()
        await self.bot.db.execute("UPDATE warnings SET workoff_condition=?,workoff_due_at=? WHERE id=?",
                                  (workoff_condition, due, warning_id))
        count, role_synced = await self._sync_warn_roles(guild, member)
        embed = shelby_embed("Семейный выговор", color=COLOR_GOLD)
        embed.add_field(name="Участник", value=f"{member.mention} (`{member.id}`)", inline=False)
        embed.add_field(name="Выдал", value=interaction.user.mention, inline=True)
        embed.add_field(name="Номер", value=str(warning_id), inline=True)
        embed.add_field(name="Активно", value=f"{count} / 3" if count < 3 else f"{count} (ступень 3/3)", inline=True)
        embed.add_field(name="Причина", value=reason[:1000], inline=False)
        view = KickWarningView(guild.id, member.id) if count >= 3 else None
        await self._write_log(guild, embed, view=view)
        settings = await self.bot.db.get_all_settings(guild.id)
        channel = guild.get_channel(settings.get("discipline_channel_id", 0))
        thread = None
        if isinstance(channel, discord.TextChannel):
            staff_roles = [
                role for role in guild.roles if not role.is_default() and
                (role.id == settings.get("staff_role_id") or channel.permissions_for(role).manage_threads)
            ]
            thread = await create_warning_thread(channel, member, warning_id, staff_roles)
        if thread:
            mentions = " ".join(f"<@&{settings[key]}>" for key in ("leader_role_id", "deputy_role_id") if settings.get(key))
            try:
                message = await thread.send(
                    warning_text(warning_id, member, interaction.user, count, reason[:1000], workoff_condition,
                                 workoff_days, due_date(workoff_days), mentions),
                    allowed_mentions=discord.AllowedMentions(users=[member], roles=False, everyone=False),
                    view=WarningThreadView(warning_id),
                )
                await self.bot.db.execute("UPDATE warnings SET thread_id=?,thread_message_id=? WHERE id=?",
                                          (thread.id, message.id, warning_id))
            except discord.HTTPException:
                log.exception("Could not publish warning thread", extra={"guild_id": guild.id})
                thread = None
        result = f"Участнику {member.mention} выдан выговор №{warning_id}. Активно: **{count}**."
        if not role_synced:
            result += " Роль не удалось синхронизировать — проверьте право Manage Roles и иерархию ролей бота."
        result += f" Ветка: {thread.mention}." if thread else " Выговор записан, но ветка не создана. Проверьте настройку и права бота."
        await interaction.followup.send(result, ephemeral=True)

    @app_commands.command(name="warns", description="Показать семейные выговоры участника")
    @app_commands.rename(member="участник")
    async def warns(self, interaction: discord.Interaction, member: discord.Member) -> None:
        if not interaction.guild:
            await interaction.response.send_message("Команда доступна только на сервере.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await self._staff_check(interaction):
            return
        guild = interaction.guild
        rows = await self.bot.db.fetchall(  # type: ignore[attr-defined]
            "SELECT id,moderator_id,reason,created_at FROM warnings WHERE guild_id=? AND user_id=? ORDER BY id DESC LIMIT 10",
            (guild.id, member.id),
        )
        count = await self.bot.db.fetchone(  # type: ignore[attr-defined]
            "SELECT COUNT(*) AS count FROM warnings WHERE guild_id=? AND user_id=?",
            (guild.id, member.id),
        )
        embed = shelby_embed(f"Выговоры • {member.display_name}", color=COLOR_GOLD)
        embed.add_field(name="Активно", value=str(count["count"] if count else 0), inline=False)
        if rows:
            for row in rows:
                embed.add_field(
                    name=f"№{row['id']} • {row['created_at']}",
                    value=f"**Причина:** {discord.utils.escape_markdown(row['reason'][:900])}\n**Выдал:** <@{row['moderator_id']}>",
                    inline=False,
                )
        else:
            embed.description = "У участника нет семейных выговоров."
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="unwarn", description="Снять семейный выговор по номеру")
    @app_commands.rename(warning_id="номер")
    async def unwarn(self, interaction: discord.Interaction, warning_id: app_commands.Range[int, 1, 2_147_483_647]) -> None:
        if not interaction.guild:
            await interaction.response.send_message("Команда доступна только на сервере.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await self._staff_check(interaction):
            return
        guild = interaction.guild
        row = await self.bot.db.fetchone(  # type: ignore[attr-defined]
            "SELECT user_id,moderator_id,reason,created_at FROM warnings WHERE guild_id=? AND id=?",
            (guild.id, warning_id),
        )
        if not row:
            await interaction.followup.send("Выговор с таким номером не найден.", ephemeral=True)
            return
        await self.bot.db.execute("DELETE FROM warnings WHERE guild_id=? AND id=?", (guild.id, warning_id))  # type: ignore[attr-defined]
        member = guild.get_member(row["user_id"])
        count = 0
        role_synced = True
        if member is not None:
            count, role_synced = await self._sync_warn_roles(guild, member)
        else:
            remaining = await self.bot.db.fetchone(  # type: ignore[attr-defined]
                "SELECT COUNT(*) AS count FROM warnings WHERE guild_id=? AND user_id=?",
                (guild.id, row["user_id"]),
            )
            count = int(remaining["count"]) if remaining else 0
        embed = shelby_embed("Семейный выговор снят", color=COLOR_GOLD)
        embed.add_field(name="Участник", value=f"<@{row['user_id']}> (`{row['user_id']}`)", inline=False)
        embed.add_field(name="Снял", value=interaction.user.mention, inline=True)
        embed.add_field(name="Номер", value=str(warning_id), inline=True)
        embed.add_field(name="Осталось", value=str(count), inline=True)
        embed.add_field(name="Причина выговора", value=discord.utils.escape_markdown(row["reason"][:900]), inline=False)
        await self._write_log(guild, embed)
        result = f"Выговор №{warning_id} снят. Активно осталось: **{count}**."
        if member is not None and not role_synced:
            result += " Роли не удалось синхронизировать — проверьте права и иерархию ролей."
        await interaction.followup.send(result, ephemeral=True)

    @app_commands.command(name="clear_warns", description="Полностью очистить выговоры участника")
    @app_commands.rename(member="участник")
    async def clear_warns(self, interaction: discord.Interaction, member: discord.Member) -> None:
        if not interaction.guild:
            await interaction.response.send_message("Команда доступна только на сервере.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await self._staff_check(interaction):
            return
        guild = interaction.guild
        removed = await self.bot.db.clear_warnings(guild.id, member.id)  # type: ignore[attr-defined]
        count, role_synced = await self._sync_warn_roles(guild, member)
        embed = shelby_embed("Выговоры участника очищены", color=COLOR_GOLD)
        embed.add_field(name="Участник", value=f"{member.mention} (`{member.id}`)", inline=False)
        embed.add_field(name="Очистил", value=interaction.user.mention, inline=True)
        embed.add_field(name="Снято выговоров", value=str(removed), inline=True)
        await self._write_log(guild, embed)
        result = f"Выговоры {member.mention} очищены. Снято записей: **{removed}**."
        if count != 0:
            result += f" В базе осталось активных выговоров: **{count}**."
        if not role_synced:
            result += " Не удалось обновить роли — проверьте права и иерархию ролей бота."
        await interaction.followup.send(result, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ModerationCog(bot))
