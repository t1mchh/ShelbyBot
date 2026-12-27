"""Temporary voice rooms and their persistent owner controls."""
from __future__ import annotations

import asyncio
import logging
import weakref

import discord
from discord.ext import commands

from utils import COLOR_GOLD, now_iso, shelby_embed

log = logging.getLogger("shelby.voice")
VOICE_LOCKS: weakref.WeakValueDictionary[int, asyncio.Lock] = weakref.WeakValueDictionary()


async def owned_room(interaction: discord.Interaction) -> tuple[discord.VoiceChannel, int] | None:
    guild = interaction.guild
    channel = guild.get_channel(interaction.channel_id) if guild else None
    if not guild or not isinstance(channel, discord.VoiceChannel):
        return None
    row = await interaction.client.db.fetchone(  # type: ignore[attr-defined]
        "SELECT owner_id FROM temporary_voice_channels WHERE guild_id=? AND channel_id=?",
        (guild.id, channel.id),
    )
    if not row:
        return None
    if row["owner_id"] != interaction.user.id:
        return None
    return channel, int(row["owner_id"])


class VoiceLimitModal(discord.ui.Modal, title="Лимит участников"):
    limit = discord.ui.TextInput(
        label="Число участников (0 — без ограничения)",
        placeholder="Например: 5",
        min_length=1,
        max_length=2,
    )

    def __init__(self, channel_id: int, owner_id: int, current_limit: int):
        super().__init__(timeout=180)
        self.channel_id = channel_id
        self.owner_id = owner_id
        self.limit.default = str(current_limit)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        if interaction.user.id != self.owner_id or not interaction.guild:
            await interaction.followup.send("Изменить лимит может только создатель комнаты.", ephemeral=True)
            return
        channel = interaction.guild.get_channel(self.channel_id)
        row = await interaction.client.db.fetchone(  # type: ignore[attr-defined]
            "SELECT owner_id FROM temporary_voice_channels WHERE guild_id=? AND channel_id=?",
            (interaction.guild.id, self.channel_id),
        )
        if not isinstance(channel, discord.VoiceChannel) or not row or row["owner_id"] != interaction.user.id:
            await interaction.followup.send("Комната уже недоступна.", ephemeral=True)
            return
        try:
            amount = int(str(self.limit.value))
        except ValueError:
            await interaction.followup.send("Введите целое число от 0 до 99.", ephemeral=True)
            return
        if not 0 <= amount <= 99:
            await interaction.followup.send("Лимит должен быть от 0 до 99.", ephemeral=True)
            return
        try:
            await channel.edit(user_limit=amount, reason=f"Лимит изменён владельцем {interaction.user.id}")
        except discord.Forbidden:
            await interaction.followup.send("Боту не хватает прав изменить комнату.", ephemeral=True)
        except discord.HTTPException:
            log.exception("Could not change voice limit for channel %s", channel.id)
            await interaction.followup.send("Не удалось изменить лимит. Попробуйте позже.", ephemeral=True)
        else:
            await interaction.followup.send("Лимит комнаты обновлён.", ephemeral=True)


class KickMemberView(discord.ui.View):
    def __init__(self, channel_id: int, owner_id: int):
        super().__init__(timeout=120)
        self.channel_id = channel_id
        self.owner_id = owner_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Управлять комнатой может только её создатель.", ephemeral=True)
            return False
        return True

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item) -> None:
        log.exception("Voice kick selector failed", exc_info=error)
        if not interaction.response.is_done():
            await interaction.response.send_message("Не удалось выполнить действие.", ephemeral=True)

    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="Кого отключить от комнаты?", min_values=1, max_values=1)
    async def select_member(self, interaction: discord.Interaction, select: discord.ui.UserSelect) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not interaction.guild:
            await interaction.followup.send("Действие доступно только на сервере.", ephemeral=True)
            return
        channel = interaction.guild.get_channel(self.channel_id)
        row = await interaction.client.db.fetchone(  # type: ignore[attr-defined]
            "SELECT owner_id FROM temporary_voice_channels WHERE guild_id=? AND channel_id=?",
            (interaction.guild.id, self.channel_id),
        )
        if not isinstance(channel, discord.VoiceChannel) or not row or row["owner_id"] != interaction.user.id:
            await interaction.followup.send("Комната уже недоступна.", ephemeral=True)
            return
        target = select.values[0]
        member = target if isinstance(target, discord.Member) else interaction.guild.get_member(target.id)
        if not member or member.id == self.owner_id or not member.voice or member.voice.channel != channel:
            await interaction.followup.send("Выберите другого участника, который сейчас находится в комнате.", ephemeral=True)
            return
        try:
            await member.move_to(None, reason=f"Отключён владельцем комнаты {self.owner_id}")
        except discord.Forbidden:
            await interaction.followup.send("Боту не хватает права перемещать участников.", ephemeral=True)
        except discord.HTTPException:
            log.exception("Could not disconnect member %s from voice %s", member.id, channel.id)
            await interaction.followup.send("Не удалось отключить участника.", ephemeral=True)
        else:
            await interaction.followup.send(f"{member.mention} отключён от комнаты.", ephemeral=True)


