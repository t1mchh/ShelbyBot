"""Text and nickname moderation with conservative Russian word boundaries."""
from __future__ import annotations

import logging
import re
import unicodedata

import discord
from discord.ext import commands

from utils import shelby_embed

log = logging.getLogger("shelby.automod")
FOLD = str.maketrans({
    "а": "a", "е": "e", "ё": "e", "о": "o", "р": "p", "с": "c", "у": "y",
    "х": "x", "і": "i", "ї": "i", "ј": "j", "к": "k", "м": "m", "т": "t",
    "в": "b", "н": "h", "г": "r", "д": "d", "0": "o", "1": "i", "3": "e",
    "4": "a", "5": "s", "6": "g", "@": "a", "$": "s",
})
ZERO_WIDTH = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
NON_WORD = re.compile(r"[^a-zа-яё]+", re.I)

# The changed patterns deliberately require a curse-specific vowel/consonant
# sequence and word boundary; ordinary words such as худеть/художник are safe.
_RU_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ху(?:е|я|и|ю)(?:в|с|т|л|н|м|р|п|б|к|г|д|ж|з|ц|ч|ш|щ)[а-я]*", re.I),
    re.compile(r"оху[еия][а-я]*", re.I),
    re.compile(r"наху[йя][а-я]*", re.I),
    re.compile(r"поху[йю][а-я]*", re.I),
    re.compile(r"(?:^|[^а-я])(?:на|за|по|ах|ох|у|о)бл(?:ят|яд)(?:ь|и|ей|ями|ов)?(?:$|[^а-я])", re.I),
    re.compile(r"(?:^|[^а-я])бл(?:ят|яд)(?:ь|и|ей|ями|ов)?(?:$|[^а-я])", re.I),
)

SLURS = (
    "nigger", "nigga", "naga", "niga", "ниггер", "нигга", "нига", "нага",
    "пидор", "пидорас", "педик", "гомик", "faggot", "хохол", "хач", "жид",
    "москаль", "ватник", "сионист", "куколд", "конча", "даун", "аутист",
    "дебил", "retard", "virgin", "девственник", "simp", "симп", "incel",
    "инцел", "cunt", "пизда", "вагина",
)
TAG_ONLY = ("белый", "натурал", "гетеросексуал")


def _term_pattern(term: str) -> re.Pattern[str]:
    folded = unicodedata.normalize("NFKC", term).casefold().translate(FOLD)
    body = r"[^a-zа-яё]*".join(re.escape(char) for char in folded)
    return re.compile(r"(?<![a-zа-яё])" + body + r"(?![a-zа-яё])", re.I)


SLUR_PATTERNS = tuple(_term_pattern(term) for term in SLURS)
TAG_PATTERNS = tuple(_term_pattern(term) for term in TAG_ONLY)
BIRD_CONTEXT = re.compile(r"(?:куриц\w*|курятник\w*|птиц\w*|птич\w*|птичник\w*|яиц\w*|ферм\w*|курятин\w*|насест\w*|клюв\w*|гребн\w*)", re.I)
HIJAB_NEGATIVE = re.compile(r"(?:ненавиж\w*|мерзк\w*|урод\w*|грязн\w*|туп\w*|позор\w*|сним\w*|запрет\w*|убир\w*|оскорб\w*)", re.I)
PETUKH_PATTERN = _term_pattern("петух")


def normalize(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).casefold().translate(FOLD)
    normalized = ZERO_WIDTH.sub("", normalized)
    normalized = NON_WORD.sub(" ", normalized)
    return re.sub(r"(.)\1{2,}", r"\1\1", normalized)


def find_violation(text: str) -> str | None:
    normalized = normalize(text)
    if any(pattern.search(normalized) for pattern in SLUR_PATTERNS):
        return "оскорбительная лексика"
    # Match the requested curse patterns only on normalized text and insist on
    # word boundaries, avoiding arbitrary substrings inside common vocabulary.
    ru_text = unicodedata.normalize("NFKC", text).casefold()
    if any(pattern.search(ru_text) for pattern in _RU_PATTERNS):
        return "нецензурная лексика"
    compact = "".join(char for char in normalized if char.isalpha())
    if PETUKH_PATTERN.search(normalized) and not BIRD_CONTEXT.search(text):
        return "оскорбительное употребление слова о птице"
    folded_hijab = "".join(char for char in normalize("хиджаб") if char.isalpha())
    if folded_hijab in compact and HIJAB_NEGATIVE.search(text):
        return "оскорбительное высказывание о религиозной одежде"
    return None


def has_forbidden_tag(text: str) -> bool:
    normalized = normalize(text)
    return any(pattern.search(normalized) for pattern in TAG_PATTERNS)


class AutomodCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        await self._check_message(message)

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        if before.content != after.content:
            await self._check_message(after)

    async def _check_message(self, message: discord.Message) -> None:
        if not message.guild or message.author.bot or not message.content:
            return
        reason = find_violation(message.content)
        if not reason:
            return
        try:
            await message.delete()
        except discord.NotFound:
            return
        except discord.Forbidden:
            log.warning("Missing Manage Messages in channel %s", message.channel.id)
        except discord.HTTPException:
            log.exception("Could not remove violating message")
            return
        try:
            await message.channel.send(
                f"{message.author.mention}, сообщение удалено за нарушение правил общения.",
                delete_after=8,
                allowed_mentions=discord.AllowedMentions(users=[message.author], roles=False, everyone=False),
            )
        except discord.HTTPException:
            log.warning("Could not send moderation notice in channel %s", message.channel.id)
        await self._log(message, reason)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        if before.nick == after.nick or not after.nick:
            return
        if not has_forbidden_tag(after.nick):
            return
        try:
            await after.edit(nick=None, reason="Запрещённое обозначение в серверном никнейме")
        except (discord.Forbidden, discord.HTTPException):
            log.exception("Could not reset restricted nickname for member %s", after.id)

    async def _log(self, message: discord.Message, reason: str) -> None:
        channel_id = await self.bot.db.get_setting(message.guild.id, "mod_log_channel_id") if message.guild else None
        if not channel_id:
            log.warning("Moderation log is not configured; automod event by %s", message.author.id)
            return
        channel = self.bot.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            log.warning("Moderation log channel %s is missing", channel_id)
            return
        embed = shelby_embed("Автомодерация", color=discord.Colour.dark_red())
        embed.add_field(name="Участник", value=f"{message.author.mention} (`{message.author.id}`)", inline=False)
        embed.add_field(name="Канал", value=message.channel.mention, inline=True)
        embed.add_field(name="Причина", value=reason, inline=True)
        embed.add_field(name="Сообщение", value=discord.utils.escape_markdown(message.content[:900]), inline=False)
        try:
            await channel.send(embed=embed)
        except discord.HTTPException:
            log.exception("Could not write moderation log")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AutomodCog(bot))
