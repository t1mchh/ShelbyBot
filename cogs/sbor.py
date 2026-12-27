"""Family event announcements with database-backed, restart-safe voting."""
from __future__ import annotations

import logging
import re

import discord
from discord import app_commands
from discord.ext import commands

from utils import (
    COLOR_GOLD, ChannelSetupView, is_staff, now_iso, shelby_embed,
    visible_channel_overwrites,
)

log = logging.getLogger("shelby.sbor")
EVENTS = (
    "Битва за причал", "Война за Ресурсы (ВЗР)", "Захват литейного завода",
    "Захват завода РП тикетов", "Захват оружейного завода", "Захват Кайо-Перико",
    "Битва семей / Бизнес", "Захват виноградников", "Оставленные компоненты",
    "Захват авианосца", "Битва за рейтинг", "Семейный рейд / Караван",
    "Ограбление (Магазин / Банк / Нарко)", "Контроль штата / Общий сбор",
)
SBOR_TEMPLATE = r"shelby:sbor:(?P<id>\d+):(?P<ans>yes|no)"


async def render_sbor(bot: commands.Bot, event_id: int) -> discord.Embed:
    event = await bot.db.fetchone("SELECT * FROM sbor_events WHERE id=?", (event_id,))  # type: ignore[attr-defined]
    if not event:
        return shelby_embed("Сбор недоступен", "Запись о сборе не найдена.")
    rows = await bot.db.fetchall("SELECT user_id,response FROM sbor_responses WHERE event_id=? ORDER BY updated_at", (event_id,))  # type: ignore[attr-defined]
    yes = [f"<@{row['user_id']}>" for row in rows if row["response"] == "yes"]
    no = [f"<@{row['user_id']}>" for row in rows if row["response"] == "no"]
    embed = shelby_embed(
        f"Семейный сбор • {event['event']}",
        f"**Время:** {discord.utils.escape_markdown(event['event_time'])}\n"
        f"**Участие:** <@&{event['role_id']}>\n\nПрисоединяйтесь к делу семьи.\n\n"
        f"**Идут — {len(yes)}**\n" + ("\n".join(yes) if yes else "—") + "\n\n"
        f"**Не смогут — {len(no)}**\n" + ("\n".join(no) if no else "—"),
        color=COLOR_GOLD,
    )
    embed.add_field(name="Сбор №", value=str(event_id), inline=True)
    return embed


class SborButton(discord.ui.DynamicItem[discord.ui.Button], template=SBOR_TEMPLATE):
    def __init__(self, event_id: int, answer: str, *, item: discord.ui.Button | None = None):
        button = item or discord.ui.Button(
            label="Буду" if answer == "yes" else "Не смогу",
            emoji="✅" if answer == "yes" else "❌",
            style=discord.ButtonStyle.success if answer == "yes" else discord.ButtonStyle.secondary,
            custom_id=f"shelby:sbor:{event_id}:{answer}",
        )
        super().__init__(button)
        self.event_id = event_id
        self.answer = answer

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Item, match: re.Match[str], /
    ) -> SborButton:
        return cls(int(match["id"]), match["ans"], item=item)  # type: ignore[arg-type]

    async def callback(self, interaction: discord.Interaction) -> None:
        bot = interaction.client
        # Acknowledge as a component update; the public message itself is then refreshed below.
        await interaction.response.defer()
        event = await bot.db.fetchone("SELECT active FROM sbor_events WHERE id=?", (self.event_id,))  # type: ignore[attr-defined]
        if not event or not event["active"]:
            await interaction.followup.send("Этот сбор уже закрыт.", ephemeral=True)
            return
        await bot.db.set_sbor_response(self.event_id, interaction.user.id, self.answer)  # type: ignore[attr-defined]
        if interaction.message:
            try:
                await interaction.message.edit(embed=await render_sbor(bot, self.event_id), view=SborView(self.event_id))
            except discord.NotFound:
                log.info("Sbor message %s is no longer available", interaction.message.id)
            except discord.HTTPException:
                log.exception("Could not refresh sbor %s", self.event_id)


