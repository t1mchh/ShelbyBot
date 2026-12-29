import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from backups import create_backup, MSK
from cogs.family_records import review_workoff, notify_record
from database import Database


class RecordsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = Database(str(self.root / "db.sqlite3"))
        await self.db.open(str(Path(__file__).resolve().parents[1] / "schema.sql"))

    async def asyncTearDown(self):
        await self.db.close()
        self.tmp.cleanup()

    async def test_backup_rotation(self):
        await self.db.set_setting(1, "test", 42)
        start = datetime(2026, 1, 1, tzinfo=MSK)
        for i in range(16):
            target = create_backup(Path(self.db.path), self.root / "backups", start + timedelta(days=i))
        self.assertEqual(len(list(target.parent.glob("*.sqlite3"))), 14)
        with closing(sqlite3.connect(target)) as copy:
            self.assertEqual(copy.execute("SELECT value FROM guild_settings WHERE key='test'").fetchone()[0], 42)

    async def test_workoff_review(self):
        warning = await self.db.execute(
            "INSERT INTO warnings(guild_id,user_id,moderator_id,reason,created_at) VALUES(1,2,3,'r','now')")
        for approved in (False, True):
            request = await self.db.execute(
                "INSERT INTO workoff_requests(guild_id,user_id,description,proof_url,created_at,warning_id) VALUES(1,2,'d','url','now',?)",
                (warning,))
            self.assertIsNotNone(await review_workoff(self.db, 1, request, 3, approved, None))
        self.assertIsNone(await self.db.fetchone("SELECT id FROM warnings WHERE id=?", (warning,)))
        request = await self.db.execute(
            "INSERT INTO workoff_requests(guild_id,user_id,description,proof_url,created_at,warning_id) VALUES(1,2,'d','url','now',?)",
            (warning,))
        self.assertIsNone(await review_workoff(self.db, 1, request, 3, True, None))

    async def test_name_and_balance(self):
        await self.db.execute("INSERT INTO member_name_history(guild_id,user_id,old_name,new_name,changed_at) VALUES(1,2,'a','b','now')")
        await self.db.execute("INSERT INTO treasury_log(guild_id,user_id,amount,type,reason,created_at) VALUES(1,2,100,'income','r','now')")
        await self.db.execute("INSERT INTO treasury_log(guild_id,user_id,amount,type,reason,created_at) VALUES(1,2,30,'expense','r','now')")
        row = await self.db.fetchone("SELECT SUM(CASE type WHEN 'income' THEN amount ELSE -amount END) AS balance FROM treasury_log WHERE guild_id=1")
        self.assertEqual(row["balance"], 70)
        self.assertEqual((await self.db.fetchone("SELECT new_name FROM member_name_history WHERE user_id=2"))[0], "b")
