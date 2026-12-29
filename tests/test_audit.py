from __future__ import annotations

import asyncio
import logging
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from cogs.activity import activity_rows, voice_channel_eligible, voice_eligible
from cogs.buyers import parse_prices
from database import Database
from service_logs import DiscordErrorHandler


class AuditTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.temp.name) / "test.sqlite3"))
        await self.db.open(str(Path(__file__).resolve().parents[1] / "schema.sql"))

    async def asyncTearDown(self):
        await self.db.close()
        self.temp.cleanup()

    def test_voice_mute(self):
        flags = dict(self_deaf=False, deaf=False, self_mute=False, mute=False, suppress=False)
        member = SimpleNamespace(bot=False, voice=SimpleNamespace(**flags))
        self.assertTrue(voice_eligible(member))
        for flag in flags:
            setattr(member.voice, flag, True)
            self.assertFalse(voice_eligible(member), flag)
            setattr(member.voice, flag, False)

    def test_private_voice(self):
        guild = SimpleNamespace(afk_channel=SimpleNamespace(id=9), default_role=object())
        channel = SimpleNamespace(id=1, user_limit=0, overwrites_for=lambda _: SimpleNamespace(connect=None))
        self.assertTrue(voice_channel_eligible(channel, guild, {1}))
        channel.user_limit = 5
        self.assertFalse(voice_channel_eligible(channel, guild, {1}))
        channel.user_limit = 0
        channel.overwrites_for = lambda _: SimpleNamespace(connect=False)
        self.assertFalse(voice_channel_eligible(channel, guild, {1}))
        channel.id = 9
        self.assertFalse(voice_channel_eligible(channel, guild, set()))

    async def test_report_points_only_after_approval(self):
        for uid, status in enumerate(("open", "approved", "rejected", "paid"), 1):
            await self.db.execute(
                "INSERT INTO reports(guild_id,author_id,nickname,work,created_at,status,reviewed_at) VALUES(1,?,'n','w','2026',?,'2026')",
                (uid, status),
            )
        rows = await activity_rows(self.db, 1, "2025", "2027")
        self.assertEqual({r["user_id"] for r in rows}, {2, 4})

    async def test_channel_migration(self):
        for key in ("weekly_channel_id", "reminder_channel_id", "buyers_target_channel_id", "staff_role_id"):
            await self.db.set_setting(1, key, 123)
        await self.db.set_setting(2, "weekly_channel_id", 123)
        await self.db.replace_channel_id(1, 123, 456)
        settings = await self.db.get_all_settings(1)
        self.assertEqual(settings["weekly_channel_id"], 456)
        self.assertEqual(settings["reminder_channel_id"], 456)
        self.assertEqual(settings["buyers_target_channel_id"], 456)
        self.assertEqual(settings["staff_role_id"], 123)
        self.assertEqual(await self.db.get_setting(2, "weekly_channel_id"), 123)

    def test_broken_buyers(self):
        text = "Изменение цен у скупщиков\nСкупщик сырья №1\n- Медь: $53\nСкупщик продуктов\n- Капуста: $666"
        self.assertIsNone(parse_prices(text))
        complete = text.replace("Скупщик продуктов", "Скупщик сырья №2\n- Медь: $60\nСкупщик сырья №3\n- Медь: $55\nСкупщик продуктов")
        self.assertIsNotNone(parse_prices(complete))

    async def test_concurrent_updates(self):
        await asyncio.gather(*(self.db.set_setting(1, f"key{i}", i) for i in range(50)))
        self.assertEqual(len(await self.db.get_all_settings(1)), 50)

    async def test_error_log_routes_guild_id(self):
        handler = DiscordErrorHandler()
        handler.loop = asyncio.get_running_loop()
        record = logging.LogRecord("shelby.buyers", logging.ERROR, __file__, 1,
                                   "Malformed buyers announcement", (), None)
        record.guild_id = 123
        handler.handle(record)
        await asyncio.sleep(0)
        name, message, guild_id = handler.queue.get_nowait()
        self.assertEqual((name, guild_id), ("shelby.buyers", 123))
        self.assertIn("Malformed buyers", message)


if __name__ == "__main__":
    unittest.main()
