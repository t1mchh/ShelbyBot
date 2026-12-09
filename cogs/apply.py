"""Family intake panel with private threads or private text-channel fallback."""
from __future__ import annotations

import logging
import re

import discord
from discord import app_commands
from discord.ext import commands

from utils import (
    COLOR_GOLD, ChannelSetupView, is_staff, shelby_embed, visible_channel_overwrites,
)

log = logging.getLogger("shelby.apply")
APPLY_TEMPLATE = r"shelby:apply:start"
APPLY_CLOSE_TEMPLATE = r"shelby:apply:close:(?P<id>\d+)"


class ApplyPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(ApplyButton())


class ApplyButton(discord.ui.DynamicItem[discord.ui.Button], template=APPLY_TEMPLATE):
    def __init__(self, *, item: discord.ui.Button | None = None):
        super().__init__(item or discord.ui.Button(
            label="Подать заявку в семью", emoji="📨", style=discord.ButtonStyle.primary,
            custom_id="shelby:apply:start",
        ))

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Item, match: re.Match[str], /
    ) -> ApplyButton:
        return cls(item=item)  # type: ignore[arg-type]

    async def callback(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        parent = interaction.channel
        if not guild or not isinstance(parent, discord.TextChannel):
            await interaction.response.send_message("Панель должна находиться в текстовом канале сервера.", ephemeral=True)
            return
        bot = interaction.client
        existing = await bot.db.fetchone(  # type: ignore[attr-defined]
            "SELECT id,thread_id FROM applications WHERE guild_id=? AND user_id=? AND status IN ('creating','open') ORDER BY id DESC LIMIT 1",
            (guild.id, interaction.user.id),
        )
        if existing and existing["thread_id"]:
            try:
                active_channel = await bot.fetch_channel(existing["thread_id"])
                if isinstance(active_channel, (discord.Thread, discord.TextChannel)) and not getattr(active_channel, "archived", False):
                    await interaction.response.send_message(f"У вас уже открыта заявка: <#{active_channel.id}>.", ephemeral=True)
                    return
            except discord.NotFound:
                pass
            except discord.Forbidden:
                await interaction.response.send_message("У вас уже есть активная заявка. Обратитесь к старшему составу.", ephemeral=True)
                return
            except discord.HTTPException:
                log.exception("Could not check existing application for %s", interaction.user.id)
                await interaction.response.send_message("Не удалось проверить ваши заявки. Попробуйте позже.", ephemeral=True)
                return
            await bot.db.finish_application(existing["id"], existing["thread_id"], "closed")  # type: ignore[attr-defined]
        claim_id = await bot.db.claim_application(guild.id, interaction.user.id)  # type: ignore[attr-defined]
        if claim_id is None:
            await interaction.response.send_message("У вас уже есть активная заявка.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        application_channel: discord.Thread | discord.TextChannel | None = None
        staff_role_id = await bot.db.get_setting(guild.id, "staff_role_id")  # type: ignore[attr-defined]
        staff_role = guild.get_role(staff_role_id) if staff_role_id else None
        try:
            if guild.premium_tier < 2:
                overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {
                    guild.default_role: discord.PermissionOverwrite(view_channel=False),
                    interaction.user: discord.PermissionOverwrite(
                        view_channel=True, send_messages=True, read_message_history=True,
                        attach_files=True, embed_links=True,
                    ),
                }
                bot_member = guild.me
                if bot_member:
                    overwrites[bot_member] = discord.PermissionOverwrite(
                        view_channel=True, send_messages=True, read_message_history=True,
                        manage_channels=True, manage_messages=True,
                    )
                if staff_role:
                    overwrites[staff_role] = discord.PermissionOverwrite(
                        view_channel=True, send_messages=True, read_message_history=True,
                        attach_files=True, embed_links=True,
                    )
                safe_name = re.sub(r"[^a-zA-Zа-яА-ЯёЁ0-9-]+", "-", interaction.user.name.lower()).strip("-")
                application_channel = await guild.create_text_channel(
                    f"заявка-{(safe_name or 'участник')[:70]}-{interaction.user.id}",
                    category=parent.category,
                    overwrites=overwrites,
                    reason=f"Семейная заявка от {interaction.user} ({interaction.user.id})",
                )
            else:
                application_channel = await parent.create_thread(
                    name=f"Заявка • {interaction.user.display_name}"[:100],
                    type=discord.ChannelType.private_thread,
                    invitable=False,
                    reason=f"Семейная заявка от {interaction.user} ({interaction.user.id})",
                )
                await application_channel.add_user(interaction.user)
                if staff_role:
                    for staff_member in staff_role.members:
                        if staff_member.bot:
                            continue
                        try:
                            await application_channel.add_user(staff_member)
                        except discord.Forbidden:
                            log.warning("Could not add staff member %s to application %s", staff_member.id, claim_id)
                        except discord.HTTPException:
                            log.exception("Could not add staff member %s to application %s", staff_member.id, claim_id)

            close_view = ApplicationCloseView(claim_id)
            content = f"{staff_role.mention}\n" if staff_role else ""
            content += (
                f"{interaction.user.mention}, укажите **игровой ник, статик и возраст**, "
                "затем зайдите в голосовой канал приёмной. Сотрудник семьи закроет заявку после проверки."
            )
            await application_channel.send(
                content,
                view=close_view,
                allowed_mentions=discord.AllowedMentions(
                    users=[interaction.user], roles=[staff_role] if staff_role else [], everyone=False,
                ),
            )
            await bot.db.finish_application(claim_id, application_channel.id, "open")  # type: ignore[attr-defined]
        except discord.Forbidden:
            if application_channel:
                try:
                    await application_channel.delete(reason="Не удалось открыть заявку полностью")
                except discord.HTTPException:
                    log.exception("Could not clean failed application channel %s", application_channel.id)
            await bot.db.finish_application(claim_id, application_channel.id if application_channel else None, "failed")  # type: ignore[attr-defined]
            await interaction.followup.send("Не удалось создать приватную заявку. Проверьте права бота.", ephemeral=True)
            return
        except discord.HTTPException:
            log.exception("Could not create application channel")
            if application_channel:
                try:
                    await application_channel.delete(reason="Не удалось открыть заявку полностью")
                except discord.HTTPException:
                    log.exception("Could not clean failed application channel %s", application_channel.id)
            await bot.db.finish_application(claim_id, application_channel.id if application_channel else None, "failed")  # type: ignore[attr-defined]
            await interaction.followup.send("Discord не выполнил создание заявки. Попробуйте позже.", ephemeral=True)
            return
        await interaction.followup.send(f"Приватная заявка создана: {application_channel.mention}", ephemeral=True)


class ApplicationCloseView(discord.ui.View):
    def __init__(self, application_id: int):
        super().__init__(timeout=None)
        self.add_item(ApplicationCloseButton(application_id))


class ApplicationCloseButton(discord.ui.DynamicItem[discord.ui.Button], template=APPLY_CLOSE_TEMPLATE):
    def __init__(self, application_id: int, *, item: discord.ui.Button | None = None):
        super().__init__(item or discord.ui.Button(
            label="Закрыть заявку", emoji="🔒", style=discord.ButtonStyle.danger,
            custom_id=f"shelby:apply:close:{application_id}",
        ))
        self.application_id = application_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Item, match: re.Match[str], /
    ) -> ApplicationCloseButton:
        return cls(int(match["id"]), item=item)  # type: ignore[arg-type]

    async def callback(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("Команда доступна только на сервере.", ephemeral=True)
            return
        row = await interaction.client.db.fetchone(  # type: ignore[attr-defined]
            "SELECT user_id,thread_id FROM applications WHERE id=? AND guild_id=? AND status='open'",
            (self.application_id, guild.id),
        )
        if not row:
            await interaction.response.send_message("Заявка уже закрыта или не найдена.", ephemeral=True)
            return
        staff_id = await interaction.client.db.get_setting(guild.id, "staff_role_id")  # type: ignore[attr-defined]
        if interaction.user.id != row["user_id"] and not is_staff(interaction.user, staff_id or 0):
            await interaction.response.send_message("Закрыть заявку может её автор или старший состав.", ephemeral=True)
            return
        target = interaction.channel if interaction.channel_id == row["thread_id"] else None
        if not isinstance(target, (discord.Thread, discord.TextChannel)):
            await interaction.response.send_message("Канал заявки уже удалён.", ephemeral=True)
            await interaction.client.db.finish_application(self.application_id, row["thread_id"], "closed")  # type: ignore[attr-defined]
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            await target.delete(reason=f"Заявка закрыта пользователем {interaction.user.id}")
        except discord.Forbidden:
            await interaction.followup.send("Боту не хватает прав удалить канал заявки.", ephemeral=True)
            return
        except discord.HTTPException:
            log.exception("Could not delete application channel %s", target.id)
            await interaction.followup.send("Не удалось закрыть заявку. Попробуйте позже.", ephemeral=True)
            return
        await interaction.client.db.finish_application(self.application_id, row["thread_id"], "closed")  # type: ignore[attr-defined]
        await interaction.followup.send("Заявка закрыта, приватный канал удалён.", ephemeral=True)


class ApplyCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="setup_apply", description="Создать панель приёма в семью")
    async def setup_apply(self, interaction: discord.Interaction) -> None:
        if not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("Команда доступна администраторам.", ephemeral=True)
            return
        guild = interaction.guild
        if not guild:
            await interaction.response.send_message("Команда доступна только на сервере.", ephemeral=True)
            return
        channel_id = await self.bot.db.get_setting(guild.id, "apply_channel_id")  # type: ignore[attr-defined]
        channel = guild.get_channel(channel_id) if channel_id else None
        if not isinstance(channel, discord.TextChannel):
            async def publish_panel(_component: discord.Interaction, selected: discord.TextChannel) -> str:
                return await self._publish_panel(selected)

            overwrites = visible_channel_overwrites(
                guild, bot_member=guild.me,
                staff_role=guild.get_role(await self.bot.db.get_setting(guild.id, "staff_role_id") or 0),  # type: ignore[attr-defined]
            )
            await interaction.response.send_message(
                "Канал заявок не настроен или удалён. Выберите текстовый канал либо создайте новый автоматически.",
                view=ChannelSetupView(
                    setting_key="apply_channel_id", channel_name="заявки-в-семью",
                    guild_id=guild.id, actor_id=interaction.user.id,
                    overwrites=overwrites, on_complete=publish_panel,
                ), ephemeral=True,
            )
            return
        try:
            result = await self._publish_panel(channel)
        except discord.Forbidden:
            await interaction.response.send_message("У бота нет прав отправить панель в выбранный канал.", ephemeral=True)
        except discord.HTTPException:
            log.exception("Could not publish application panel in channel %s", channel.id)
            await interaction.response.send_message("Не удалось опубликовать панель. Попробуйте позже.", ephemeral=True)
        else:
            await interaction.response.send_message(result, ephemeral=True)

    async def _publish_panel(self, channel: discord.TextChannel) -> str:
        embed = shelby_embed(
            "Приём в Shelby Family",
            "Нажмите кнопку, чтобы открыть приватную заявку с сотрудником семьи.",
            color=COLOR_GOLD,
        )
        message = await channel.send(embed=embed, view=ApplyPanelView())
        return f"Панель заявок опубликована: {message.jump_url}"


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ApplyCog(bot))
