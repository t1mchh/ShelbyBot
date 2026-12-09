"""Family rank administration and message cleanup commands."""
from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from config import CHANNEL_SETTINGS, ROLE_SETTINGS, SETTING_LABELS
from utils import COLOR_GOLD, is_staff, shelby_embed

log = logging.getLogger("shelby.admin")
RANKS: tuple[tuple[int, str, int], ...] = (
    (10, "👑 Глава", 0xFF0033),
    (9, "⚜️ Заместитель", 0xFF5500),
    (8, "🛡️ Хай-стафф", 0x9933FF),
    (7, "⚔️ Рекрутер", 0xCC66FF),
    (6, "🎯 Элита", 0x0066FF),
    (5, "💎 Ветеран", 0x00D4FF),
    (4, "💼 Свой", 0x00CC66),
    (3, "🔫 Боец", 0x66CC66),
    (2, "⚡ Начинающий", 0xFFCC00),
    (1, "🔰 Академик", 0xA0B2C6),
)
RANK_CHOICES = [app_commands.Choice(name=f"{number} — {title}", value=number) for number, title, _ in RANKS]
HOIST_RANKS = {10, 9, 8, 6, 5}


class AdminCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _settings_embed(self, guild: discord.Guild) -> discord.Embed:
        values = await self.bot.db.get_all_settings(guild.id)  # type: ignore[attr-defined]
        embed = shelby_embed("Настройки Shelby Family", color=COLOR_GOLD)
        for key, label in SETTING_LABELS.items():
            value = values.get(key)
            mention = f"<@&{value}>" if key in ROLE_SETTINGS and value else f"<#{value}>" if value else "Не настроено"
            embed.add_field(name=label, value=mention, inline=True)
        return embed

    @app_commands.command(name="setup", description="Привязать каналы и роли Shelby к этому серверу")
    @app_commands.default_permissions(administrator=True)
    async def setup_settings(
        self, interaction: discord.Interaction,
        sbor_channel: discord.TextChannel | None = None,
        reports_channel: discord.TextChannel | None = None,
        mod_log_channel: discord.TextChannel | None = None,
        welcome_channel: discord.TextChannel | None = None,
        voice_trigger: discord.VoiceChannel | None = None,
        temp_voice_category: discord.CategoryChannel | None = None,
        staff_role: discord.Role | None = None,
        starter_role: discord.Role | None = None,
    ) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("Команда доступна администраторам сервера.", ephemeral=True)
            return
        values = {
            "sbor_channel_id": sbor_channel, "reports_channel_id": reports_channel,
            "mod_log_channel_id": mod_log_channel, "welcome_channel_id": welcome_channel,
            "voice_trigger_channel_id": voice_trigger, "temp_voice_category_id": temp_voice_category,
            "staff_role_id": staff_role, "starter_role_id": starter_role,
        }
        for key, value in values.items():
            if value is not None:
                await self.bot.db.set_setting(interaction.guild.id, key, value.id)  # type: ignore[attr-defined]
        await interaction.response.send_message(embed=await self._settings_embed(interaction.guild), ephemeral=True)

    @app_commands.command(name="setup_view", description="Показать настройки Shelby этого сервера")
    @app_commands.default_permissions(administrator=True)
    async def setup_view(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("Команда доступна администраторам сервера.", ephemeral=True)
            return
        await interaction.response.send_message(embed=await self._settings_embed(interaction.guild), ephemeral=True)

    @app_commands.command(name="ranks_create", description="Создать ранговые роли Shelby Family")
    async def ranks_create(self, interaction: discord.Interaction) -> None:
        staff_id = await self.bot.db.get_setting(interaction.guild.id, "staff_role_id") if interaction.guild else None  # type: ignore[attr-defined]
        if not isinstance(interaction.user, discord.Member) or not is_staff(interaction.user, staff_id or 0):
            await interaction.response.send_message("Команда доступна старшему составу и администраторам.", ephemeral=True)
            return
        if not interaction.guild:
            await interaction.response.send_message("Команда доступна только на сервере.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        created: list[str] = []
        existing: list[str] = []
        try:
            # Create from low to high so Discord's default top insertion preserves hierarchy.
            for number, title, color in reversed(RANKS):
                name = f"[{number}] {title}"
                role = discord.utils.get(interaction.guild.roles, name=name)
                if role:
                    existing.append(name)
                    continue
                await interaction.guild.create_role(
                    name=name,
                    colour=discord.Colour(color),
                    hoist=number in HOIST_RANKS,
                    reason=f"Создание рангов Shelby: {interaction.user} ({interaction.user.id})",
                )
                created.append(name)
        except discord.Forbidden:
            await interaction.followup.send("Не хватает права Manage Roles или роли бота стоят слишком низко.", ephemeral=True)
            return
        except discord.HTTPException:
            log.exception("Could not create rank roles")
            await interaction.followup.send("Discord не выполнил создание ролей. Проверьте логи и права.", ephemeral=True)
            return
        await interaction.followup.send(
            f"Создано: **{len(created)}**\nУже существовали: **{len(existing)}**",
            ephemeral=True,
        )

    @app_commands.command(name="rank", description="Выдать участнику ранг семьи")
    @app_commands.rename(member="участник", rank="ранг", reason="причина")
    @app_commands.describe(member="Участник", rank="Новый ранг Shelby Family", reason="Причина кадрового изменения")
    @app_commands.choices(rank=RANK_CHOICES)
    async def rank(self, interaction: discord.Interaction, member: discord.Member, rank: app_commands.Choice[int], reason: str) -> None:
        staff_id = await self.bot.db.get_setting(interaction.guild.id, "staff_role_id") if interaction.guild else None  # type: ignore[attr-defined]
        if not isinstance(interaction.user, discord.Member) or not is_staff(interaction.user, staff_id or 0):
            await interaction.response.send_message("Команда доступна старшему составу и администраторам.", ephemeral=True)
            return
        guild = interaction.guild
        if not guild or not guild.me:
            await interaction.response.send_message("Не удалось определить сервер и роль бота.", ephemeral=True)
            return
        selected = next((entry for entry in RANKS if entry[0] == rank.value), None)
        if selected is None:
            await interaction.response.send_message("Неизвестный ранг.", ephemeral=True)
            return
        new_role = discord.utils.get(guild.roles, name=f"[{selected[0]}] {selected[1]}")
        if not new_role:
            await interaction.response.send_message("Ранговая роль не найдена. Сначала выполните `/ranks_create`.", ephemeral=True)
            return
        if not new_role < interaction.user.top_role:
            await interaction.response.send_message("Вы можете выдавать только роли ниже своей высшей роли.", ephemeral=True)
            return
        if not new_role < guild.me.top_role:
            await interaction.response.send_message("Поднимите роль бота выше ранговых ролей.", ephemeral=True)
            return
        rank_names = {f"[{number}] {title}" for number, title, _ in RANKS}
        old_roles = [role for role in member.roles if role.name in rank_names]
        starter_id = await self.bot.db.get_setting(guild.id, "starter_role_id")  # type: ignore[attr-defined]
        if starter_id:
            starter = guild.get_role(starter_id)
            if starter and starter in member.roles:
                old_roles.append(starter)
        if any(not role < guild.me.top_role for role in old_roles):
            await interaction.response.send_message("Бот не может снять одну из этих ролей. Поднимите его роль выше рангов и стартовой роли.", ephemeral=True)
            return
        new_roles = [role for role in member.roles if role not in old_roles]
        if new_role not in new_roles:
            new_roles.append(new_role)
        try:
            await member.edit(roles=new_roles, reason=f"{reason[:400]} | Выдал {interaction.user} ({interaction.user.id})")
        except discord.Forbidden:
            await interaction.response.send_message("Бот не может изменить роли этого участника. Проверьте иерархию.", ephemeral=True)
            return
        except discord.HTTPException:
            log.exception("Could not assign rank to member %s", member.id)
            await interaction.response.send_message("Discord не выполнил изменение ролей.", ephemeral=True)
            return

        embed = shelby_embed("Кадровое изменение", color=COLOR_GOLD)
        embed.add_field(name="Участник", value=f"{member.mention} (`{member.id}`)", inline=False)
        embed.add_field(name="Новый ранг", value=new_role.mention, inline=True)
        embed.add_field(name="Выдал", value=interaction.user.mention, inline=True)
        embed.add_field(name="Причина", value=reason[:1000], inline=False)
        mod_log_id = await self.bot.db.get_setting(guild.id, "mod_log_channel_id")  # type: ignore[attr-defined]
        if mod_log_id:
            log_channel = guild.get_channel(mod_log_id)
            if isinstance(log_channel, discord.TextChannel):
                try:
                    await log_channel.send(embed=embed)
                except discord.HTTPException:
                    log.exception("Could not post rank audit log")
        await interaction.response.send_message(f"Участнику {member.mention} выдан ранг {new_role.mention}.", ephemeral=True)



async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AdminCog(bot))