class VoiceControlView(discord.ui.View):
    def __init__(self, bot: commands.Bot):
        super().__init__(timeout=None)
        self.bot = bot

    async def _owned(self, interaction: discord.Interaction) -> discord.VoiceChannel | None:
        result = await owned_room(interaction)
        return result[0] if result else None

    @discord.ui.button(label="Закрыть / Открыть", emoji="🔒", style=discord.ButtonStyle.secondary, custom_id="shelby:voice:toggle")
    async def toggle_access(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        channel = await self._owned(interaction)
        if not channel:
            await interaction.followup.send("Комната не найдена или вы не её создатель.", ephemeral=True)
            return
        overwrite = channel.overwrites_for(interaction.guild.default_role)  # type: ignore[union-attr]
        locked = overwrite.connect is not False
        overwrite.connect = False if locked else True
        try:
            await channel.set_permissions(
                interaction.guild.default_role, overwrite=overwrite,
                reason=f"Доступ изменён владельцем {interaction.user.id}",  # type: ignore[union-attr]
            )
        except discord.Forbidden:
            await interaction.followup.send("Боту не хватает прав изменить доступ к комнате.", ephemeral=True)
        except discord.HTTPException:
            log.exception("Could not toggle voice access for channel %s", channel.id)
            await interaction.followup.send("Не удалось изменить доступ к комнате.", ephemeral=True)
        else:
            await interaction.followup.send("Комната закрыта." if locked else "Комната открыта.", ephemeral=True)

    @discord.ui.button(label="Лимит", emoji="👥", style=discord.ButtonStyle.primary, custom_id="shelby:voice:limit")
    async def change_limit(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        guild = interaction.guild
        channel = guild.get_channel(interaction.channel_id) if guild else None
        if isinstance(channel, discord.VoiceChannel):
            # Opening a modal is the interaction's initial response; ownership
            # and DB state are revalidated when the submitted form is handled.
            await interaction.response.send_modal(VoiceLimitModal(channel.id, interaction.user.id, channel.user_limit))
        else:
            await interaction.response.send_message("Временная комната не найдена.", ephemeral=True)

    @discord.ui.button(label="Кикнуть", emoji="👢", style=discord.ButtonStyle.danger, custom_id="shelby:voice:kick")
    async def kick_member(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        channel = await self._owned(interaction)
        if channel:
            await interaction.followup.send(
                "Выберите участника для отключения от комнаты.",
                view=KickMemberView(channel.id, interaction.user.id), ephemeral=True,
            )
        else:
            await interaction.followup.send("Комната не найдена или вы не её создатель.", ephemeral=True)


class VoiceCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._cleanup_done = False

    async def cog_load(self) -> None:
        self.bot.add_view(VoiceControlView(self.bot))

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        if self._cleanup_done:
            return
        rows = await self.bot.db.fetchall("SELECT channel_id FROM temporary_voice_channels")  # type: ignore[attr-defined]
        for row in rows:
            channel = self.bot.get_channel(row["channel_id"])
            if not isinstance(channel, discord.VoiceChannel):
                await self.bot.db.execute("DELETE FROM temporary_voice_channels WHERE channel_id=?", (row["channel_id"],))  # type: ignore[attr-defined]
            elif len(channel.members) == 0:
                await self._delete_temp(channel)
        self._cleanup_done = True

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState) -> None:
        guild = member.guild
        lock = VOICE_LOCKS.get(guild.id)
        if lock is None:
            lock = asyncio.Lock()
            VOICE_LOCKS[guild.id] = lock
        async with lock:
            trigger_id = await self.bot.db.get_setting(guild.id, "voice_trigger_channel_id")  # type: ignore[attr-defined]
            category_id = await self.bot.db.get_setting(guild.id, "temp_voice_category_id")  # type: ignore[attr-defined]
            if after.channel and after.channel.id == trigger_id and (before.channel is None or before.channel.id != after.channel.id):
                active = await self.bot.db.fetchone(
                    "SELECT channel_id FROM temporary_voice_channels WHERE guild_id=? AND owner_id=?",
                    (guild.id, member.id),
                )  # type: ignore[attr-defined]
                if active:
                    active_channel = guild.get_channel(active["channel_id"])
                    if not isinstance(active_channel, discord.VoiceChannel):
                        await self.bot.db.execute(
                            "DELETE FROM temporary_voice_channels WHERE channel_id=?",
                            (active["channel_id"],),
                        )  # type: ignore[attr-defined]
                        active = None
                    elif len(active_channel.members) == 0:
                        if await self._delete_temp(active_channel):
                            active = None
                category = guild.get_channel(category_id) if category_id else None
                if active:
                    log.info("Member %s already owns a temporary voice room", member.id)
                elif not isinstance(category, discord.CategoryChannel):
                    log.warning("Temporary voice category is missing in guild %s", guild.id)
                else:
                    voice: discord.VoiceChannel | None = None
                    try:
                        voice = await guild.create_voice_channel(
                            f"🔊 {member.display_name}"[:100], category=category,
                            reason="Временная комната Shelby",
                        )
                        await self.bot.db.execute(
                            "INSERT INTO temporary_voice_channels(channel_id,guild_id,owner_id,created_at) VALUES(?,?,?,?)",
                            (voice.id, guild.id, member.id, now_iso()),
                        )
                        await voice.send(
                            embed=shelby_embed(
                                "Управление комнатой",
                                "Панель доступна только создателю комнаты.", color=COLOR_GOLD,
                            ),
                            view=VoiceControlView(self.bot),
                        )
                        await member.move_to(voice, reason="Создана временная комната")
                    except discord.Forbidden:
                        log.warning("Missing permissions to create/control temporary voice for %s", member.id)
                        if voice:
                            await self._delete_temp(voice)
                    except discord.HTTPException:
                        log.exception("Could not create or move temporary voice for %s", member.id)
                        if voice:
                            await self._delete_temp(voice)

            if before.channel and before.channel.id != (after.channel.id if after.channel else None):
                row = await self.bot.db.fetchone(
                    "SELECT channel_id FROM temporary_voice_channels WHERE channel_id=? AND guild_id=?",
                    (before.channel.id, guild.id),
                )  # type: ignore[attr-defined]
                if row and isinstance(before.channel, discord.VoiceChannel) and len(before.channel.members) == 0:
                    await self._delete_temp(before.channel)

    async def _delete_temp(self, channel: discord.VoiceChannel) -> bool:
        if len(channel.members) != 0:
            return False
        try:
            await channel.delete(reason="Удаление пустой временной комнаты")
        except discord.NotFound:
            await self.bot.db.execute("DELETE FROM temporary_voice_channels WHERE channel_id=?", (channel.id,))  # type: ignore[attr-defined]
            return True
        except discord.Forbidden:
            log.warning("Missing permission to delete temporary voice %s", channel.id)
            return False
        except discord.HTTPException:
            log.exception("Could not delete temporary voice %s", channel.id)
            return False
        else:
            await self.bot.db.execute("DELETE FROM temporary_voice_channels WHERE channel_id=?", (channel.id,))  # type: ignore[attr-defined]
            return True


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(VoiceCog(bot))
