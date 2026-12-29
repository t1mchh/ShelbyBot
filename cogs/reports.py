"""Bonus/activity report panel, screenshot intake and staff decisions."""
from __future__ import annotations

import logging
import re
from urllib.parse import urlparse

import discord
from discord import app_commands
from discord.ext import commands

from utils import (
    COLOR_GOLD, COLOR_GRAPHITE, ChannelSetupView, is_staff, now_iso,
    shelby_embed, visible_channel_overwrites,
)

log = logging.getLogger("shelby.reports")
REQUIRE_SCREENSHOT = True
REPORT_TEMPLATE = r"shelby:report:(?P<id>\d+):(?P<action>approve|reject)"
LEGACY_PAID_TEMPLATE = r"shelby:report:(?P<id>\d+):paid"


class ReportPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Отправить отчёт", emoji="📦", style=discord.ButtonStyle.primary, custom_id="shelby:report:submit")
    async def submit(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(ReportModal())


class ReportModal(discord.ui.Modal, title="Отчёт Shelby Family"):
    nickname = discord.ui.TextInput(label="Игровой ник", max_length=100)
    work = discord.ui.TextInput(label="Что сделано", style=discord.TextStyle.paragraph, max_length=1000)
    proof_link = discord.ui.TextInput(label="Ссылка на откат (необязательно)", required=False, max_length=400)

    def __init__(self):
        super().__init__(timeout=300)
        self.screenshot = discord.ui.FileUpload(custom_id="report_screenshot", required=REQUIRE_SCREENSHOT, max_values=1)
        self.add_item(discord.ui.Label(text="Скриншот выполненной работы", component=self.screenshot))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            await interaction.response.send_message("Форма доступна только на сервере.", ephemeral=True)
            return
        uploads = self.screenshot.values
        if REQUIRE_SCREENSHOT and not uploads:
            await interaction.response.send_message("Для отчёта необходимо приложить скриншот.", ephemeral=True)
            return
        upload = uploads[0] if uploads else None
        if upload and (not upload.content_type or not upload.content_type.startswith("image/")):
            await interaction.response.send_message("Загрузите скриншот в формате изображения.", ephemeral=True)
            return
        proof = str(self.proof_link).strip()
        parsed_proof = urlparse(proof) if proof else None
        if proof and (parsed_proof.scheme not in ("http", "https") or not parsed_proof.netloc):
            await interaction.response.send_message("Ссылка на откат должна начинаться с http:// или https://.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        channel_id = await interaction.client.db.get_setting(interaction.guild.id, "reports_channel_id")  # type: ignore[attr-defined]
        channel = interaction.guild.get_channel(channel_id) if channel_id else None
        if not isinstance(channel, discord.TextChannel):
            await interaction.followup.send("Канал отчётов не настроен или не найден.", ephemeral=True)
            return
        report_id = await interaction.client.db.execute(  # type: ignore[attr-defined]
            "INSERT INTO reports(guild_id,author_id,nickname,work,details,created_at) VALUES(?,?,?,?,?,?)",
            (interaction.guild.id, interaction.user.id, str(self.nickname), str(self.work), proof, now_iso()),
        )
        embed = shelby_embed(f"Отчёт на премию №{report_id}", color=COLOR_GOLD)
        embed.add_field(name="Автор", value=f"{interaction.user.mention} (`{interaction.user.id}`)", inline=False)
        embed.add_field(name="Игровой ник", value=discord.utils.escape_markdown(str(self.nickname)), inline=True)
        embed.add_field(name="Выполненная работа", value=str(self.work), inline=False)
        embed.add_field(name="Ссылка на откат", value=discord.utils.escape_markdown(proof) if proof else "Не приложена", inline=False)
        embed.add_field(name="Отправлен", value=now_iso(), inline=False)
        if upload:
            embed.set_image(url=f"attachment://{upload.filename}")
        try:
            file = await upload.to_file() if upload else None
            if file:
                message = await channel.send(embed=embed, view=ReportDecisionView(report_id), file=file)
            else:
                message = await channel.send(embed=embed, view=ReportDecisionView(report_id))
            await interaction.client.db.execute("UPDATE reports SET message_id=? WHERE id=?", (message.id, report_id))  # type: ignore[attr-defined]
        except discord.Forbidden:
            await interaction.client.db.execute("DELETE FROM reports WHERE id=? AND status='open'", (report_id,))  # type: ignore[attr-defined]
            log.warning("Missing permissions in reports channel %s", channel.id)
            await interaction.followup.send("Не удалось отправить отчёт: у бота нет прав в канале старшего состава.", ephemeral=True)
            return
        except discord.HTTPException:
            await interaction.client.db.execute("DELETE FROM reports WHERE id=? AND status='open'", (report_id,))  # type: ignore[attr-defined]
            log.exception("Could not publish report %s", report_id)
            await interaction.followup.send("Не удалось отправить отчёт. Попробуйте позже.", ephemeral=True)
            return
        await interaction.followup.send("Отчёт отправлен старшему составу.", ephemeral=True)


class ReportActionButton(discord.ui.DynamicItem[discord.ui.Button], template=REPORT_TEMPLATE):
    def __init__(self, report_id: int, action: str, *, item: discord.ui.Button | None = None):
        button = item or discord.ui.Button(
            label="Принять" if action == "approve" else "Отклонить",
            emoji="✅" if action == "approve" else "❌",
            style=discord.ButtonStyle.success if action == "approve" else discord.ButtonStyle.danger,
            custom_id=f"shelby:report:{report_id}:{action}",
        )
        super().__init__(button)
        self.report_id = report_id
        self.action = action

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Item, match: re.Match[str], /
    ) -> ReportActionButton:
        return cls(int(match["id"]), match["action"], item=item)  # type: ignore[arg-type]

    async def callback(self, interaction: discord.Interaction) -> None:
        # Defer the component update because success edits the public report message.
        await interaction.response.defer()
        staff_id = await interaction.client.db.get_setting(interaction.guild.id, "staff_role_id") if interaction.guild else None  # type: ignore[attr-defined]
        if not isinstance(interaction.user, discord.Member) or not is_staff(interaction.user, staff_id or 0):
            await interaction.followup.send("Доступно только старшему составу и администраторам.", ephemeral=True)
            return
        status = "approved" if self.action == "approve" else "rejected"
        won = await interaction.client.db.resolve_report(self.report_id, status, interaction.user.id)  # type: ignore[attr-defined]
        if not won:
            await interaction.followup.send("Отчёт уже обработан или не найден.", ephemeral=True)
            return
        if interaction.message and interaction.message.embeds:
            embed = interaction.message.embeds[0]
            embed.color = COLOR_GOLD if status == "approved" else COLOR_GRAPHITE
            title = "Принят" if status == "approved" else "Отклонён"
            embed.add_field(name="Статус", value=f"{title} • {interaction.user.mention}\n{now_iso()}", inline=False)
            try:
                await interaction.message.edit(embed=embed, view=None)
            except discord.NotFound:
                log.info("Report message is missing for report %s", self.report_id)
            except discord.HTTPException:
                log.exception("Could not update report message %s", self.report_id)
        row = await interaction.client.db.fetchone("SELECT author_id FROM reports WHERE id=?", (self.report_id,))  # type: ignore[attr-defined]
        if row:
            try:
                author = interaction.client.get_user(row["author_id"]) or await interaction.client.fetch_user(row["author_id"])
                outcome = "принят" if status == "approved" else "отклонён"
                await author.send(embed=shelby_embed(f"Отчёт №{self.report_id} {outcome}", color=COLOR_GOLD if status == "approved" else COLOR_GRAPHITE))
            except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                log.warning("Could not DM report author for report %s", self.report_id)
                if interaction.message:
                    try:
                        await interaction.message.reply("ЛС автора недоступны. Решение указано в карточке.",
                                                        allowed_mentions=discord.AllowedMentions.none())
                    except discord.HTTPException:
                        log.exception("Could not record DM failure for report %s", self.report_id)


class LegacyPaidButton(discord.ui.DynamicItem[discord.ui.Button], template=LEGACY_PAID_TEMPLATE):
    """Continue dispatching pre-refactor persistent paid buttons already on Discord."""

    def __init__(self, report_id: int, *, item: discord.ui.Button | None = None):
        super().__init__(item or discord.ui.Button(
            label="Выплачено", emoji="✅", style=discord.ButtonStyle.success,
            custom_id=f"shelby:report:{report_id}:paid",
        ))
        self.report_id = report_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Item, match: re.Match[str], /
    ) -> LegacyPaidButton:
        return cls(int(match["id"]), item=item)  # type: ignore[arg-type]

    async def callback(self, interaction: discord.Interaction) -> None:
        # Defer the component update because success edits the public report message.
        await interaction.response.defer()
        staff_id = await interaction.client.db.get_setting(interaction.guild.id, "staff_role_id") if interaction.guild else None  # type: ignore[attr-defined]
        if not isinstance(interaction.user, discord.Member) or not is_staff(interaction.user, staff_id or 0):
            await interaction.followup.send("Доступно только старшему составу и администраторам.", ephemeral=True)
            return
        if not await interaction.client.db.resolve_report(self.report_id, "paid", interaction.user.id):  # type: ignore[attr-defined]
            await interaction.followup.send("Отчёт уже обработан или не найден.", ephemeral=True)
            return
        if interaction.message and interaction.message.embeds:
            embed = interaction.message.embeds[0]
            embed.color = COLOR_GOLD
            embed.add_field(name="Статус", value=f"Выплачено • {interaction.user.mention}\n{now_iso()}", inline=False)
            try:
                await interaction.message.edit(embed=embed, view=None)
            except discord.HTTPException:
                log.exception("Could not update legacy report %s", self.report_id)
        row = await interaction.client.db.fetchone("SELECT author_id FROM reports WHERE id=?", (self.report_id,))  # type: ignore[attr-defined]
        if row:
            try:
                author = interaction.client.get_user(row["author_id"]) or await interaction.client.fetch_user(row["author_id"])
                await author.send(embed=shelby_embed(f"Отчёт №{self.report_id} выплачен", color=COLOR_GOLD))
            except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                log.warning("Could not DM report author for paid report %s", self.report_id)
                if interaction.message:
                    try:
                        await interaction.message.reply("ЛС автора недоступны. Выплата указана в карточке.",
                                                        allowed_mentions=discord.AllowedMentions.none())
                    except discord.HTTPException:
                        log.exception("Could not record DM failure for report %s", self.report_id)


