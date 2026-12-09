"""Member welcome and starter-role assignment."""
from __future__ import annotations

import logging

import discord
from discord.ext import commands

from utils import COLOR_GOLD, shelby_embed

log = logging.getLogger("shelby.members")


class MembersCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        starter_id = await self.bot.db.get_setting(member.guild.id, "starter_role_id")  # type: ignore[attr-defined]
        if starter_id:
            role = member.guild.get_role(starter_id)
            if role:
                try:
                    await member.add_roles(role, reason="Стартовая роль Shelby Family")
                except (discord.Forbidden, discord.HTTPException):
                    log.exception("Could not assign starter role to %s", member.id)
            else:
                log.warning("Starter role %s not found in guild %s", starter_id, member.guild.id)
        channel_id = await self.bot.db.get_setting(member.guild.id, "welcome_channel_id")  # type: ignore[attr-defined]
        channel = member.guild.get_channel(channel_id) if channel_id else None
        if not isinstance(channel, discord.TextChannel):
            log.warning("Welcome channel is not configured or missing in guild %s", member.guild.id)
            return
        embed = shelby_embed(
            "Новый член семьи",
            f"Добро пожаловать в Shelby Family, {member.mention}.\n\nУчастников: **{member.guild.member_count}**",
            color=COLOR_GOLD,
        )
        embed.set_thumbnail(url=member.display_avatar.url)
        try:
            await channel.send(content=member.mention, embed=embed, allowed_mentions=discord.AllowedMentions(users=[member]))
        except discord.Forbidden:
            log.warning("Missing permissions to send welcome in channel %s", channel.id)
        except discord.HTTPException:
            log.exception("Could not send welcome for %s", member.id)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(MembersCog(bot))
