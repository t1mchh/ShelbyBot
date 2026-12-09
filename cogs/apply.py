"""Private family intake threads with one active application per user."""
from __future__ import annotations

import logging
import re

import discord
from discord import app_commands
from discord.ext import commands

from config import cfg
from utils import COLOR_GOLD, shelby_embed

log = logging.getLogger("shelby.apply")
APPLY_TEMPLATE = r"shelby:apply:start"


class ApplyPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(ApplyButton())


class ApplyButton(discord.ui.DynamicItem[discord.ui.Button], template=APPLY_TEMPLATE):
    def __init__(self, *, item: discord.ui.Button | None = None):
        super().__init__(item or discord.ui.Button(
            label="Подать заявку в семью",
            emoji="📨",
            style=discord.ButtonStyle.primary,
            custom_id="shelby:apply:start",
        ))

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Item, match: re.Match[str], /
    ) -> ApplyButton:
        return cls(item=item)  # type: ignore[arg-type]

    async def callback(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        parent = interaction.channel
        if not guild or not isinstance(parent, discord.TextChannel):
            await interaction.response.send_message("Панель должна находиться в текстовом канале сервера.", ephemeral=True)
            return
        if cfg.apply_channel_id and parent.id != cfg.apply_channel_id:
            await interaction.response.send_message("Заявки здесь не принимаются.", ephemeral=True)
            return
        bot = interaction.client
        existing = await bot.db.fetchone(  # type: ignore[attr-defined]
            "SELECT id,thread_id FROM applications WHERE guild_id=? AND user_id=? AND status IN ('creating','open') ORDER BY id DESC LIMIT 1",
            (guild.id, interaction.user.id),
        )
        if existing and existing["thread_id"]:
            try:
                thread = await bot.fetch_channel(existing["thread_id"])
                if isinstance(thread, discord.Thread) and not thread.archived:
                    await interaction.response.send_message(f"У вас уже открыта заявка: <#{thread.id}>.", ephemeral=True)
                    return
            except discord.NotFound:
                pass
            except discord.Forbidden:
                await interaction.response.send_message("У вас уже есть активная заявка. Обратитесь к старшему составу.", ephemeral=True)
                return
            except discord.HTTPException:
                log.exception("Could not check existing application for %s", interaction.user.id)
                await interaction.response.send_message("Не удалось проверить ваши заявки. Попробуйте позже.", ephemeral=True)
                return
            await bot.db.finish_application(existing["id"], existing["thread_id"], "closed")  # type: ignore[attr-defined]
        claim_id = await bot.db.claim_application(guild.id, interaction.user.id)  # type: ignore[attr-defined]
        if claim_id is None:
            await interaction.response.send_message("У вас уже есть активная заявка.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        thread: discord.Thread | None = None
        try:
            thread = await parent.create_thread(
                name=f"Заявка • {interaction.user.display_name}"[:100],
                type=discord.ChannelType.private_thread,
                invitable=False,
                reason=f"Семейная заявка от {interaction.user} ({interaction.user.id})",
            )
            await thread.add_user(interaction.user)
            staff_role = guild.get_role(cfg.staff_role_id) if cfg.staff_role_id else None
            content = f"{staff_role.mention}\n" if staff_role else ""
            content += f"{interaction.user.mention}, укажите **игровой ник, статик и возраст**, затем зайдите в голосовой канал приёмной."
            await thread.send(
                content,
                allowed_mentions=discord.AllowedMentions(
                    users=[interaction.user], roles=[staff_role] if staff_role else [], everyone=False
                ),
            )
            await bot.db.finish_application(claim_id, thread.id, "open")  # type: ignore[attr-defined]
        except discord.Forbidden:
            if thread:
                try:
                    await thread.delete(reason="Не удалось открыть заявку полностью")
                except discord.HTTPException:
                    log.exception("Could not clean failed application thread %s", thread.id)
            await bot.db.finish_application(claim_id, thread.id if thread else None, "failed")  # type: ignore[attr-defined]
            await interaction.followup.send("Не удалось создать приватную ветку. Проверьте права бота.", ephemeral=True)
            return
        except discord.HTTPException:
            log.exception("Could not create application thread")
            if thread:
                try:
                    await thread.delete(reason="Не удалось открыть заявку полностью")
                except discord.HTTPException:
                    log.exception("Could not clean failed application thread %s", thread.id)
            await bot.db.finish_application(claim_id, thread.id if thread else None, "failed")  # type: ignore[attr-defined]
            await interaction.followup.send("Discord не выполнил создание заявки. Попробуйте позже.", ephemeral=True)
            return
        await interaction.followup.send(f"Приватная заявка создана: {thread.mention}", ephemeral=True)


class ApplyCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="setup_apply", description="Создать панель приёма в семью")
    async def setup_apply(self, interaction: discord.Interaction) -> None:
        if not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("Команда доступна администраторам.", ephemeral=True)
            return
        embed = shelby_embed(
            "Приём в Shelby Family",
            "Нажмите кнопку, чтобы открыть приватную ветку с сотрудником семьи.",
            color=COLOR_GOLD,
        )
        try:
            await interaction.response.send_message(embed=embed, view=ApplyPanelView())
        except discord.HTTPException:
            log.exception("Could not publish family application panel")
            if interaction.response.is_done():
                await interaction.followup.send("Не удалось создать панель.", ephemeral=True)
            else:
                await interaction.response.send_message("Не удалось создать панель.", ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ApplyCog(bot))
