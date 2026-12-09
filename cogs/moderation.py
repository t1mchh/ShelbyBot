"""Moderation slash commands."""
from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

log = logging.getLogger("shelby.moderation")


class ModerationCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="clear", description="Удалить сообщения в текущем канале")
    @app_commands.describe(amount="Количество сообщений от 1 до 100")
    @app_commands.checks.has_permissions(manage_messages=True)
    async def clear(self, interaction: discord.Interaction, amount: app_commands.Range[int, 1, 100]) -> None:
        if not isinstance(interaction.channel, (discord.TextChannel, discord.Thread)):
            await interaction.response.send_message("Команда доступна только в текстовом канале.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            deleted = await interaction.channel.purge(limit=amount)
            await interaction.followup.send(f"Удалено сообщений: **{len(deleted)}**.", ephemeral=True)
        except discord.Forbidden:
            await interaction.followup.send("У бота нет права Manage Messages.", ephemeral=True)
        except discord.HTTPException:
            log.exception("Clear failed in channel %s", interaction.channel_id)
            await interaction.followup.send("Discord не выполнил очистку. Проверьте, не старше ли сообщения 14 дней.", ephemeral=True)

    @clear.error
    async def clear_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        message = "Для команды требуется право Manage Messages." if isinstance(error, app_commands.MissingPermissions) else "Не удалось выполнить команду."
        if not isinstance(error, app_commands.MissingPermissions):
            log.error("Clear command failed: %s", error)
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ModerationCog(bot))
