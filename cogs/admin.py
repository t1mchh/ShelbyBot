"""Family rank and server configuration commands."""
from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from config import RANK_ROLE_IDS, ROLE_SETTINGS, SETTING_LABELS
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


async def create_rank_roles(guild: discord.Guild, actor: discord.Member) -> tuple[int, int]:
    created = 0
    existing = 0
    for number, title, color in reversed(RANKS):
        if number in RANK_ROLE_IDS:
            if guild.get_role(RANK_ROLE_IDS[number]):
                existing += 1
            else:
                log.warning("Configured rank %s role is missing in guild %s", number, guild.id)
            continue
        name = f"[{number}] {title}"
        if discord.utils.get(guild.roles, name=name):
            existing += 1
            continue
        await guild.create_role(
            name=name,
            colour=discord.Colour(color),
            hoist=number in HOIST_RANKS,
            reason=f"Создание рангов Shelby: {actor} ({actor.id})",
        )
        created += 1
    return created, existing


class StaffRoleSetupView(discord.ui.View):
    def __init__(self, bot: commands.Bot, guild_id: int, actor_id: int):
        super().__init__(timeout=180)
        self.bot = bot
        self.guild_id = guild_id
        self.actor_id = actor_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.actor_id or not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("Настроить роль старшего состава может только вызвавший команду администратор.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Создать «Хай-стафф»", emoji="🛡️", style=discord.ButtonStyle.primary, custom_id="shelby:setup:staff-role:create")
    async def create_staff_role(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not interaction.guild or interaction.guild.id != self.guild_id:
            await interaction.response.send_message("Сервер не совпадает с исходной настройкой.", ephemeral=True)
            return
        await interaction.response.defer()
        try:
            role = discord.utils.get(interaction.guild.roles, name="🛡️ Хай-стафф")
            if role is None:
                role = await interaction.guild.create_role(
                    name="🛡️ Хай-стафф", colour=discord.Colour(0x9933FF), hoist=True,
                    reason=f"Создание роли старшего состава по запросу {interaction.user.id}",
                )
            await self.bot.db.set_setting(self.guild_id, "staff_role_id", role.id)  # type: ignore[attr-defined]
        except discord.Forbidden:
            await interaction.edit_original_response(content="Боту не хватает права Manage Roles или его роль стоит слишком низко.", view=None)
        except discord.HTTPException:
            log.exception("Could not create staff role in guild %s", self.guild_id)
            await interaction.edit_original_response(content="Discord не создал роль старшего состава.", view=None)
        else:
            await interaction.edit_original_response(content=f"Роль старшего состава настроена: {role.mention}. Повторите `/rank`.", view=None)

    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Выберите роль старшего состава", custom_id="shelby:setup:staff-role:select")
    async def choose_staff_role(self, interaction: discord.Interaction, select: discord.ui.RoleSelect) -> None:
        if not interaction.guild or interaction.guild.id != self.guild_id or not select.values:
            await interaction.response.send_message("Не удалось определить роль или сервер.", ephemeral=True)
            return
        role = select.values[0]
        if role.is_default():
            await interaction.response.send_message("Нельзя назначить @everyone ролью старшего состава.", ephemeral=True)
            return
        await interaction.response.defer()
        await self.bot.db.set_setting(self.guild_id, "staff_role_id", role.id)  # type: ignore[attr-defined]
        await interaction.edit_original_response(content=f"Роль старшего состава настроена: {role.mention}. Повторите `/rank`.", view=None)


class CreateRanksView(discord.ui.View):
    def __init__(self, actor_id: int):
        super().__init__(timeout=180)
        self.actor_id = actor_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.actor_id:
            await interaction.response.send_message("Панель создана для другого сотрудника.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Создать 10 рангов автоматически", style=discord.ButtonStyle.primary, custom_id="shelby:rank:create-all")
    async def create_all(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer()
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.edit_original_response(content="Команда доступна только на сервере.", view=None)
            return
        staff_id = await interaction.client.db.get_setting(interaction.guild.id, "staff_role_id")  # type: ignore[attr-defined]
        if not is_staff(interaction.user, staff_id or 0):
            await interaction.edit_original_response(content="Действие доступно старшему составу и администраторам.", view=None)
            return
        try:
            created, existing = await create_rank_roles(interaction.guild, interaction.user)
        except discord.Forbidden:
            await interaction.edit_original_response(content="Боту не хватает права Manage Roles или его роль стоит слишком низко.", view=None)
        except discord.HTTPException:
            log.exception("Could not create family rank roles")
            await interaction.edit_original_response(content="Discord не выполнил создание ролей.", view=None)
        else:
            await interaction.edit_original_response(content=f"Ранги готовы. Создано: **{created}**, уже было: **{existing}**. Повторите `/rank`.", view=None)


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
        apply_channel: discord.TextChannel | None = None,
        apply_review_channel: discord.TextChannel | None = None,
        discipline_channel: discord.TextChannel | None = None,
        leader_role: discord.Role | None = None,
        deputy_role: discord.Role | None = None,
        workoff_channel: discord.TextChannel | None = None,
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
        if (staff_role and staff_role.is_default()) or (starter_role and starter_role.is_default()):
            await interaction.response.send_message("Нельзя использовать роль @everyone как роль старшего состава или стартовую.", ephemeral=True)
            return
        # Acknowledge before SQLite awaits; Discord expires unacknowledged
        # interactions after three seconds.
        await interaction.response.defer(ephemeral=True, thinking=True)
        values = {
            "sbor_channel_id": sbor_channel, "reports_channel_id": reports_channel,
            "apply_channel_id": apply_channel,
            "apply_review_channel_id": apply_review_channel,
            "discipline_channel_id": discipline_channel,
            "leader_role_id": leader_role, "deputy_role_id": deputy_role,
            "workoff_channel_id": workoff_channel,
            "mod_log_channel_id": mod_log_channel, "welcome_channel_id": welcome_channel,
            "voice_trigger_channel_id": voice_trigger, "temp_voice_category_id": temp_voice_category,
            "staff_role_id": staff_role, "starter_role_id": starter_role,
        }
        for key, value in values.items():
            if value is not None:
                await self.bot.db.set_setting(interaction.guild.id, key, value.id)  # type: ignore[attr-defined]
        embed = await self._settings_embed(interaction.guild)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="setup_view", description="Показать настройки Shelby этого сервера")
    @app_commands.default_permissions(administrator=True)
    async def setup_view(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("Команда доступна администраторам сервера.", ephemeral=True)
            return
        # Defer immediately, then send through followup. The is_done guard also
        # handles an interaction acknowledged by another handler before this one.
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True, thinking=True)
        embed = await self._settings_embed(interaction.guild)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="ranks_create", description="Создать ранговые роли Shelby Family")
    async def ranks_create(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        if not guild:
            await interaction.followup.send("Команда доступна только на сервере.", ephemeral=True)
            return
        staff_id = await self.bot.db.get_setting(guild.id, "staff_role_id")  # type: ignore[attr-defined]
        if not isinstance(interaction.user, discord.Member) or not is_staff(interaction.user, staff_id or 0):
            await interaction.followup.send("Команда доступна старшему составу и администраторам.", ephemeral=True)
            return
        try:
            created, existing = await create_rank_roles(guild, interaction.user)
        except discord.Forbidden:
            await interaction.followup.send("Не хватает права Manage Roles или роли бота стоят слишком низко.", ephemeral=True)
            return
        except discord.HTTPException:
            log.exception("Could not create rank roles")
            await interaction.followup.send("Discord не выполнил создание ролей. Проверьте логи и права.", ephemeral=True)
            return
        await interaction.followup.send(
            f"Создано: **{created}**\nУже существовали: **{existing}**",
            ephemeral=True,
        )

    @app_commands.command(name="rank", description="Выдать участнику ранг семьи")
    @app_commands.rename(member="участник", rank="ранг", reason="причина")
    @app_commands.describe(member="Участник", rank="Новый ранг Shelby Family", reason="Причина кадрового изменения")
    @app_commands.choices(rank=RANK_CHOICES)
    async def rank(self, interaction: discord.Interaction, member: discord.Member, rank: app_commands.Choice[int], reason: str) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        if not guild:
            await interaction.followup.send("Команда доступна только на сервере.", ephemeral=True)
            return
        staff_id = await self.bot.db.get_setting(guild.id, "staff_role_id")  # type: ignore[attr-defined]
        if not staff_id and isinstance(interaction.user, discord.Member) and interaction.user.guild_permissions.administrator:
            await interaction.followup.send(
                "Роль старшего состава ещё не настроена. Выберите существующую роль или создайте «Хай-стафф».",
                view=StaffRoleSetupView(self.bot, guild.id, interaction.user.id), ephemeral=True,
            )
            return
        if not isinstance(interaction.user, discord.Member) or not is_staff(interaction.user, staff_id or 0):
            await interaction.followup.send("Команда доступна старшему составу и администраторам.", ephemeral=True)
            return
        if (
            interaction.user.id != guild.owner_id
            and member.top_role >= interaction.user.top_role
        ):
            await interaction.followup.send(
                "Вы не можете изменять ранг участнику с равной или более высокой ролью.",
                ephemeral=True,
            )
            return
        if not guild.me:
            await interaction.followup.send("Не удалось определить сервер и роль бота.", ephemeral=True)
            return
        selected = next((entry for entry in RANKS if entry[0] == rank.value), None)
        if selected is None:
            await interaction.followup.send("Неизвестный ранг.", ephemeral=True)
            return
        missing_roles = [
            f"[{number}] {title}" for number, title, _ in RANKS
            if not (guild.get_role(RANK_ROLE_IDS[number]) if number in RANK_ROLE_IDS
                    else discord.utils.get(guild.roles, name=f"[{number}] {title}"))
        ]
        if missing_roles:
            await interaction.followup.send(
                f"Не найдены ранговые роли ({len(missing_roles)}). Создать полный комплект?",
                view=CreateRanksView(interaction.user.id), ephemeral=True,
            )
            return
        new_role = (guild.get_role(RANK_ROLE_IDS[selected[0]]) if selected[0] in RANK_ROLE_IDS
                    else discord.utils.get(guild.roles, name=f"[{selected[0]}] {selected[1]}"))
        if not new_role:
            await interaction.followup.send("Выбранная ранговая роль не найдена.", ephemeral=True)
            return
        if not new_role < interaction.user.top_role:
            await interaction.followup.send("Вы можете выдавать только роли ниже своей высшей роли.", ephemeral=True)
            return
        if not new_role < guild.me.top_role:
            await interaction.followup.send("Поднимите роль бота выше ранговых ролей.", ephemeral=True)
            return
        rank_names = {f"[{number}] {title}" for number, title, _ in RANKS if number not in RANK_ROLE_IDS}
        old_roles = [role for role in member.roles if role.id in RANK_ROLE_IDS.values() or role.name in rank_names]
        starter_id = await self.bot.db.get_setting(guild.id, "starter_role_id")  # type: ignore[attr-defined]
        if starter_id:
            starter = guild.get_role(starter_id)
            if starter and starter in member.roles:
                old_roles.append(starter)
        if any(not role < guild.me.top_role for role in old_roles):
            await interaction.followup.send("Бот не может снять одну из этих ролей. Поднимите его роль выше рангов и стартовой роли.", ephemeral=True)
            return
        new_roles = [role for role in member.roles if role not in old_roles]
        if new_role not in new_roles:
            new_roles.append(new_role)
        try:
            await member.edit(roles=new_roles, reason=f"{reason[:400]} | Выдал {interaction.user} ({interaction.user.id})")
        except discord.Forbidden:
            await interaction.followup.send("Бот не может изменить роли этого участника. Проверьте иерархию.", ephemeral=True)
            return
        except discord.HTTPException:
            log.exception("Could not assign rank to member %s", member.id)
            await interaction.followup.send("Discord не выполнил изменение ролей.", ephemeral=True)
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
        await interaction.followup.send(f"Участнику {member.mention} выдан ранг {new_role.mention}.", ephemeral=True)



async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AdminCog(bot))
