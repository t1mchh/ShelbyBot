"""Administrative event and command access configuration."""
from __future__ import annotations

import hashlib

import discord
from discord import app_commands
from discord.ext import commands

from cogs.reminders import CLOCK_RE, parse_days, format_days
from config import SETTING_LABELS, ROLE_SETTINGS


def schedule_embed(overrides=(), custom=()) -> discord.Embed:
    """Render the family schedule for people, keeping keys for editing separately."""
    embed = discord.Embed(title="🥃 Семейные дела", colour=discord.Colour(0xC6A052))
    mapping = {r["event_key"]: r for r in overrides}
    lines = []
    for row in mapping.values():
        if row["enabled"]:
            lines.append(f"• **{row['clock']}** — {row['name']}" +
                         (f" · {format_days(row['days'])}" if row["days"] else ""))
    for row in custom:
        if row["enabled"]:
            lines.append(f"• **{row['clock']}** — {row['name']}" +
                         (f" · {format_days(row['days'])}" if row["days"] else ""))
    embed.description = "\n".join(lines)[:3900] or "Мероприятий пока нет. Добавьте их в панели."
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


def parse_import(text: str) -> list[tuple[str, str, str, str, str]]:
    """Parse lines of Название | ЧЧ:ММ / ЧЧ:ММ | дни | заметка."""
    events = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        parts = [part.strip() for part in line.split("|")]
        if not 2 <= len(parts) <= 4 or not 1 <= len(parts[0]) <= 100:
            raise ValueError(f"Строка {number}: формат Название | время | дни | заметка.")
        name, clocks = parts[:2]
        days = parse_days(parts[2] if len(parts) > 2 else "ежедневно")
        note = parts[3] if len(parts) > 3 else ""
        times = [t.strip() for t in clocks.split("/")]
        if days is None or len(note) > 500 or not all(CLOCK_RE.fullmatch(t) for t in times):
            raise ValueError(f"Строка {number}: проверьте время, дни и заметку.")
        for clock in times:
            key = "import_" + hashlib.sha256(f"{name.casefold()}|{clock}|{days}".encode()).hexdigest()[:32]
            events[key] = (key, name, clock, days, note)
    if not events:
        raise ValueError("Список пуст.")
    return list(events.values())


class ImportPreview(PanelView):
    def __init__(self, bot, actor_id, guild_id, events):
        super().__init__(bot, actor_id, guild_id)
        self.events = events

    @discord.ui.button(label="Сохранить расписание", style=discord.ButtonStyle.success)
    async def save(self, interaction, button):
        await interaction.response.defer()
        await self.bot.db.execute_many(
            """INSERT INTO event_overrides(guild_id,event_key,name,clock,days,note,enabled)
               VALUES(?,?,?,?,?,?,1) ON CONFLICT(guild_id,event_key) DO UPDATE SET
               name=excluded.name,clock=excluded.clock,days=excluded.days,note=excluded.note,enabled=1""",
            [(self.guild_id, *event) for event in self.events],
        )
        await interaction.edit_original_response(content=f"Сохранено событий: {len(self.events)}.", embed=None, view=None)

    @discord.ui.button(label="Отмена", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        await interaction.response.edit_message(content="Импорт отменён.", embed=None, view=None)


class ImportModal(discord.ui.Modal, title="Импорт расписания"):
    text = discord.ui.TextInput(label="Название | время | дни | заметка",
        style=discord.TextStyle.paragraph, max_length=4000,
        placeholder="Война за ресурсы | 00:00 / 02:00 | ежедневно\nОграбление банка | 21:55 | пн,ср,сб")

    def __init__(self, bot, guild_id):
        super().__init__()
        self.bot, self.guild_id = bot, guild_id

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True)
        if (interaction.guild_id != self.guild_id or not isinstance(interaction.user, discord.Member)
                or not interaction.user.guild_permissions.administrator):
            await interaction.followup.send("Недостаточно прав.", ephemeral=True)
            return
        try:
            events = parse_import(str(self.text))
        except ValueError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return
        preview = "\n".join(f"{name} · {clock} · {format_days(days)}" for _, name, clock, days, _ in events)
        await interaction.followup.send(f"К сохранению: {len(events)}\n{preview[:3700]}", ephemeral=True,
            view=ImportPreview(self.bot, interaction.user.id, self.guild_id, events))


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
                            count += bool(await bot.db.execute_changed(
                                "DELETE FROM event_overrides WHERE guild_id=? AND event_key=?", (guild_id, key)))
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
        async def import_schedule(component):
            await component.response.send_modal(ImportModal(self.bot, self.guild_id))
        import_button = discord.ui.Button(label="Импорт расписания", emoji="📥", style=discord.ButtonStyle.primary)
        import_button.callback = import_schedule
        view.add_item(import_button)
        async def keys(component):
            lines = [r["event_key"] for r in rows if r["enabled"]]
            lines += [f"#{r['id']} · {r['name']}" for r in custom]
            await component.response.send_message("\n".join(lines)[:3900] or "Мероприятий нет.", ephemeral=True)
        key_button = discord.ui.Button(label="Ключи для редактирования")
        key_button.callback = keys
        view.add_item(key_button)
        async def delete(component):
            await component.response.defer()
            entries = [(r["name"], "custom", r["id"]) for r in custom]
            entries += [(r["name"], "override", r["event_key"]) for r in rows if r["enabled"]]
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
        lines = [f"{r['event_key']} → {r['name']} {r['clock']}" for r in rows if r["enabled"]]
        if not lines:
            await interaction.followup.send("Мероприятий нет.", ephemeral=True)
            return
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
