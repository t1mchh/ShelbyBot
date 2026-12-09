"""Family warning records for senior staff."""
from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from utils import COLOR_GOLD, is_staff, now_iso, shelby_embed

log = logging.getLogger("shelby.moderation")


class ModerationCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _staff_check(self, interaction: discord.Interaction) -> bool:
        guild = interaction.guild
        staff_id = await self.bot.db.get_setting(guild.id, "staff_role_id") if guild else None  # type: ignore[attr-defined]
        if guild and isinstance(interaction.user, discord.Member) and is_staff(interaction.user, staff_id or 0):
            return True
        await interaction.response.send_message("Команда доступна старшему составу и администраторам.", ephemeral=True)
        return False

    async def _write_log(self, guild: discord.Guild, embed: discord.Embed) -> None:
        channel_id = await self.bot.db.get_setting(guild.id, "mod_log_channel_id")  # type: ignore[attr-defined]
        channel = guild.get_channel(channel_id) if channel_id else None
        if not isinstance(channel, discord.TextChannel):
            log.warning("Moderation log is not configured in guild %s", guild.id)
            return
        try:
            await channel.send(embed=embed)
        except discord.Forbidden:
            log.warning("Missing permission to write in mod log channel %s", channel.id)
        except discord.HTTPException:
            log.exception("Could not write warning log in guild %s", guild.id)

    @app_commands.command(name="warn", description="Выдать семейный выговор участнику")
    @app_commands.rename(member="участник", reason="причина")
    async def warn(self, interaction: discord.Interaction, member: discord.Member, reason: str) -> None:
        if not await self._staff_check(interaction):
            return
        guild = interaction.guild
        if not guild:
            await interaction.response.send_message("Команда доступна только на сервере.", ephemeral=True)
            return
        warning_id = await self.bot.db.execute(
            "INSERT INTO warnings(guild_id,user_id,moderator_id,reason,created_at) VALUES(?,?,?,?,?)",
            (guild.id, member.id, interaction.user.id, reason[:1000], now_iso()),
        )  # type: ignore[attr-defined]
        embed = shelby_embed("Семейный выговор", color=COLOR_GOLD)
        embed.add_field(name="Участник", value=f"{member.mention} (`{member.id}`)", inline=False)
        embed.add_field(name="Выдал", value=interaction.user.mention, inline=True)
        embed.add_field(name="Номер", value=str(warning_id), inline=True)
        embed.add_field(name="Причина", value=reason[:1000], inline=False)
        await self._write_log(guild, embed)
        await interaction.response.send_message(f"Участнику {member.mention} выдан выговор №{warning_id}.", ephemeral=True)

    @app_commands.command(name="warns", description="Показать семейные выговоры участника")
    @app_commands.rename(member="участник")
    async def warns(self, interaction: discord.Interaction, member: discord.Member) -> None:
        if not await self._staff_check(interaction):
            return
        guild = interaction.guild
        if not guild:
            await interaction.response.send_message("Команда доступна только на сервере.", ephemeral=True)
            return
        rows = await self.bot.db.fetchall(
            "SELECT id,moderator_id,reason,created_at FROM warnings WHERE guild_id=? AND user_id=? ORDER BY id DESC LIMIT 10",
            (guild.id, member.id),
        )  # type: ignore[attr-defined]
        embed = shelby_embed(f"Выговоры • {member.display_name}", color=COLOR_GOLD)
        if rows:
            for row in rows:
                embed.add_field(
                    name=f"№{row['id']} • {row['created_at']}",
                    value=f"**Причина:** {discord.utils.escape_markdown(row['reason'][:900])}\n**Выдал:** <@{row['moderator_id']}>",
                    inline=False,
                )
        else:
            embed.description = "У участника нет семейных выговоров."
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="unwarn", description="Снять семейный выговор по номеру")
    @app_commands.rename(warning_id="номер")
    async def unwarn(self, interaction: discord.Interaction, warning_id: app_commands.Range[int, 1, 2_147_483_647]) -> None:
        if not await self._staff_check(interaction):
            return
        guild = interaction.guild
        if not guild:
            await interaction.response.send_message("Команда доступна только на сервере.", ephemeral=True)
            return
        row = await self.bot.db.fetchone(
            "SELECT user_id,moderator_id,reason,created_at FROM warnings WHERE guild_id=? AND id=?",
            (guild.id, warning_id),
        )  # type: ignore[attr-defined]
        if not row:
            await interaction.response.send_message("Выговор с таким номером не найден.", ephemeral=True)
            return
        await self.bot.db.execute("DELETE FROM warnings WHERE guild_id=? AND id=?", (guild.id, warning_id))  # type: ignore[attr-defined]
        embed = shelby_embed("Семейный выговор снят", color=COLOR_GOLD)
        embed.add_field(name="Участник", value=f"<@{row['user_id']}> (`{row['user_id']}`)", inline=False)
        embed.add_field(name="Снял", value=interaction.user.mention, inline=True)
        embed.add_field(name="Номер", value=str(warning_id), inline=True)
        embed.add_field(name="Причина выговора", value=discord.utils.escape_markdown(row["reason"][:900]), inline=False)
        await self._write_log(guild, embed)
        await interaction.response.send_message(f"Выговор №{warning_id} снят.", ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ModerationCog(bot))
