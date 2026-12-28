"""Rate-limited Discord delivery for application error logs."""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
import traceback
from collections import OrderedDict

import discord

log = logging.getLogger("shelby.log_delivery")


class DiscordErrorHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self.queue: asyncio.Queue[tuple[str, str, int | None]] = asyncio.Queue(maxsize=100)
        self.channels: dict[int, int] = {}
        self.seen: OrderedDict[str, float] = OrderedDict()
        self.loop: asyncio.AbstractEventLoop | None = None

    def emit(self, record: logging.LogRecord) -> None:
        if not record.name.startswith(("shelby.", "discord.")) or record.name.startswith("shelby.log_delivery"):
            return
        try:
            detail = "".join(traceback.format_exception(*record.exc_info)) if record.exc_info else ""
            message = f"{record.getMessage()}\n{detail}"
            token = os.getenv("DISCORD_TOKEN")
            if token:
                message = message.replace(token, "[скрыто]")
            message = re.sub(r"[\w-]{20,}\.[\w-]{6,}\.[\w-]{20,}", "[скрыто]", message)
            if self.loop and not self.loop.is_closed():
                self.loop.call_soon_threadsafe(
                    self._enqueue, record.name, message[:3500], getattr(record, "guild_id", None)
                )
        except Exception:
            self.handleError(record)

    def _enqueue(self, name: str, message: str, guild_id: int | None) -> None:
        key = f"{guild_id}:{name}:{message}"
        now = time.monotonic()
        if now - self.seen.get(key, -1000) < 120:
            return
        if self.queue.full():
            return
        self.seen[key] = now
        self.seen.move_to_end(key)
        while len(self.seen) > 500:
            self.seen.popitem(last=False)
        self.queue.put_nowait((name, message, guild_id))

    async def deliver(self, bot: discord.Client) -> None:
        while True:
            name, message, guild_id = await self.queue.get()
            try:
                # Logs can contain cross-server context. Keep them on the local
                # host when multiple guilds are connected.
                if guild_id is None and len(bot.guilds) == 1:
                    guild_id = bot.guilds[0].id
                channel_id = self.channels.get(guild_id) if guild_id else None
                channel = bot.get_channel(channel_id) if channel_id else None
                if isinstance(channel, discord.TextChannel):
                    await channel.send(
                        embed=discord.Embed(title=f"Ошибка · {name}"[:256],
                                            description=discord.utils.escape_markdown(message)[:4000],
                                            color=discord.Colour.red()),
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
            except discord.HTTPException:
                log.warning("Could not deliver error log to Discord")
            finally:
                self.queue.task_done()


async def ensure_admin_channels(guild: discord.Guild, db) -> discord.TextChannel | None:
    """Reuse configured channels, creating private ones only when absent."""
    me = guild.me
    if not me:
        return None
    category_id = await db.get_setting(guild.id, "admin_category_id")
    error_id = await db.get_setting(guild.id, "error_log_channel_id")
    existing = guild.get_channel(error_id) if error_id else None
    mod_id = await db.get_setting(guild.id, "mod_log_channel_id")
    if isinstance(existing, discord.TextChannel) and mod_id and isinstance(guild.get_channel(mod_id), discord.TextChannel):
        return existing
    if not me.guild_permissions.manage_channels:
        log.warning("Manage Channels permission required in guild %s", guild.id)
        return None
    category = guild.get_channel(category_id) if category_id else None
    if not isinstance(category, discord.CategoryChannel):
        category = discord.utils.get(guild.categories, name="⚙️・Администрация Shelby")
        # Do not reuse a same-named public category for private diagnostics.
        if category and category.permissions_for(guild.default_role).view_channel:
            category = None
        if category:
            await db.set_setting(guild.id, "admin_category_id", category.id)
    staff_id = await db.get_setting(guild.id, "staff_role_id")
    staff = guild.get_role(staff_id) if staff_id else None
    if not isinstance(category, discord.CategoryChannel):
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True),
        }
        if staff and not staff.is_default():
            overwrites[staff] = discord.PermissionOverwrite(view_channel=True, read_message_history=True)
        category = await guild.create_category("⚙️・Администрация Shelby", overwrites=overwrites,
                                               reason="Служебная категория Shelby")
        await db.set_setting(guild.id, "admin_category_id", category.id)
    error_id = await db.get_setting(guild.id, "error_log_channel_id")
    errors = guild.get_channel(error_id) if error_id else None
    if not isinstance(errors, discord.TextChannel):
        errors = discord.utils.get(category.text_channels, name="ошибки-бота")
        if errors is None:
            errors = await guild.create_text_channel("ошибки-бота", category=category,
                                                     overwrites=category.overwrites, reason="Журнал ошибок Shelby")
        await db.set_setting(guild.id, "error_log_channel_id", errors.id)
    mod_id = await db.get_setting(guild.id, "mod_log_channel_id")
    if not mod_id or not isinstance(guild.get_channel(mod_id), discord.TextChannel):
        audit = discord.utils.get(category.text_channels, name="журнал-модерации")
        if audit is None:
            audit = await guild.create_text_channel("журнал-модерации", category=category,
                                                    overwrites=category.overwrites, reason="Журнал Shelby")
        await db.set_setting(guild.id, "mod_log_channel_id", audit.id)
    return errors