class SborView(discord.ui.View):
    def __init__(self, event_id: int):
        super().__init__(timeout=None)
        self.add_item(SborButton(event_id, "yes"))
        self.add_item(SborButton(event_id, "no"))


class SborCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _publish_sbor(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        role: discord.Role,
        event_name: str,
        event_time: str,
    ) -> str:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        event_id = await self.bot.db.execute(
            "INSERT INTO sbor_events(guild_id,channel_id,role_id,event,event_time,created_by,created_at) VALUES(?,?,?,?,?,?,?)",
            (interaction.guild.id, channel.id, role.id, event_name, event_time[:200], interaction.user.id, now_iso()),
        )
        try:
            message = await channel.send(
                content=role.mention,
                embed=await render_sbor(self.bot, event_id),
                view=SborView(event_id),
                allowed_mentions=discord.AllowedMentions(roles=True),
            )
            await self.bot.db.execute("UPDATE sbor_events SET message_id=? WHERE id=?", (message.id, event_id))
        except (discord.Forbidden, discord.HTTPException):
            await self.bot.db.execute("UPDATE sbor_events SET active=0 WHERE id=?", (event_id,))
            raise
        return message.jump_url

    @app_commands.command(name="sbor", description="Опубликовать объявление о семейном сборе")
    @app_commands.rename(role="роль", event="событие", event_time="время")
    @app_commands.describe(role="Роль, которую нужно оповестить", event="Семейное событие", event_time="Время проведения")
    @app_commands.choices(event=[app_commands.Choice(name=value, value=value) for value in EVENTS])
    async def sbor(
        self,
        interaction: discord.Interaction,
        role: discord.Role,
        event: app_commands.Choice[str],
        event_time: str,
    ) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        staff_id = await self.bot.db.get_setting(interaction.guild.id, "staff_role_id") if interaction.guild else None
        if not isinstance(interaction.user, discord.Member) or not is_staff(interaction.user, staff_id or 0):
            await interaction.followup.send("Команда доступна старшему составу и администраторам.", ephemeral=True)
            return
        if not interaction.guild:
            await interaction.followup.send("Канал сборов не настроен.", ephemeral=True)
            return
        channel_id = await self.bot.db.get_setting(interaction.guild.id, "sbor_channel_id")
        channel = interaction.guild.get_channel(channel_id) if channel_id else None
        if not isinstance(channel, discord.TextChannel):
            staff_role = interaction.guild.get_role(staff_id) if staff_id else None
            overwrites = visible_channel_overwrites(interaction.guild, bot_member=interaction.guild.me, staff_role=staff_role)

            async def continue_setup(_component: discord.Interaction, selected: discord.TextChannel) -> str:
                url = await self._publish_sbor(interaction, selected, role, event.value, str(event_time))
                return f"Сбор опубликован: {url}"

            await interaction.followup.send(
                "Канал сборов не настроен или больше не существует. Выберите текстовый канал либо создайте новый.",
                view=ChannelSetupView(
                    setting_key="sbor_channel_id", channel_name="семейные-сборы",
                    guild_id=interaction.guild.id, actor_id=interaction.user.id,
                    overwrites=overwrites, on_complete=continue_setup,
                ), ephemeral=True,
            )
            return
        try:
            url = await self._publish_sbor(interaction, channel, role, event.value, str(event_time))
        except discord.Forbidden:
            log.warning("Missing send/embed permission in sbor channel %s", channel.id)
            await interaction.followup.send("У бота нет прав для публикации сбора.", ephemeral=True)
            return
        except discord.HTTPException:
            log.exception("Failed to publish family event %s", event.value)
            await interaction.followup.send("Не удалось опубликовать сбор.", ephemeral=True)
            return
        await interaction.followup.send(f"Сбор опубликован: {url}", ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SborCog(bot))