class ReportDecisionView(discord.ui.View):
    def __init__(self, report_id: int):
        super().__init__(timeout=None)
        self.add_item(ReportActionButton(report_id, "approve"))
        self.add_item(ReportActionButton(report_id, "reject"))


class ReportsCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="setup_reports", description="Создать панель отправки отчётов")
    async def setup_reports(self, interaction: discord.Interaction) -> None:
        if not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("Команда доступна администраторам.", ephemeral=True)
            return
        guild = interaction.guild
        panel_channel = interaction.channel
        if not guild or not isinstance(panel_channel, discord.TextChannel):
            await interaction.response.send_message("Команду нужно вызвать в текстовом канале сервера.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        reports_id = await self.bot.db.get_setting(guild.id, "reports_channel_id")  # type: ignore[attr-defined]
        reports_channel = guild.get_channel(reports_id) if reports_id else None

        async def publish_panel(_component: discord.Interaction, _reports_channel: discord.TextChannel) -> str:
            return await self._publish_report_panel(panel_channel)

        if not isinstance(reports_channel, discord.TextChannel):
            staff_id = await self.bot.db.get_setting(guild.id, "staff_role_id")  # type: ignore[attr-defined]
            staff_role = guild.get_role(staff_id) if staff_id else None
            await interaction.followup.send(
                "Канал отчётов не настроен или удалён. Выберите закрытый текстовый канал либо создайте новый автоматически.",
                view=ChannelSetupView(
                    setting_key="reports_channel_id", channel_name="проверка-отчётов",
                    guild_id=guild.id, actor_id=interaction.user.id,
                    overwrites=visible_channel_overwrites(
                        guild, bot_member=guild.me, staff_role=staff_role, staff_only=True,
                    ),
                    on_complete=publish_panel,
                ), ephemeral=True,
            )
            return
        try:
            result = await self._publish_report_panel(panel_channel)
        except discord.Forbidden:
            await interaction.followup.send("У бота нет прав отправить панель в этот канал.", ephemeral=True)
        except discord.HTTPException:
            log.exception("Could not publish report panel in channel %s", panel_channel.id)
            await interaction.followup.send("Не удалось опубликовать панель. Попробуйте позже.", ephemeral=True)
        else:
            await interaction.followup.send(result, ephemeral=True)

    async def _publish_report_panel(self, channel: discord.TextChannel) -> str:
        embed = shelby_embed("Отчёты на премию", "Приложите скриншот выполненной работы и заполните форму.", color=COLOR_GOLD)
        try:
            message = await channel.send(embed=embed, view=ReportPanelView())
        except discord.Forbidden:
            log.warning("Missing permissions to publish reports panel in channel %s", channel.id)
            raise
        return f"Панель отчётов опубликована: {message.jump_url}"


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ReportsCog(bot))
