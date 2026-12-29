"""Private warning threads."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import discord

log = logging.getLogger("shelby.discipline")
MSK = timezone(timedelta(hours=3))


def due_date(days: int, now: datetime | None = None) -> str:
    return ((now or datetime.now(MSK)).astimezone(MSK) + timedelta(days=days)).strftime("%d.%m.%Y")


def thread_name(warning_id: int, display_name: str) -> str:
    return f"Выговор #{warning_id} | {display_name}"[:100]


def warning_text(warning_id, member, issuer, count, reason, condition, days, due, mentions):
    return (
        f"⚠️ **Семейный выговор #{warning_id}**\n\n"
        f"👤 **Участник:** {member.mention}   (`{member.display_name}`)\n"
        f"👮 **Выдал:** `{issuer.display_name}`\n"
        f"📊 **Активно:** `{count} / 3`\n"
        f"📌 **Причина:** {reason}\n\n"
        f"✅ **Отработка:** **{condition}**\n"
        f"⏳ **Срок отработки:** в течение **{days} дней** (до **{due}**)\n\n"
        "💵 Если вы хотите оплатить выговор, то вам необходимо положить сумму за выговор на счет казны.\n\n"
        "✍️ Об отработке выговора пишите в эту ветку, прикладывая необходимые скриншоты.\n\n"
        "❌ Если вы не согласны с выговором, можете обжаловать его здесь же по форме:\n"
        f"1 — Подробное описание ситуации\n2 — Упоминание: {mentions or 'руководства семьи'}"
    )


async def grant_warning_access(channel, member, warning_id, staff_roles=()):
    for target in (*staff_roles, member):
        permissions = channel.overwrites_for(target)
        if permissions.view_channel and permissions.read_message_history and permissions.send_messages_in_threads and (
            target is member or permissions.manage_threads
        ):
            continue
        permissions.view_channel = True
        permissions.read_message_history = True
        permissions.send_messages_in_threads = True
        if target is not member:
            permissions.manage_threads = True
        await channel.set_permissions(target, overwrite=permissions,
                                      reason=f"Доступ к веткам выговоров #{warning_id}")


async def create_warning_thread(channel, member, warning_id, staff_roles=()):
    thread = None
    try:
        if channel.permissions_for(member.guild.default_role).view_channel:
            log.error("Discipline channel must be private", extra={"guild_id": member.guild.id})
            return None
        # Threads inherit parent permissions. Membership alone does not grant
        # View Channel or Read Message History on a private parent.
        await grant_warning_access(channel, member, warning_id, staff_roles)
        thread = await channel.create_thread(
            name=thread_name(warning_id, member.display_name),
            type=discord.ChannelType.private_thread, invitable=False,
        )
        await thread.add_user(member)
        return thread
    except discord.HTTPException:
        log.exception("Could not create or populate warning thread %s", warning_id,
                      extra={"guild_id": member.guild.id})
        if thread:
            try:
                await thread.delete(reason="Не удалось добавить участника")
            except discord.HTTPException:
                log.exception("Could not remove incomplete warning thread", extra={"guild_id": member.guild.id})
        return None


class WarningThreadButton(discord.ui.DynamicItem[discord.ui.Button], template=r"shelby:discipline:(?P<id>\d+):(?P<action>remove|close)"):
    def __init__(self, warning_id, action, item=None):
        super().__init__(item or discord.ui.Button(
            label="Отработал / Снять выговор" if action == "remove" else "Закрыть ветку",
            style=discord.ButtonStyle.success if action == "remove" else discord.ButtonStyle.secondary,
            custom_id=f"shelby:discipline:{warning_id}:{action}",
        ))
        self.warning_id, self.action = warning_id, action

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(int(match["id"]), match["action"], item)

    async def callback(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return
        if not (interaction.user.guild_permissions.manage_threads or interaction.user.guild_permissions.administrator):
            await interaction.followup.send("Доступно руководству с правом Manage Threads.", ephemeral=True)
            return
        db = interaction.client.db
        row = await db.fetchone("SELECT * FROM warnings WHERE guild_id=? AND id=? AND thread_id=?",
                                (guild.id, self.warning_id, interaction.channel_id))
        if not row:
            await interaction.followup.send("Выговор уже снят или ветка недоступна.", ephemeral=True)
            return
        if self.action == "remove":
            changed = await db.execute_changed("DELETE FROM warnings WHERE guild_id=? AND id=?", (guild.id, self.warning_id))
            if not changed:
                await interaction.followup.send("Выговор уже снят.", ephemeral=True)
                return
            member = guild.get_member(row["user_id"])
            cog = interaction.client.get_cog("ModerationCog")
            if member and cog:
                await cog._sync_warn_roles(guild, member)
            if cog:
                from utils import shelby_embed
                await cog._write_log(guild, shelby_embed("Выговор снят",
                    f"№{self.warning_id} · <@{row['user_id']}> · {interaction.user.mention}"))
        try:
            await interaction.channel.send(f"Выговор №{self.warning_id} снят." if self.action == "remove"
                                           else "Ветка закрыта руководством.")
            await interaction.channel.edit(archived=True, locked=True)
        except discord.HTTPException:
            log.exception("Could not archive warning thread", extra={"guild_id": guild.id})
        await interaction.followup.send("Действие выполнено.", ephemeral=True)


class WarningThreadView(discord.ui.View):
    def __init__(self, warning_id):
        super().__init__(timeout=None)
        for action in ("remove", "close"):
            self.add_item(WarningThreadButton(warning_id, action))
