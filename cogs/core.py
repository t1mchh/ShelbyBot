"""Welcome flow and temporary voice room lifecycle."""
from __future__ import annotations

import asyncio
import logging
import weakref

import discord
from discord.ext import commands

from config import cfg
from utils import COLOR_GOLD, now_iso, shelby_embed

log = logging.getLogger("shelby.core")
VOICE_LOCKS: weakref.WeakValueDictionary[int, asyncio.Lock] = weakref.WeakValueDictionary()


class CoreCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._voice_cleanup_done = False

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        log.info("Shelby bot ready as %s", self.bot.user)
        if not self._voice_cleanup_done:
            await self._restore_voice_rooms()
            self._voice_cleanup_done = True

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if cfg.starter_role_id:
            role = member.guild.get_role(cfg.starter_role_id)
            if role:
                try:
                    await member.add_roles(role, reason="Стартовая роль Shelby Family")
                except (discord.Forbidden, discord.HTTPException):
                    log.exception("Could not assign starter role to %s", member.id)
            else:
                log.warning("Starter role %s not found", cfg.starter_role_id)
        if not cfg.welcome_channel_id:
            log.warning("cfg.welcome_channel_id is unset")
            return
        channel = member.guild.get_channel(cfg.welcome_channel_id)
        if not isinstance(channel, discord.TextChannel):
            log.warning("Welcome channel %s not found", cfg.welcome_channel_id)
            return
        embed = shelby_embed(
            "Новый член семьи",
            f"Добро пожаловать в Shelby Family, {member.mention}.\n\nУчастников: **{member.guild.member_count}**",
            color=COLOR_GOLD,
        )
        embed.set_thumbnail(url=member.display_avatar.url)
        try:
            await channel.send(content=member.mention, embed=embed, allowed_mentions=discord.AllowedMentions(users=[member]))
        except discord.HTTPException:
            log.exception("Could not send welcome for %s", member.id)

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState) -> None:
        guild = member.guild
        lock = VOICE_LOCKS.get(guild.id)
        if lock is None:
            lock = asyncio.Lock()
            VOICE_LOCKS[guild.id] = lock
        async with lock:
            joining_trigger = (
                after.channel is not None
                and after.channel.id == cfg.voice_trigger_channel_id
                and (before.channel is None or before.channel.id != after.channel.id)
            )
            if joining_trigger:
                category = guild.get_channel(cfg.temp_voice_category_id) if cfg.temp_voice_category_id else None
                if not isinstance(category, discord.CategoryChannel):
                    log.warning("Temporary voice category is missing")
                    return
                try:
                    voice = await guild.create_voice_channel(
                        f"🔊 Пачка | {member.display_name}"[:100], category=category, reason="Временная комната Shelby"
                    )
                    await self.bot.db.execute(
                        "INSERT OR REPLACE INTO temporary_voice_channels(channel_id,guild_id,owner_id,created_at) VALUES(?,?,?,?)",
                        (voice.id, guild.id, member.id, now_iso()),
                    )
                    try:
                        await member.move_to(voice, reason="Создана временная комната")
                    except (discord.Forbidden, discord.HTTPException):
                        log.exception("Could not move member %s to temporary channel", member.id)
                        await self._delete_temp(voice)
                except (discord.Forbidden, discord.HTTPException):
                    log.exception("Could not create temporary voice for %s", member.id)

            if before.channel and (after.channel is None or before.channel.id != after.channel.id):
                row = await self.bot.db.fetchone(
                    "SELECT channel_id FROM temporary_voice_channels WHERE channel_id=? AND guild_id=?",
                    (before.channel.id, guild.id),
                )
                if row and not before.channel.members:
                    await self._delete_temp(before.channel)

    async def _delete_temp(self, channel: discord.VoiceChannel) -> None:
        try:
            await channel.delete(reason="Удаление пустой временной комнаты")
        except discord.NotFound:
            await self.bot.db.execute("DELETE FROM temporary_voice_channels WHERE channel_id=?", (channel.id,))
        except discord.HTTPException:
            log.exception("Could not delete temporary voice %s", channel.id)
            return
        else:
            await self.bot.db.execute("DELETE FROM temporary_voice_channels WHERE channel_id=?", (channel.id,))

    async def _restore_voice_rooms(self) -> None:
        rows = await self.bot.db.fetchall("SELECT channel_id FROM temporary_voice_channels")
        for row in rows:
            channel = self.bot.get_channel(row["channel_id"])
            if not isinstance(channel, discord.VoiceChannel):
                await self.bot.db.execute("DELETE FROM temporary_voice_channels WHERE channel_id=?", (row["channel_id"],))
            elif not channel.members:
                await self._delete_temp(channel)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(CoreCog(bot))
