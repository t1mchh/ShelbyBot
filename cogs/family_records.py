"""Workoffs, name history and family accounts."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from pathlib import Path
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import discord
from discord import app_commands
from discord.ext import commands, tasks

from backups import create_backup, MSK
from utils import COLOR_GOLD, is_staff, now_iso, shelby_embed, offer_channel_setup

log = logging.getLogger("shelby.records")


async def staff(bot, interaction):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return False
    role = await bot.db.get_setting(interaction.guild.id, "staff_role_id")
    return is_staff(interaction.user, role or 0)


async def review_workoff(db, guild_id, request_id, reviewer, approved, note):
    """Resolve the request and its specific warning in one transaction."""
    async with db._write_lock:
        conn = db.connection
        await conn.execute("BEGIN IMMEDIATE")
        try:
            async with conn.execute(
                "SELECT * FROM workoff_requests WHERE guild_id=? AND id=? AND status='pending'",
                (guild_id, request_id),
            ) as cur:
                row = await cur.fetchone()
            if not row:
                await conn.rollback()
                return None
            if approved:
                async with conn.execute("DELETE FROM warnings WHERE guild_id=? AND user_id=? AND id=?",
                                        (guild_id, row["user_id"], row["warning_id"])) as cur:
                    if cur.rowcount != 1:
                        await conn.rollback()
                        return None
            await conn.execute(
                "UPDATE workoff_requests SET status=?,reviewer_id=?,review_note=?,reviewed_at=? WHERE id=?",
                ("approved" if approved else "rejected", reviewer, note, now_iso(), request_id),
            )
            await conn.commit()
            return dict(row)
        except BaseException:
            await conn.rollback()
            raise


async def notify_record(user, message, card=None):
    try:
        await user.send(message)
        return True
    except discord.HTTPException:
        if card:
            try:
                await card.reply("ЛС пользователя недоступны.", allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                log.exception("Could not record notification failure")
        return False


class WorkoffButton(discord.ui.DynamicItem[discord.ui.Button], template=r"shelby:workoff:(?P<id>\d+):(?P<action>approve|reject)"):
    def __init__(self, request_id, action, item=None):
        super().__init__(item or discord.ui.Button(
            label="Одобрить" if action == "approve" else "Отклонить",
            style=discord.ButtonStyle.success if action == "approve" else discord.ButtonStyle.danger,
            custom_id=f"shelby:workoff:{request_id}:{action}",
        ))
        self.request_id, self.action = request_id, action

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(int(match["id"]), match["action"], item)

    async def callback(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        bot = interaction.client
        if not await staff(bot, interaction):
            await interaction.followup.send("Доступно старшему составу.", ephemeral=True)
            return
        row = await review_workoff(bot.db, interaction.guild.id, self.request_id, interaction.user.id,
                                   self.action == "approve", None)
        if not row:
            await interaction.followup.send("Заявка обработана или выговор уже снят.", ephemeral=True)
            return
        status = "Одобрено" if self.action == "approve" else "Отклонено"
        card = interaction.message
        if card:
            embed = card.embeds[0] if card.embeds else shelby_embed("Отработка")
            embed.add_field(name=status, value=interaction.user.mention)
            try:
                await card.edit(embed=embed, view=None)
            except discord.HTTPException:
                log.exception("Could not update workoff card")
        member = interaction.guild.get_member(row["user_id"])
        if member:
            if self.action == "approve":
                cog = bot.get_cog("ModerationCog")
                if cog:
                    await cog._sync_warn_roles(interaction.guild, member)
            await notify_record(member, f"Отработка №{self.request_id}: {status}.", card)
        mod = bot.get_cog("ModerationCog")
        if mod:
            await mod._write_log(interaction.guild, shelby_embed(
                f"Отработка · {status}", f"<@{row['user_id']}> · {interaction.user.mention}", color=COLOR_GOLD))
        await interaction.followup.send(status, ephemeral=True)


class FamilyRecords(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.backup_loop.start()

    def cog_unload(self):
        self.backup_loop.cancel()

    @tasks.loop(time=datetime.strptime("04:00", "%H:%M").time().replace(tzinfo=MSK))
    async def backup_loop(self):
        try:
            await asyncio.to_thread(create_backup, Path(self.bot.db.path), Path(self.bot.db.path).parent / "backups")
        except Exception:
            log.exception("Scheduled SQLite backup failed")

    @backup_loop.before_loop
    async def before_backup(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        if after.bot or before.display_name == after.display_name:
            return
        try:
            await self.bot.db.execute(
                "INSERT INTO member_name_history(guild_id,user_id,old_name,new_name,changed_at) VALUES(?,?,?,?,?)",
                (after.guild.id, after.id, before.display_name, after.display_name, now_iso()),
            )
            channel_id = await self.bot.db.get_setting(after.guild.id, "mod_log_channel_id")
            channel = after.guild.get_channel(channel_id) if channel_id else None
            if isinstance(channel, discord.TextChannel):
                await channel.send(f"Ник <@{after.id}> изменён: {discord.utils.escape_markdown(before.display_name)} → "
                                   f"{discord.utils.escape_markdown(after.display_name)}",
                                   allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            log.exception("Name history failed", extra={"guild_id": after.guild.id})

    @app_commands.command(name="name_history", description="История ников участника")
    async def name_history(self, interaction: discord.Interaction, user: discord.Member):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await staff(self.bot, interaction):
            await interaction.followup.send("Нет доступа.", ephemeral=True)
            return
        rows = await self.bot.db.fetchall(
            "SELECT * FROM member_name_history WHERE guild_id=? AND user_id=? ORDER BY id DESC LIMIT 20",
            (interaction.guild.id, user.id),
        )
        text = "\n".join(f"{r['changed_at']} · {discord.utils.escape_markdown(r['old_name'])} → "
                         f"{discord.utils.escape_markdown(r['new_name'])}" for r in rows) or "История пуста."
        await interaction.followup.send(text[:3900], ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="workoff", description="Подать заявку на снятие выговора")
    async def workoff(self, interaction: discord.Interaction, description: app_commands.Range[str, 5, 1000],
                      proof_url: app_commands.Range[str, 8, 400]):
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        if not guild or urlparse(proof_url).scheme not in ("http", "https") or not urlparse(proof_url).netloc:
            await interaction.followup.send("Укажите ссылку http(s) на подтверждение.", ephemeral=True)
            return
        channel_id = await self.bot.db.get_setting(guild.id, "workoff_channel_id")
        channel = guild.get_channel(channel_id) if channel_id else None
        warning = await self.bot.db.fetchone("SELECT id FROM warnings WHERE guild_id=? AND user_id=? ORDER BY id LIMIT 1",
                                             (guild.id, interaction.user.id))
        if not warning:
            await interaction.followup.send("Нет активных выговоров.", ephemeral=True)
            return
        if not isinstance(channel, discord.TextChannel):
            await offer_channel_setup(interaction, "workoff_channel_id", "проверка-отработок")
            return
        try:
            request_id = await self.bot.db.execute(
                "INSERT INTO workoff_requests(guild_id,user_id,description,proof_url,created_at,warning_id) VALUES(?,?,?,?,?,?)",
                (guild.id, interaction.user.id, description, proof_url, now_iso(), warning["id"]),
            )
        except sqlite3.IntegrityError:
            await interaction.followup.send("Заявка уже на рассмотрении.", ephemeral=True)
            return
        view = discord.ui.View(timeout=None)
        for action in ("approve", "reject"):
            view.add_item(WorkoffButton(request_id, action))
        try:
            message = await channel.send(embed=shelby_embed(
                f"Отработка №{request_id}", f"{interaction.user.mention}\n{description}\n{proof_url}", color=COLOR_GOLD), view=view)
            await self.bot.db.execute("UPDATE workoff_requests SET message_id=? WHERE id=?", (message.id, request_id))
        except discord.HTTPException:
            await self.bot.db.execute("DELETE FROM workoff_requests WHERE id=?", (request_id,))
            log.exception("Could not publish workoff", extra={"guild_id": guild.id})
            await interaction.followup.send("Не удалось отправить заявку.", ephemeral=True)
            return
        await interaction.followup.send("Заявка отправлена.", ephemeral=True)

    @app_commands.command(name="treasury_add", description="Пополнить казну")
    async def treasury_add(self, interaction: discord.Interaction, amount: app_commands.Range[int, 1, 1000000000],
                           reason: app_commands.Range[str, 1, 500]):
        await self.treasury(interaction, amount, reason, "income")

    @app_commands.command(name="treasury_sub", description="Списать из казны")
    async def treasury_sub(self, interaction: discord.Interaction, amount: app_commands.Range[int, 1, 1000000000],
                           reason: app_commands.Range[str, 1, 500]):
        await self.treasury(interaction, amount, reason, "expense")

    async def treasury(self, interaction, amount, reason, kind):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await staff(self.bot, interaction) or not reason.strip():
            await interaction.followup.send("Нет доступа или причины.", ephemeral=True)
            return
        await self.bot.db.execute(
            "INSERT INTO treasury_log(guild_id,user_id,amount,type,reason,created_at) VALUES(?,?,?,?,?,?)",
            (interaction.guild.id, interaction.user.id, amount, kind, reason.strip(), now_iso()),
        )
        await interaction.followup.send("Операция записана.", ephemeral=True)

    @app_commands.command(name="treasury_balance", description="Баланс казны")
    async def treasury_balance(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await staff(self.bot, interaction):
            await interaction.followup.send("Нет доступа.", ephemeral=True)
            return
        guild_id = interaction.guild.id
        cutoff = (datetime.now(timezone.utc)-timedelta(days=7)).isoformat()
        row = await self.bot.db.fetchone(
            """SELECT COALESCE(SUM(CASE type WHEN 'income' THEN amount ELSE -amount END),0) AS balance,
               COALESCE(SUM(CASE WHEN created_at>=? THEN CASE type WHEN 'income' THEN amount ELSE -amount END ELSE 0 END),0) AS week
               FROM treasury_log WHERE guild_id=?""", (cutoff, guild_id))
        logs = await self.bot.db.fetchall("SELECT * FROM treasury_log WHERE guild_id=? ORDER BY id DESC LIMIT 10", (guild_id,))
        lines = "\n".join(f"{r['type']} {r['amount']} · {discord.utils.escape_markdown(r['reason'])}" for r in logs)
        await interaction.followup.send(f"Баланс: **{row['balance']}** · за 7 дней: **{row['week']}**\n{lines[:3500]}", ephemeral=True)

    @app_commands.command(name="warehouse_log", description="Учёт склада")
    @app_commands.choices(action=[app_commands.Choice(name="Приход", value="in"), app_commands.Choice(name="Расход", value="out")])
    async def warehouse_log(self, interaction: discord.Interaction, action: app_commands.Choice[str] | None = None,
                            item: app_commands.Range[str, 1, 100] | None = None,
                            qty: app_commands.Range[int, 1, 1000000] | None = None,
                            reason: app_commands.Range[str, 1, 500] | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await staff(self.bot, interaction):
            await interaction.followup.send("Нет доступа.", ephemeral=True)
            return
        if action:
            if not item or not item.strip() or not qty or not reason or not reason.strip():
                await interaction.followup.send("Укажите предмет, количество и причину.", ephemeral=True)
                return
            await self.bot.db.execute(
                "INSERT INTO warehouse_log(guild_id,user_id,item_name,qty,action,reason,created_at) VALUES(?,?,?,?,?,?,?)",
                (interaction.guild.id, interaction.user.id, item.strip(), qty, action.value, reason.strip(), now_iso()))
        rows = await self.bot.db.fetchall("SELECT * FROM warehouse_log WHERE guild_id=? ORDER BY id DESC LIMIT 10",
                                          (interaction.guild.id,))
        text = "\n".join(f"{r['action']} · {discord.utils.escape_markdown(r['item_name'])} × {r['qty']}" for r in rows)
        await interaction.followup.send(text or "Операций нет.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(FamilyRecords(bot))
