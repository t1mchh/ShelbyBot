"""Administrative event and command access configuration."""
from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from cogs.reminders import CLOCK_RE, parse_days, DAILY, format_days
from config import SETTING_LABELS, ROLE_SETTINGS


def schedule_embed(overrides=(), custom=()) -> discord.Embed:
    """Render the family schedule for people, keeping keys for editing separately."""
    embed = discord.Embed(title="🥃 Семейные дела", colour=discord.Colour(0xC6A052))
    mapping = {r["event_key"]: r for r in overrides}
    lines = []
    for name, times in DAILY:
        groups = {}
        for clock in times:
            row = mapping.get(f"{name}@{clock}", mapping.get(name))
            if row:
                if not row["enabled"]:
                    continue
                label, time = row["name"], row["clock"]
                days = format_days(row["days"]) if row["days"] else ""
            else:
                label, time, days = name, clock, ""
            groups.setdefault((label, days), []).append(time)
        for (label, days), clocks in groups.items():
            if label == "Война за ресурсы" and not any(k in mapping for k in (name, *(f"{name}@{t}" for t in times))):
                lines.append("⚔️ **Война за ресурсы**\n"
                             "• 00:00 / 02:00 / 05:00 / 07:00 / 09:00 — без рейтинга\n"
                             "• 13:15 / 14:05 / 17:15 — рейтинговые по пн, ср, пт, вс\n"
                             "• Победа в рейтинговой ВЗР — 30 очков")
            else:
                lines.append(f"• **{' / '.join(clocks)}** — {label}" + (f" · {days}" if days else ""))
    for name, days in (("Ограбление банка", "пн, ср, сб"), ("Захват авианосца", "вт, чт, пт, вс")):
        row = mapping.get(name)
        if row:
            if row["enabled"]:
                lines.append(f"• **{row['clock']}** — {row['name']} · {format_days(row['days'])}")
        else:
            lines.append(f"• **21:55** — {name} ({days})")
    builtin = {n for n, _ in DAILY} | {"Ограбление банка", "Захват авианосца"}
    for key, row in mapping.items():
        if key not in builtin and "@" not in key and row["enabled"]:
            lines.append(f"• **{row['clock']}** — {row['name']}" +
                         (f" · {format_days(row['days'])}" if row["days"] else ""))
    for row in custom:
        if row["enabled"]:
            lines.append(f"• **{row['clock']}** — {row['name']}" +
                         (f" · {format_days(row['days'])}" if row["days"] else ""))
    embed.description = "\n".join(lines)[:3900]
    embed.add_field(name="🏛️ Контроль штата", value="• **Вт / Чт / Сб** — с 17:00 до 21:30", inline=False)
    embed.add_field(name="⚖️ Особый регламент", value=(
        "> • **Семейный рейтинг** — пн, ср, пт, вс.\n"
        "> • **Регистрация на банк** — с 21:25 до 21:55.\n"
        "> • **Дисциплина** — за 15 минут до начала сбора быть в рации и готовить снаряжение."
    ), inline=False)
    embed.set_footer(text="Shelby Family • Nova RP")
    return embed


class PanelView(discord.ui.View):
    def __init__(self, bot, actor_id: int, guild_id: int):
        super().__init__(timeout=600)
        self.bot, self.actor_id, self.guild_id = bot, actor_id, guild_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if (interaction.guild_id != self.guild_id or interaction.user.id != self.actor_id
                or not isinstance(interaction.user, discord.Member)
                or not interaction.user.guild_permissions.administrator):
            await interaction.response.send_message("Панель доступна вызвавшему её администратору.", ephemeral=True)
            return False
        return True


class SettingSelect(discord.ui.Select):
    def __init__(self, keys):
        self.keys = keys
        super().__init__(placeholder="Выберите настройку", options=[
            discord.SelectOption(label=SETTING_LABELS.get(key, key)[:100], value=key) for key in keys
        ])

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        key = self.values[0]
        view = PanelView(self.view.bot, interaction.user.id, interaction.guild_id)
        selector = discord.ui.RoleSelect(placeholder="Выберите роль") if key in ROLE_SETTINGS else discord.ui.ChannelSelect(
            channel_types=[discord.ChannelType.voice] if key == "voice_trigger_channel_id" else
            [discord.ChannelType.category] if key == "temp_voice_category_id" else [discord.ChannelType.text],
            placeholder="Выберите канал")

        async def save(component):
            await component.response.defer()
            await self.view.bot.db.set_setting(component.guild_id, key, selector.values[0].id)
            await component.edit_original_response(content="Настройка сохранена.", view=None)

        selector.callback = save
        view.add_item(selector)
        await interaction.edit_original_response(content=f"Настройка: {SETTING_LABELS.get(key, key)}", view=view)


