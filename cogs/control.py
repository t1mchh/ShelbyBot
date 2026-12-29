"""Administrative event and command access configuration."""
from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from cogs.reminders import CLOCK_RE, parse_days, DAILY, format_days


class ControlCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="event_edit", description="Изменить добавленное мероприятие по ID")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def event_edit(self, interaction: discord.Interaction, event_id: int, name: str,
                         time: str, days: str = "ежедневно", enabled: bool = True, note: str = ""):
        await interaction.response.defer(ephemeral=True)
        parsed = parse_days(days)
        if not CLOCK_RE.fullmatch(time) or parsed is None or not name.strip() or len(name) > 100:
            await interaction.followup.send("Проверьте название, время и дни.", ephemeral=True)
            return
        changed = await self.bot.db.execute_changed(
            "UPDATE custom_events SET name=?,clock=?,days=?,enabled=?,note=? WHERE guild_id=? AND id=?",
            (name.strip(), time, parsed, int(enabled), note[:300], interaction.guild.id, event_id),
        )
        await interaction.followup.send(
            f"Мероприятие сохранено · {format_days(parsed)}." if changed else "Мероприятие не найдено.",
            ephemeral=True,
        )

    @app_commands.command(name="event_config", description="Изменить событие расписания")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def event_config(self, interaction: discord.Interaction, key: str, name: str, time: str,
                           days: str = "ежедневно", enabled: bool = True, note: str = ""):
        await interaction.response.defer(ephemeral=True)
        parsed = parse_days(days)
        if not CLOCK_RE.fullmatch(time) or parsed is None or not key.strip() or not name.strip() or len(name)>100 or len(key)>100:
            await interaction.followup.send("Проверьте название, время ЧЧ:ММ и дни недели.", ephemeral=True)
            return
        await self.bot.db.execute(
            """INSERT INTO event_overrides(guild_id,event_key,name,clock,days,note,enabled) VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(guild_id,event_key) DO UPDATE SET name=excluded.name,clock=excluded.clock,
               days=excluded.days,note=excluded.note,enabled=excluded.enabled""",
            (interaction.guild.id, key.strip(), name.strip(), time, parsed, note[:500], int(enabled)),
        )
        await interaction.followup.send("Событие сохранено. Для изменения встроенного события укажите его исходное название в key.", ephemeral=True)

    @app_commands.command(name="event_config_list", description="Показать встроенные события и изменения")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def event_config_list(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        rows = await self.bot.db.fetchall("SELECT * FROM event_overrides WHERE guild_id=?", (interaction.guild.id,))
        lines = [f"{name}@{clock}" for name, times in DAILY for clock in times]
        lines += ["Ограбление банка", "Захват авианосца"]
        lines += [f"{r['event_key']} → {r['name']} {r['clock']} {'вкл' if r['enabled'] else 'выкл'}" for r in rows]
        for offset in range(0, len(lines), 40):
            await interaction.followup.send("\n".join(lines[offset:offset + 40]), ephemeral=True)

    @app_commands.command(name="command_access", description="Назначить роль для команды бота")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def command_access(self, interaction: discord.Interaction, command: str, role: discord.Role,
                             allow: bool = True):
        await interaction.response.defer(ephemeral=True)
        if command in {"command_access", "event_config", "event_config_list"} or not self.bot.tree.get_command(command):
            await interaction.followup.send("Команда неизвестна или защищена.", ephemeral=True)
            return
        if allow:
            await self.bot.db.execute("INSERT OR IGNORE INTO command_access VALUES(?,?,?)",
                                      (interaction.guild.id, command, role.id))
        else:
            await self.bot.db.execute("DELETE FROM command_access WHERE guild_id=? AND command=? AND role_id=?",
                                      (interaction.guild.id, command, role.id))
        await interaction.followup.send("Настройки доступа сохранены.", ephemeral=True)

    @app_commands.command(name="command_access_view", description="Показать ограничения команд")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def command_access_view(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        rows = await self.bot.db.fetchall("SELECT command,role_id FROM command_access WHERE guild_id=? ORDER BY command",
                                          (interaction.guild.id,))
        await interaction.followup.send("\n".join(f"/{r['command']} — <@&{r['role_id']}>" for r in rows)[:3900]
                                        or "Дополнительных ограничений нет.", ephemeral=True,
                                        allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(ControlCog(bot))
