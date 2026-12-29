"""Shared helpers used by bot extensions."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
import logging

import discord

COLOR_GRAPHITE = discord.Colour(0x282828)
COLOR_GOLD = discord.Colour(0xC6A052)
FOOTER = "Shelby Family • Nova RP"
log = logging.getLogger("shelby.utils")


class _SetupChannelSelect(discord.ui.ChannelSelect):
    def __init__(self, view: ChannelSetupView):
        super().__init__(
            channel_types=[discord.ChannelType.text],
            placeholder="Выберите текстовый канал",
            custom_id=f"shelby:setup:{view.setting_key}:select",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        if isinstance(view, ChannelSetupView) and self.values:
            channel = self.values[0]
            if isinstance(channel, discord.TextChannel):
                await view.complete(interaction, channel)


class _CreateSetupChannel(discord.ui.Button):
    def __init__(self, view: ChannelSetupView):
        super().__init__(
            label="Создать новый автоматически",
            emoji="✨",
            style=discord.ButtonStyle.success,
            custom_id=f"shelby:setup:{view.setting_key}:create",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        if isinstance(view, ChannelSetupView):
            await view.complete(interaction, None)


class ChannelSetupView(discord.ui.View):
    """One-shot channel picker with a safe create-and-continue fallback."""

    def __init__(
        self,
        *,
        setting_key: str,
        channel_name: str,
        guild_id: int,
        actor_id: int,
        overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite],
        on_complete: Callable[[discord.Interaction, discord.TextChannel], Awaitable[str]],
    ):
        super().__init__(timeout=180)
        self.setting_key = setting_key
        self.channel_name = channel_name
        self.guild_id = guild_id
        self.actor_id = actor_id
        self.overwrites = overwrites
        self.on_complete = on_complete
        self.add_item(_SetupChannelSelect(self))
        self.add_item(_CreateSetupChannel(self))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.actor_id or not interaction.guild or interaction.guild.id != self.guild_id:
            await interaction.response.send_message("Эта настройка была открыта другим администратором.", ephemeral=True)
            return False
        if not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.manage_channels:
            await interaction.response.send_message("Настроить канал может администратор с правом управления каналами.", ephemeral=True)
            return False
        return True



    async def complete(self, interaction: discord.Interaction, channel: discord.TextChannel | None) -> None:
        if not await self.interaction_check(interaction):
            return
        await interaction.response.defer()
        try:
            if channel is None:
                assert interaction.guild is not None
                channel = await interaction.guild.create_text_channel(
                    self.channel_name,
                    overwrites=self.overwrites,
                    reason=f"Автонастройка Shelby по запросу {interaction.user.id}",
                )
            await interaction.client.db.set_setting(self.guild_id, self.setting_key, channel.id)  # type: ignore[attr-defined]
            result = await self.on_complete(interaction, channel)
            await interaction.edit_original_response(content=result, view=None)
        except discord.Forbidden:
            log.warning("Missing permissions to configure channel %s", self.setting_key)
            await interaction.edit_original_response(content="Боту не хватает прав для настройки или создания канала.", view=None)
        except discord.HTTPException:
            log.exception("Discord API error while configuring channel %s", self.setting_key)
            await interaction.edit_original_response(content="Discord не выполнил настройку канала. Попробуйте позже.", view=None)
        except Exception:
            log.exception("Unexpected error while configuring channel %s", self.setting_key)
            await interaction.edit_original_response(content="Не удалось завершить настройку. Проверьте логи бота.", view=None)


async def offer_channel_setup(interaction: discord.Interaction, key: str, name: str, *, staff_only: bool = True) -> None:
    """Offer channel setup after the command has deferred its response."""
    guild = interaction.guild
    member = interaction.user
    if not guild or not isinstance(member, discord.Member):
        return
    if not member.guild_permissions.administrator:
        await interaction.followup.send("Канал не настроен. Попросите администратора настроить его через /setup.", ephemeral=True)
        return
    staff_id = await interaction.client.db.get_setting(guild.id, "staff_role_id")
    staff = guild.get_role(staff_id) if staff_id else None
    if staff_only and not staff:
        await interaction.followup.send("Сначала настройте роль старшего состава через /setup.", ephemeral=True)
        return

    async def completed(_component: discord.Interaction, channel: discord.TextChannel) -> str:
        return f"Канал {channel.mention} настроен. Повторите команду."

    await interaction.followup.send(
        "Канал не настроен или удалён. Выбрать существующий или создать новый?",
        ephemeral=True,
        view=ChannelSetupView(
            setting_key=key, channel_name=name, guild_id=guild.id, actor_id=member.id,
            overwrites=visible_channel_overwrites(guild, bot_member=guild.me, staff_role=staff, staff_only=staff_only),
            on_complete=completed,
        ),
    )


def visible_channel_overwrites(
    guild: discord.Guild,
    *,
    bot_member: discord.Member | None,
    staff_role: discord.Role | None = None,
    staff_only: bool = False,
) -> dict[discord.abc.Snowflake, discord.PermissionOverwrite]:
    everyone = discord.PermissionOverwrite(view_channel=not staff_only, send_messages=False)
    overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {guild.default_role: everyone}
    if staff_role:
        overwrites[staff_role] = discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True, embed_links=True
        )
    if bot_member:
        overwrites[bot_member] = discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True, embed_links=True,
            manage_channels=True, manage_messages=True, create_private_threads=True,
            send_messages_in_threads=True, manage_threads=True,
        )
    return overwrites


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def shelby_embed(
    title: str,
    description: str | None = None,
    *,
    color: discord.Colour = COLOR_GRAPHITE,
) -> discord.Embed:
    embed = discord.Embed(title=title, description=description, color=color, timestamp=datetime.now(timezone.utc))
    embed.set_footer(text=FOOTER)
    return embed


def is_staff(member: discord.Member, staff_role_id: int) -> bool:
    return member.guild_permissions.administrator or any(role.id == staff_role_id for role in member.roles)


def is_guild_owner(interaction: discord.Interaction) -> bool:
    return interaction.guild is not None and interaction.user.id == interaction.guild.owner_id