class EventModal(discord.ui.Modal, title="Настройка мероприятия"):
    key = discord.ui.TextInput(label="Ключ из списка или новый уникальный ключ", max_length=100)
    name = discord.ui.TextInput(label="Название", max_length=100)
    clock = discord.ui.TextInput(label="Время МСК (ЧЧ:ММ)", max_length=5)
    days = discord.ui.TextInput(label="Дни (пн,ср,пт или ежедневно)", default="ежедневно", max_length=50)

    def __init__(self, bot, guild_id):
        super().__init__()
        self.bot, self.guild_id = bot, guild_id

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        if not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
            await interaction.followup.send("Недостаточно прав.", ephemeral=True)
            return
        key, name, clock = str(self.key).strip(), str(self.name).strip(), str(self.clock).strip()
        days = parse_days(str(self.days))
        if not key or not name or not CLOCK_RE.fullmatch(clock) or days is None:
            await interaction.followup.send("Проверьте ключ, название, время и дни.", ephemeral=True)
            return
        await self.bot.db.execute(
            """INSERT INTO event_overrides(guild_id,event_key,name,clock,days) VALUES(?,?,?,?,?)
               ON CONFLICT(guild_id,event_key) DO UPDATE SET name=excluded.name,clock=excluded.clock,
               days=excluded.days,enabled=1""", (self.guild_id, key, name, clock, days))
        await interaction.followup.send("Мероприятие сохранено.", ephemeral=True)


class AccessSelect(discord.ui.Select):
    def __init__(self, names):
        super().__init__(placeholder="Выберите одну или несколько команд", min_values=1, max_values=len(names), options=[
            discord.SelectOption(label="/" + name[:99], value=name) for name in names
        ])

    async def callback(self, interaction):
        await interaction.response.defer()
        selected = tuple(self.values)
        bot = self.view.bot
        view = PanelView(bot, interaction.user.id, interaction.guild_id)
        roles = discord.ui.RoleSelect(placeholder="Роли с доступом", min_values=0, max_values=25)

        async def save(component):
            await component.response.defer()
            db = bot.db
            for command in selected:
                await db.execute("DELETE FROM command_access WHERE guild_id=? AND command=?", (component.guild_id, command))
                for role in roles.values:
                    await db.execute("INSERT OR IGNORE INTO command_access VALUES(?,?,?)",
                                     (component.guild_id, command, role.id))
            await component.edit_original_response(content="Ограничения сохранены. Пустой список снимает дополнительное ограничение.", view=None)

        roles.callback = save
        view.add_item(roles)
        await interaction.edit_original_response(
            content="Команды: " + ", ".join(f"/{name}" for name in selected) +
            ". Выберите роли. Их список заменит текущий для каждой выбранной команды. Исходные права сохраняются.",
            view=view)


class DeleteEventView(PanelView):
    def __init__(self, bot, actor_id, guild_id, entries, page=0, selected=None):
        super().__init__(bot, actor_id, guild_id)
        self.entries, self.page = entries, page
        self.selected = set(selected or ())
        if entries:
            select = discord.ui.Select(placeholder="Отметьте мероприятия", min_values=0,
                max_values=min(25, len(entries) - page * 25), options=[
                discord.SelectOption(label=label[:100], value=str(i), default=i in self.selected)
                for i, (label, _, _) in enumerate(entries[page * 25:(page + 1) * 25], start=page * 25)
            ])

            async def choose(interaction):
                self.selected.difference_update(range(page * 25, min(len(entries), (page + 1) * 25)))
                self.selected.update(map(int, select.values))
                await interaction.response.edit_message(
                    content=f"Выбрано: {len(self.selected)}. Можно перейти на другую страницу или подтвердить.",
                    view=DeleteEventView(bot, actor_id, guild_id, entries, page, self.selected))

            select.callback = choose
            self.add_item(select)
            button = discord.ui.Button(label="Удалить выбранные", style=discord.ButtonStyle.danger,
                                       disabled=not self.selected)

            async def confirm_selection(interaction):
                confirm = PanelView(bot, actor_id, guild_id)
                approve = discord.ui.Button(label="Подтвердить удаление", style=discord.ButtonStyle.danger)

                async def remove(component):
                    await component.response.defer()
                    count = 0
                    for index in sorted(self.selected):
                        label, kind, key = entries[index]
                        if kind == "custom":
                            count += bool(await bot.db.execute_changed(
                                "DELETE FROM custom_events WHERE guild_id=? AND id=?", (guild_id, key)))
                        else:
                            await bot.db.execute(
                                """INSERT INTO event_overrides(guild_id,event_key,name,clock,enabled) VALUES(?,?,?,?,0)
                                   ON CONFLICT(guild_id,event_key) DO UPDATE SET enabled=0""",
                                (guild_id, key, key.split("@")[0], key.split("@")[-1] if "@" in key else "21:55"))
                            count += 1
                    await component.edit_original_response(content=f"Удалено мероприятий: {count}.", embed=None, view=None)

                approve.callback = remove
                confirm.add_item(approve)
                names = "\n".join(label_safe(entries[i][0]) for i in sorted(self.selected))
                await interaction.response.edit_message(content="Удалить выбранные мероприятия?\n" + names[:1800],
                                                        embed=None, view=confirm)

            button.callback = confirm_selection
            self.add_item(button)
        if page > 0:
            self.add_page_button("Назад", page - 1)
        if (page + 1) * 25 < len(entries):
            self.add_page_button("Далее", page + 1)

    def add_page_button(self, label, page):
        button = discord.ui.Button(label=label)

        async def change(interaction):
            await interaction.response.edit_message(content="Выберите мероприятие для удаления.",
                view=DeleteEventView(self.bot, self.actor_id, self.guild_id, self.entries, page, self.selected))

        button.callback = change
        self.add_item(button)


