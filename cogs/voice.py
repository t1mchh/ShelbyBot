"""Temporary voice room lifecycle, restored from SQLite after restarts."""
from __future__ import annotations

import asyncio
import logging
import weakref

import discord
from discord.ext import commands

from utils import now_iso

log = logging.getLogger("shelby.voice")
VOICE_LOCKS: weakref.WeakValueDictionary[int, asyncio.Lock] = weakref.WeakValueDictionary()


class VoiceCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._cleanup_done = False

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        if self._cleanup_done:
            return
        rows = await self.bot.db.fetchall("SELECT channel_id FROM temporary_voice_channels")  # type: ignore[attr-defined]
        for row in rows:
            channel = self.bot.get_channel(row["channel_id"],)
            if not isinstance(channel, discord.VoiceChannel):
                await self.bot.db.execute("DELETE FROM temporary_voice_channels WHERE channel_id=?", (row["channel_id"],))  # type: ignore[attr-defined]
            elif not channel.members:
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
                category = guild.get_channel(category_id) if category_id else None
                if not isinstance(category, discord.CategoryChannel):
                    log.warning("Temporary voice category is missing in guild %s", guild.id)
                    return
                voice: discord.VoiceChannel | None = None
                try:
                    voice = await guild.create_voice_channel(
                        f"🔊 Пачка | {member.display_name}"[:100], category=category,
                        reason="Временная комната Shelby",
                    )
                    await self.bot.db.execute(
                        "INSERT OR REPLACE INTO temporary_voice_channels(channel_id,guild_id,owner_id,created_at) VALUES(?,?,?,?)",
                        (voice.id, guild.id, member.id, now_iso()),
                    )
                    await member.move_to(voice, reason="Создана временная комната")
                except discord.Forbidden:
                    log.warning("Missing permission to create/move temporary voice for %s", member.id)
                    if voice:
                        await self._delete_temp(voice)
                except discord.HTTPException:
                    log.exception("Could not create or move temporary voice for %s", member.id)
                    if voice:
                        await self._delete_temp(voice)
            if before.channel and (after.channel is None or before.channel.id != after.channel.id):
                row = await self.bot.db.fetchone(
                    "SELECT channel_id FROM temporary_voice_channels WHERE channel_id=? AND guild_id=?",
                    (before.channel.id, guild.id),
                )  # type: ignore[attr-defined]
                if row and not before.channel.members and isinstance(before.channel, discord.VoiceChannel):
                    await self._delete_temp(before.channel)

    async def _delete_temp(self, channel: discord.VoiceChannel) -> None:
        try:
            await channel.delete(reason="Удаление пустой временной комнаты")
        except discord.NotFound:
            await self.bot.db.execute("DELETE FROM temporary_voice_channels WHERE channel_id=?", (channel.id,))  # type: ignore[attr-defined]
        except discord.Forbidden:
            log.warning("Missing permission to delete temporary voice %s", channel.id)
        except discord.HTTPException:
            log.exception("Could not delete temporary voice %s", channel.id)
        else:
            await self.bot.db.execute("DELETE FROM temporary_voice_channels WHERE channel_id=?", (channel.id,))  # type: ignore[attr-defined]


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(VoiceCog(bot))
