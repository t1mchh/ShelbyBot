"""Shelby Family Discord bot entry point."""
from __future__ import annotations

import logging
import os

import discord

from bot import ShelbyBot


def build_bot() -> ShelbyBot:
    intents = discord.Intents.none()
    intents.guilds = True
    intents.members = True
    intents.message_content = True
    intents.voice_states = True
    return ShelbyBot(intents=intents)


def main() -> None:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        logging.getLogger("shelby").error("DISCORD_TOKEN is not set. Add it to the hosting environment variables.")
        raise SystemExit(1)
    build_bot().run(token)


if __name__ == "__main__":
    main()