def label_safe(value: str) -> str:
    return discord.utils.escape_markdown(value)


class ControlPanel(PanelView):
    @discord.ui.button(label="Каналы и роли", emoji="⚙️", style=discord.ButtonStyle.primary)
    async def settings(self, interaction: discord.Interaction, button: discord.ui.Button):
        view = PanelView(self.bot, self.actor_id, self.guild_id)
        keys = list(SETTING_LABELS)
        for i in range(0, len(keys), 25):
            view.add_item(SettingSelect(keys[i:i + 25]))
        await interaction.response.edit_message(content="Выберите настройку, затем канал или роль.", view=view)

    @discord.ui.button(label="Мероприятия", emoji="📅", style=discord.ButtonStyle.primary)
    async def events(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        rows = await self.bot.db.fetchall("SELECT * FROM event_overrides WHERE guild_id=?", (self.guild_id,))
        custom = await self.bot.db.fetchall("SELECT * FROM custom_events WHERE guild_id=? ORDER BY id", (self.guild_id,))
        view = PanelView(self.bot, self.actor_id, self.guild_id)
        async def edit(component):
            await component.response.send_modal(EventModal(self.bot, self.guild_id))
        edit_button = discord.ui.Button(label="Добавить / изменить", style=discord.ButtonStyle.primary)
        edit_button.callback = edit
        view.add_item(edit_button)
        async def keys(component):
            lines = [f"{n}@{t}" for n, times in DAILY for t in times] + ["Ограбление банка", "Захват авианосца"]
            lines += [f"#{r['id']} · {r['name']}" for r in custom]
            await component.response.send_message("\n".join(lines)[:3900], ephemeral=True)
        key_button = discord.ui.Button(label="Ключи для редактирования")
        key_button.callback = keys
        view.add_item(key_button)
        async def delete(component):
            await component.response.defer()
            disabled = {r["event_key"] for r in rows if not r["enabled"]}
            entries = [(f"{name} · {clock}", "builtin", f"{name}@{clock}")
                       for name, times in DAILY for clock in times
                       if f"{name}@{clock}" not in disabled and name not in disabled]
            entries += [(name, "builtin", name) for name in ("Ограбление банка", "Захват авианосца")
                        if name not in disabled]
            entries += [(r["name"], "custom", r["id"]) for r in custom]
            builtin_keys = {key for _, _, key in entries}
            entries += [(r["name"], "override", r["event_key"]) for r in rows
                        if r["enabled"] and r["event_key"] not in builtin_keys
                        and r["event_key"] not in {n for n, _ in DAILY}]
            await component.edit_original_response(content="Выберите мероприятие для удаления." if entries else
                                                   "Мероприятий нет.", embed=None,
                view=DeleteEventView(self.bot, self.actor_id, self.guild_id, entries) if entries else None)
        delete_button = discord.ui.Button(label="Удалить мероприятие", emoji="🗑️", style=discord.ButtonStyle.danger)
        delete_button.callback = delete
        view.add_item(delete_button)
        await interaction.edit_original_response(content=None, embed=schedule_embed(rows, custom), view=view)

    @discord.ui.button(label="Доступ к командам", emoji="🔐", style=discord.ButtonStyle.primary)
    async def access(self, interaction: discord.Interaction, button: discord.ui.Button):
        names = [c.name for c in self.bot.tree.get_commands() if c.name not in
                 {"panel", "command_access", "command_access_view"}]
        view = PanelView(self.bot, self.actor_id, self.guild_id)
        for i in range(0, len(names), 25):
            view.add_item(AccessSelect(names[i:i + 25]))
        await interaction.response.edit_message(content="Выберите одну или несколько команд в одном списке, затем роли.", view=view)


class ControlCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="panel", description="Открыть панель управления Shelby")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def panel(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        embed = discord.Embed(title="⚙️ Shelby Family • Панель управления",
                              description="Настройте каналы, роли, мероприятия и доступ к командам.",
                              colour=discord.Colour(0xC6A052))
        embed.set_footer(text="Shelby Family • Nova RP")
        await interaction.followup.send(embed=embed, view=ControlPanel(self.bot, interaction.user.id, interaction.guild.id),
                                        ephemeral=True)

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
