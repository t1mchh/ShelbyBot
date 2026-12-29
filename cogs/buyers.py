"""Publish the latest subscription prices in a readable, editable card."""
from __future__ import annotations

import asyncio
import logging
import re
import weakref
from dataclasses import dataclass, field

import discord
from discord import app_commands
from discord.ext import commands

from utils import COLOR_GOLD, shelby_embed, offer_channel_setup

log = logging.getLogger("shelby.buyers")
_locks: weakref.WeakValueDictionary[int, asyncio.Lock] = weakref.WeakValueDictionary()
_HEADING = re.compile(r"Скупщик\s+(?:сырья\s*№\s*([123])|продуктов)", re.I)
_PRICE = re.compile(r"^\s*[-–•*]\s*(.+?)\s*:\s*\$\s*(\d[\d\s]*)")
_DATE = re.compile(r"\b(?:\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{4}-\d{2}-\d{2})(?:\s*[,|—-]?\s*\d{1,2}:\d{2}(?::\d{2})?)?|\b\d{1,2}:\d{2}(?::\d{2})?\b")
_MESSAGE_LINK = re.compile(r"https?://(?:(?:canary|ptb)\.)?discord(?:app)?\.com/channels/(\d+)/(\d+)/(\d+)")
_GROUPS = (
    ("Руда и ценное", ("руд", "медь", "желез", "золот", "сереб", "алмаз", "угол", "камень", "титан", "уран", "платин")),
    ("Топливо", ("топлив", "бензин", "дизел", "керосин", "нефт")),
    ("Рыба и охота", ("рыб", "лосос", "тунц", "карп", "щук", "окун", "форел", "мяс", "шкур", "олень", "кролик")),
)


@dataclass
class Prices:
    raw: dict[int, dict[str, int]] = field(default_factory=dict)
    products: dict[str, int] = field(default_factory=dict)


def message_text(message: discord.Message) -> str:
    return "\n".join([message.content] + [
        part for embed in message.embeds for part in
        [embed.title or "", embed.description or "", *[
            f"{item.name}\n{item.value}" for item in embed.fields
        ]]
    ])


def parse_prices(text: str) -> Prices | None:
    if "изменение цен у скупщиков" not in text.casefold():
        return None
    result = Prices()
    section: int | None = None
    seen_sections: set[int] = set()
    for line in text.splitlines():
        clean = line.replace("**", "").replace("`", "").strip()
        heading = _HEADING.search(clean)
        if heading:
            section = int(heading.group(1)) if heading.group(1) else 0
            if section in seen_sections:
                return None
            seen_sections.add(section)
            if section:
                result.raw.setdefault(section, {})
            continue
        match = _PRICE.match(clean)
        if match and section is not None:
            name = match.group(1).strip()
            price = int(re.sub(r"\s", "", match.group(2)))
            items = result.raw[section] if section else result.products
            if name in items:
                return None
            items[name] = price
        elif section is not None and "$" in clean:
            return None
    if set(result.raw) != {1, 2, 3} or not all(result.raw.values()) or not result.products:
        return None
    return result


def category(name: str) -> str:
    lowered = name.casefold()
    for title, fragments in _GROUPS:
        if any(fragment in lowered for fragment in fragments):
            return title
    return "Прочее"


def render_prices(prices: Prices, full: bool) -> str:
    best: dict[str, tuple[int, int]] = {}
    for number, items in sorted(prices.raw.items()):
        for name, price in items.items():
            if name not in best or price > best[name][0]:
                best[name] = (price, number)
    groups: dict[str, list[str]] = {name: [] for name, _ in _GROUPS}
    groups.update({"Продукты": [], "Прочее": []})
    for name, (price, number) in sorted(best.items()):
        line = f"• {discord.utils.escape_markdown(name)} — **${price:,}** → **№{number}**"
        if full:
            values = [f"№{n}: ${items[name]:,}" for n, items in sorted(prices.raw.items()) if name in items]
            line += " · " + " / ".join(values)
        groups[category(name)].append(line)
    for name, price in sorted(prices.products.items()):
        groups["Продукты"].append(f"• {discord.utils.escape_markdown(name)} — **${price:,}**")
    return "\n\n".join(f"**{title}**\n" + "\n".join(lines) for title, lines in groups.items() if lines)


class BuyersCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="buyers_setup", description="Настроить публикацию цен скупщиков")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.choices(mode=[
        app_commands.Choice(name="Лучшие цены", value="best"),
        app_commands.Choice(name="Лучшие и все 3 скупщика", value="full"),
    ])
    async def buyers_setup(
        self, interaction: discord.Interaction, source_channel: discord.TextChannel,
        target_channel: discord.TextChannel, mode: app_commands.Choice[str],
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        assert interaction.guild is not None
        if source_channel.id == target_channel.id:
            await interaction.followup.send("Исходный и целевой каналы должны различаться.", ephemeral=True)
            return
        guild_id = interaction.guild.id
        async with self._lock(guild_id):
            settings = await self.bot.db.get_all_settings(guild_id)  # type: ignore[attr-defined]
            if settings.get("buyers_target_channel_id") != target_channel.id:
                await self.bot.db.set_setting(guild_id, "buyers_last_message_id", 0)  # type: ignore[attr-defined]
            for key, value in (
                ("buyers_source_channel_id", source_channel.id),
                ("buyers_target_channel_id", target_channel.id),
                ("buyers_full_mode", int(mode.value == "full")),
            ):
                await self.bot.db.set_setting(guild_id, key, value)  # type: ignore[attr-defined]
        await interaction.followup.send(
            f"Источник {source_channel.mention}, публикация {target_channel.mention}. Режим {mode.name}.",
            ephemeral=True,
        )

    @staticmethod
    def _lock(guild_id: int) -> asyncio.Lock:
        lock = _locks.get(guild_id)
        if lock is None:
            lock = asyncio.Lock()
            _locks[guild_id] = lock
        return lock

    @app_commands.command(name="buyers_refresh", description="Повторно обработать пропущенный анонс скупщиков")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(link="Ссылка на сообщение, если нужно выбрать вручную")
    async def buyers_refresh(self, interaction: discord.Interaction, link: str | None = None) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        if not guild:
            return
        settings = await self.bot.db.get_all_settings(guild.id)  # type: ignore[attr-defined]
        source_id = settings.get("buyers_source_channel_id")
        if not source_id or not isinstance(guild.get_channel(source_id), discord.TextChannel):
            await offer_channel_setup(interaction, "buyers_source_channel_id", "анонсы-скупщиков", staff_only=True)
            return
        target_id = settings.get("buyers_target_channel_id")
        if not target_id or not isinstance(guild.get_channel(target_id), discord.TextChannel):
            await offer_channel_setup(interaction, "buyers_target_channel_id", "цены-скупщиков", staff_only=False)
            return
        match = _MESSAGE_LINK.fullmatch(link.strip().rstrip("/")) if link else None
        if link and (not match or int(match[1]) != guild.id):
            await interaction.followup.send("Укажите ссылку на сообщение этого сервера.", ephemeral=True)
            return
        if match and int(match[2]) != source_id:
            await interaction.followup.send("Сообщение должно быть в настроенном канале источника.", ephemeral=True)
            return
        channel = guild.get_channel(source_id)
        if not isinstance(channel, discord.TextChannel):
            await interaction.followup.send("Канал источника недоступен.", ephemeral=True)
            return
        try:
            if match:
                message = await channel.fetch_message(int(match[3]))
            else:
                message = None
                async for candidate in channel.history(limit=100):
                    if parse_prices(message_text(candidate)):
                        message = candidate
                        break
                if message is None:
                    await interaction.followup.send("В последних 100 сообщениях анонс не найден. Укажите ссылку.", ephemeral=True)
                    return
            result = await self.publish(message)
        except discord.HTTPException:
            log.exception("Manual buyers refresh failed in guild %s", guild.id)
            await interaction.followup.send("Не удалось прочитать или опубликовать сообщение. Проверьте права бота.", ephemeral=True)
            return
        await interaction.followup.send(
            "Карточка цен обновлена." if result else "В сообщении не найден корректный анонс цен.",
            ephemeral=True,
        )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        await self.publish(message)

    async def publish(self, message: discord.Message) -> bool:
        if not message.guild:
            return False
        # Subscription webhooks are intentionally accepted.
        text = message_text(message)
        async with self._lock(message.guild.id):
            settings = await self.bot.db.get_all_settings(message.guild.id)  # type: ignore[attr-defined]
            if message.channel.id != settings.get("buyers_source_channel_id"):
                return False
            prices = parse_prices(text)
            if prices is None:
                if "изменение цен у скупщиков" in text.casefold():
                    log.error("Malformed buyers announcement in guild %s: %r", message.guild.id,
                              text[:500], extra={"guild_id": message.guild.id})
                return False
            target = message.guild.get_channel(settings.get("buyers_target_channel_id", 0))
            if not isinstance(target, discord.TextChannel):
                log.warning("Buyers target missing for guild %s", message.guild.id)
                return False
            title = next((line.strip(" *`#")[:180] for line in text.splitlines()
                          if "изменение цен у скупщиков" in line.casefold()), "Изменение цен у скупщиков")
            dates = [match.group(0) for match in _DATE.finditer(text)]
            if dates:
                title = "Изменение цен у скупщиков"
                date_label = " · ".join(dates[:2])
            else:
                date_label = discord.utils.format_dt(message.created_at, "f")
            body = render_prices(prices, bool(settings.get("buyers_full_mode")))
            body = f"{date_label}\n\n{body}"
            if len(body) > 4000:
                log.warning("Buyers price card exceeds Discord description limit in guild %s", message.guild.id)
                body = body[:3950].rsplit("\n", 1)[0] + "\n…"
            embed = shelby_embed(title, body, color=COLOR_GOLD)
            last_id = settings.get("buyers_last_message_id", 0)
            try:
                if last_id:
                    try:
                        previous = target.get_partial_message(last_id)
                        await previous.edit(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                        return True
                    except discord.NotFound:
                        pass
                sent = await target.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                await self.bot.db.set_setting(message.guild.id, "buyers_last_message_id", sent.id)  # type: ignore[attr-defined]
                return True
            except discord.HTTPException:
                log.exception("Could not publish buyers prices in guild %s", message.guild.id)
                raise


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(BuyersCog(bot))
