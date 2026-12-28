"""Private administrator bug reports."""
from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from utils import COLOR_GOLD, shelby_embed

log = logging.getLogger("shelby.diagnostics")


class DiagnosticsCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="bug_report", description="Отправить описание ошибки администрации")
    @app_commands.guild_only()
    async def bug_report(self, interaction: discord.Interaction, description: app_commands.Range[str, 5, 1200]) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        assert interaction.guild is not None
        channel_id = await self.bot.db.get_setting(interaction.guild.id, "error_log_channel_id")  # type: ignore[attr-defined]
        channel = interaction.guild.get_channel(channel_id) if channel_id else None
        if not isinstance(channel, discord.TextChannel):
            await interaction.followup.send("Канал ошибок ещё не настроен. Сообщите администрации.", ephemeral=True)
            return
        embed = shelby_embed("Сообщение об ошибке", description, color=COLOR_GOLD)
        embed.add_field(name="Автор", value=f"{interaction.user.mention} ({interaction.user.id})")
        try:
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.exception("Could not send bug report in guild %s", interaction.guild.id)
            await interaction.followup.send("Не удалось отправить сообщение администрации.", ephemeral=True)
        else:
            await interaction.followup.send("Сообщение отправлено администрации.", ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(DiagnosticsCog(bot))
