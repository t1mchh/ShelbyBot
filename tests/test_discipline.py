import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
from discipline import create_warning_thread, due_date, thread_name, warning_text


class DisciplineTests(unittest.IsolatedAsyncioTestCase):
    def test_format(self):
        member = SimpleNamespace(mention="<@1>", display_name="Игрок")
        issuer = SimpleNamespace(display_name="Глава")
        due = due_date(7, datetime(2026, 12, 1, 22, tzinfo=timezone.utc))
        self.assertEqual(due, "09.12.2026")
        text = warning_text(6, member, issuer, 2, "Причина", "10 караванов", 7, due, "")
        self.assertIn("2 / 3", text)
        self.assertIn("09.12.2026", text)
        self.assertLessEqual(len(thread_name(123, "x" * 200)), 100)

    async def test_forbidden(self):
        channel = MagicMock()
        channel.permissions_for.return_value.view_channel = False
        channel.overwrites_for.return_value = discord.PermissionOverwrite()
        channel.set_permissions = AsyncMock()
        response = SimpleNamespace(status=403, reason="Forbidden")
        channel.create_thread = AsyncMock(side_effect=discord.Forbidden(response, "missing permissions"))
        member = SimpleNamespace(display_name="Игрок", guild=SimpleNamespace(id=1, default_role=object()))
        self.assertIsNone(await create_warning_thread(channel, member, 6))
        self.assertFalse(channel.create_thread.call_args.kwargs["invitable"])
