"""Role requests with modal intake and persistent staff decisions."""
from __future__ import annotations

import asyncio
import logging
import re

import discord
from discord import app_commands
from discord.ext import commands

from cogs.admin import RANKS
from config import RANK_ROLE_IDS, SHELBY_ROLE_ID
from utils import COLOR_GOLD, is_staff, now_iso, shelby_embed, offer_channel_setup

log = logging.getLogger("shelby.apply")


def validate_request(name: str, static_id: str, rank: str) -> tuple[str, str, int]:
    name = " ".join(name.replace("|", " ").split())
    static_id = static_id.strip()
    if len(name) < 3 or len(name) > 32:
        raise ValueError("Имя должно содержать от 3 до 32 символов.")
    if not static_id.isascii() or not static_id.isdigit() or len(static_id) > 10:
        raise ValueError("Статик ID должен содержать от 1 до 10 цифр.")
    if not rank.isascii() or not rank.isdigit() or not 1 <= int(rank) <= 9:
        raise ValueError("Ранг должен быть целым числом от 1 до 9.")
    return name, static_id, int(rank)


def role_nickname(rank: int, name: str, static_id: str) -> str:
    return f"{rank} | {name} | {static_id}"[:32]


class ApplyPanelView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)
        self.add_item(ApplyButton())


class ApplyButton(discord.ui.DynamicItem[discord.ui.Button], template=r"shelby:apply:start"):
    def __init__(self, *, item: discord.ui.Button | None = None):
        super().__init__(item or discord.ui.Button(
            label="Подать заявку на роль", style=discord.ButtonStyle.primary,
            custom_id="shelby:apply:start",
        ))

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Item,
                             match: re.Match[str], /) -> ApplyButton:
        return cls(item=item)  # type: ignore[arg-type]

    async def callback(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            await interaction.response.send_message("Доступно только на сервере.", ephemeral=True)
            return
        # A modal must be the initial response. Recheck on submit as well.
        try:
            async with asyncio.timeout(1.5):
                pending = await interaction.client.db.fetchone(  # type: ignore[attr-defined]
                    "SELECT id FROM applications WHERE guild_id=? AND user_id=? AND status='pending'",
                    (interaction.guild.id, interaction.user.id),
                )
        except TimeoutError:
            await interaction.response.send_message("Не удалось проверить заявку. Попробуйте позже.", ephemeral=True)
            return
        if pending:
            await interaction.response.send_message("Твоя заявка уже на рассмотрении у старшего состава.", ephemeral=True)
            return
        await interaction.response.send_modal(RoleRequestModal())


class RoleRequestModal(discord.ui.Modal, title="Запрос роли • Shelby Family"):
    rp_name = discord.ui.TextInput(label="Имя и Фамилия в игре", placeholder="Например: Alexandr Shelby",
                                   min_length=3, max_length=32)
    static_id = discord.ui.TextInput(label="Статик ID", placeholder="Например: 30056", min_length=1, max_length=10)
    rank_num = discord.ui.TextInput(label="Ваш ранг (число от 1 до 9)", placeholder="Например: 2",
                                   min_length=1, max_length=2)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if not guild:
            await interaction.followup.send("Доступно только на сервере.", ephemeral=True)
            return
        try:
            name, static_id, rank = validate_request(str(self.rp_name), str(self.static_id), str(self.rank_num))
        except ValueError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return
        db = interaction.client.db  # type: ignore[attr-defined]
        channel_id = await db.get_setting(guild.id, "apply_review_channel_id")
        channel = guild.get_channel(channel_id) if channel_id else None
        if not isinstance(channel, discord.TextChannel):
            await interaction.followup.send("Канал проверки не настроен. Обратитесь к администратору.", ephemeral=True)
            return
        application_id = await db.create_role_application(guild.id, interaction.user.id, name, static_id, rank)
        if application_id is None:
            await interaction.followup.send("Твоя заявка уже на рассмотрении у старшего состава.", ephemeral=True)
            return
        staff_id = await db.get_setting(guild.id, "staff_role_id")
        staff = guild.get_role(staff_id) if staff_id else None
        embed = shelby_embed(f"Запрос роли №{application_id}", color=COLOR_GOLD)
        embed.add_field(name="Аккаунт", value=f"{interaction.user.mention} (`{interaction.user.id}`)", inline=False)
        embed.add_field(name="Дата регистрации", value=discord.utils.format_dt(interaction.user.created_at, "F"), inline=False)
        embed.add_field(name="Имя", value=discord.utils.escape_markdown(name), inline=True)
        embed.add_field(name="Статик", value=static_id, inline=True)
        embed.add_field(name="Ранг", value=str(rank), inline=True)
        embed.add_field(name="Новый ник", value=discord.utils.escape_markdown(role_nickname(rank, name, static_id)), inline=False)
        try:
            message = await channel.send(content=staff.mention if staff else None, embed=embed,
                                         view=DecisionView(application_id),
                                         allowed_mentions=discord.AllowedMentions(roles=[staff] if staff else [], everyone=False))
        except discord.HTTPException:
            log.exception("Could not publish role request %s", application_id)
            await db.execute("UPDATE applications SET status='rejected',rejection_reason=? WHERE id=?",
                             ("Не удалось отправить в канал проверки", application_id))
            await interaction.followup.send("Не удалось отправить заявку. Попробуйте позже.", ephemeral=True)
            return
        await db.execute("UPDATE applications SET staff_message_id=? WHERE id=?", (message.id, application_id))
        await interaction.followup.send("Заявка отправлена старшему составу. Ожидай проверки.", ephemeral=True)


class DecisionView(discord.ui.View):
    def __init__(self, application_id: int) -> None:
        super().__init__(timeout=None)
        self.add_item(DecisionButton(application_id, "approve"))
        self.add_item(DecisionButton(application_id, "reject"))


async def reviewer_allowed(interaction: discord.Interaction) -> bool:
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return False
    staff_id = await interaction.client.db.get_setting(interaction.guild.id, "staff_role_id")  # type: ignore[attr-defined]
    return is_staff(interaction.user, staff_id or 0)


async def finish_message(interaction: discord.Interaction, application_id: int, title: str,
                         color: discord.Colour, detail: str = "") -> None:
    if not interaction.message:
        return
    embed = interaction.message.embeds[0] if interaction.message.embeds else shelby_embed(f"Запрос №{application_id}")
    embed.color = color
    embed.add_field(name=title, value=f"{interaction.user.mention} · {now_iso()}" + (f"\n{detail}" if detail else ""), inline=False)
    try:
        await interaction.message.edit(embed=embed, view=None)
    except discord.HTTPException:
        log.exception("Could not update role request message %s", application_id)


async def notify_user(interaction: discord.Interaction, user_id: int, message: str) -> None:
    try:
        user = interaction.client.get_user(user_id) or await interaction.client.fetch_user(user_id)
        await user.send(message)
    except discord.HTTPException:
        log.warning("Could not notify applicant %s by DM", user_id)
        if interaction.message:
            try:
                await interaction.message.reply("ЛС закрыты или недоступны. Уведомление сохранено в карточке заявки.",
                                                allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                log.exception("Could not record DM failure for application")


class DecisionButton(discord.ui.DynamicItem[discord.ui.Button],
                     template=r"shelby:apply:(?P<action>approve|reject):(?P<id>\d+)"):
    def __init__(self, application_id: int, action: str, *, item: discord.ui.Button | None = None):
        super().__init__(item or discord.ui.Button(
            label="Одобрить" if action == "approve" else "Отклонить",
            emoji="✅" if action == "approve" else "❌",
            style=discord.ButtonStyle.success if action == "approve" else discord.ButtonStyle.danger,
            custom_id=f"shelby:apply:{action}:{application_id}",
        ))
        self.application_id, self.action = application_id, action

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Item,
                             match: re.Match[str], /) -> DecisionButton:
        return cls(int(match["id"]), match["action"], item=item)  # type: ignore[arg-type]

    async def callback(self, interaction: discord.Interaction) -> None:
        if self.action == "reject":
            # Opening a modal must be the initial response, so bound the lookup.
            try:
                async with asyncio.timeout(1.5):
                    allowed = await reviewer_allowed(interaction)
            except TimeoutError:
                allowed = False
            if not allowed:
                await interaction.response.send_message("Нет доступа.", ephemeral=True)
                return
            await interaction.response.send_modal(RejectModal(self.application_id, interaction.channel_id))
            return
        await interaction.response.defer(ephemeral=True)
        if not await reviewer_allowed(interaction):
            await interaction.followup.send("Доступно старшему составу и администраторам.", ephemeral=True)
            return
        guild = interaction.guild
        assert guild is not None
        db = interaction.client.db  # type: ignore[attr-defined]
        if not await db.claim_application_review(self.application_id, guild.id, interaction.user.id):
            await interaction.followup.send("Заявка уже обработана или проверяется.", ephemeral=True)
            return
        row = await db.fetchone("SELECT * FROM applications WHERE id=? AND guild_id=?", (self.application_id, guild.id))
        assert row is not None
        try:
            member = guild.get_member(row["user_id"])
            if member is None:
                try:
                    member = await guild.fetch_member(row["user_id"])
                except discord.NotFound:
                    await db.finish_application_review(self.application_id, guild.id, interaction.user.id, "rejected", "Участник покинул сервер")
                    await finish_message(interaction, self.application_id, "Участник покинул сервер", discord.Colour.red())
                    await interaction.followup.send("Участник покинул сервер.", ephemeral=True)
                    return
            rank_name = next((title for number, title, _ in RANKS if number == row["rank_num"]), None)
            role_id = RANK_ROLE_IDS.get(row["rank_num"])
            role = (guild.get_role(role_id) if role_id else
                    discord.utils.get(guild.roles, name=f"[{row['rank_num']}] {rank_name}") if rank_name else None)
            bot_member = guild.me
            family_role = guild.get_role(SHELBY_ROLE_ID)
            if (not family_role or not bot_member or family_role >= bot_member.top_role
                    or family_role.managed or family_role.is_default()):
                await db.release_application_review(self.application_id, guild.id, interaction.user.id)
                await interaction.followup.send("Роль Shelby не найдена или недоступна боту.", ephemeral=True)
                return
            actor = interaction.user
            if (not role or not bot_member or not role < bot_member.top_role
                    or not isinstance(actor, discord.Member)
                    or (actor.id != guild.owner_id and (role >= actor.top_role or member.top_role >= actor.top_role))
                    or member.top_role >= bot_member.top_role or member.id == guild.owner_id):
                await db.release_application_review(self.application_id, guild.id, interaction.user.id)
                await interaction.followup.send("Роль отсутствует или иерархия не позволяет изменить участника.", ephemeral=True)
                return
            starter_id = await db.get_setting(guild.id, "starter_role_id")
            starter = guild.get_role(starter_id) if starter_id else None
            rank_names = {f"[{number}] {title}" for number, title, _ in RANKS if number not in RANK_ROLE_IDS}
            old_roles = [r for r in member.roles if r.id in RANK_ROLE_IDS.values() or r.name in rank_names or (starter and r.id == starter.id)]
            if any(r >= bot_member.top_role for r in old_roles):
                await db.release_application_review(self.application_id, guild.id, interaction.user.id)
                await interaction.followup.send("Бот не может снять одну из ролей участника.", ephemeral=True)
                return
            roles = [r for r in member.roles if r not in old_roles]
            if role not in roles:
                roles.append(role)
            if family_role not in roles:
                roles.append(family_role)
            await member.edit(roles=roles, reason=f"Одобрение заявки {self.application_id} пользователем {actor.id}")
            warning = ""
            try:
                await member.edit(nick=role_nickname(row["rank_num"], row["rp_name"], row["static_id"]),
                                  reason=f"Одобрение заявки {self.application_id}")
            except discord.Forbidden:
                warning = "⚠️ Ник не изменён из-за прав Discord."
            except discord.HTTPException:
                log.exception("Could not change nickname for %s", member.id)
                warning = "⚠️ Discord не изменил ник."
            await db.finish_application_review(self.application_id, guild.id, actor.id, "approved")
            await finish_message(interaction, self.application_id, "Одобрено", discord.Colour.green(), warning)
            await notify_user(interaction, member.id, f"Заявка одобрена. Твой ранг — {row['rank_num']}.")
            await interaction.followup.send("Заявка одобрена. " + warning, ephemeral=True)
        except discord.HTTPException:
            log.exception("Could not approve role request %s", self.application_id)
            await db.release_application_review(self.application_id, guild.id, interaction.user.id)
            await interaction.followup.send("Discord не выполнил изменение ролей. Проверьте права бота.", ephemeral=True)


class RejectModal(discord.ui.Modal, title="Причина отклонения"):
    reason = discord.ui.TextInput(label="Причина отклонения", style=discord.TextStyle.paragraph, max_length=500)

    def __init__(self, application_id: int, channel_id: int | None):
        super().__init__()
        self.application_id = application_id
        self.channel_id = channel_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        if not await reviewer_allowed(interaction) or not interaction.guild:
            await interaction.followup.send("Доступно старшему составу и администраторам.", ephemeral=True)
            return
        guild = interaction.guild
        db = interaction.client.db  # type: ignore[attr-defined]
        if not await db.claim_application_review(self.application_id, guild.id, interaction.user.id):
            await interaction.followup.send("Заявка уже обработана или проверяется.", ephemeral=True)
            return
        row = await db.fetchone("SELECT user_id FROM applications WHERE id=? AND guild_id=?", (self.application_id, guild.id))
        assert row is not None
        reason = str(self.reason).strip()
        await db.finish_application_review(self.application_id, guild.id, interaction.user.id, "rejected", reason)
        # Modal interactions do not carry the original message, so fetch it by stored ID.
        full = await db.fetchone("SELECT staff_message_id FROM applications WHERE id=?", (self.application_id,))
        channel = guild.get_channel(self.channel_id) if self.channel_id else None
        if isinstance(channel, discord.TextChannel) and full and full["staff_message_id"]:
            try:
                message = await channel.fetch_message(full["staff_message_id"])
                embed = message.embeds[0] if message.embeds else shelby_embed(f"Запрос №{self.application_id}")
                embed.color = discord.Colour.red()
                embed.add_field(name="Отклонено", value=f"{interaction.user.mention} · {now_iso()}\n{reason}", inline=False)
                await message.edit(embed=embed, view=None)
            except discord.HTTPException:
                log.exception("Could not update rejected request %s", self.application_id)
        await notify_user(interaction, row["user_id"], f"Заявка отклонена. Причина: {reason}. Подай заявку заново после исправления.")
        await interaction.followup.send("Заявка отклонена.", ephemeral=True)


class ApplyCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="setup_apply", description="Опубликовать панель запроса роли")
    async def setup_apply(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        if (not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator
                or not isinstance(interaction.channel, discord.TextChannel)):
            await interaction.followup.send("Команда доступна администраторам в текстовом канале.", ephemeral=True)
            return
        review_id = await self.bot.db.get_setting(interaction.guild.id, "apply_review_channel_id")
        if not isinstance(interaction.guild.get_channel(review_id) if review_id else None, discord.TextChannel):
            await offer_channel_setup(interaction, "apply_review_channel_id", "проверка-заявок")
            return
        try:
            await interaction.channel.send(
                embed=shelby_embed(
                    "🎭 ВЕРИФИКАЦИЯ • SHELBY FAMILY",
                    "Для получения роли и доступа к каналам семьи нажми кнопку "
                    "**«Подать заявку на роль»** ниже и заполни короткую форму.\n\n"
                    "### 📋 Что указать в форме\n"
                    "• **Имя и Фамилия** — как в игре, на латинице. Пример `Ivan Ivanov`\n"
                    "• **Статик ID** — только цифры. Пример `67`\n"
                    "• **Ранг** — число от `1` до `9` согласно рангу семьи\n\n"
                    "> ⏳ **После отправки**\n"
                    "> Дождись проверки старшим составом. После одобрения бот выдаст роль, "
                    "попробует сменить ник на `Ранг | Имя Фамилия | Статик` "
                    "и отправит уведомление в ЛС, если они доступны.",
                    color=COLOR_GOLD,
                ),
                view=ApplyPanelView(),
            )
        except discord.HTTPException:
            log.exception("Could not publish role request panel")
            await interaction.followup.send("Не удалось отправить панель.", ephemeral=True)
            return
        await interaction.followup.send("Панель опубликована.", ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ApplyCog(bot))
