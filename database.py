"""SQLite persistence and forward-compatible schema migration."""
from __future__ import annotations

import asyncio
from pathlib import Path

import aiosqlite

from utils import now_iso


class Database:
    def __init__(self, path: str):
        self.path = path
        self.connection: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    async def open(self, schema_path: str) -> None:
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.connection = await aiosqlite.connect(self.path, isolation_level=None, timeout=15)
        self.connection.row_factory = aiosqlite.Row
        await self.connection.execute("PRAGMA foreign_keys=ON")
        await self.connection.execute("PRAGMA journal_mode=WAL")
        await self.connection.execute("PRAGMA busy_timeout=15000")
        await self._migrate_applications()
        with open(schema_path, "r", encoding="utf-8") as schema_file:
            await self.connection.executescript(schema_file.read())
        await self._migrate_report_status()
        await self._migrate_warning_threads()
        await self._migrate_text_settings()
        await self.connection.commit()

    async def _migrate_warning_threads(self) -> None:
        assert self.connection is not None
        async with self.connection.execute("PRAGMA table_info(warnings)") as cursor:
            columns = {row["name"] for row in await cursor.fetchall()}
        for name, kind in (("workoff_condition", "TEXT"), ("workoff_due_at", "TEXT"),
                           ("thread_id", "INTEGER"), ("thread_message_id", "INTEGER")):
            if name not in columns:
                await self.connection.execute(f"ALTER TABLE warnings ADD COLUMN {name} {kind}")

    async def _migrate_text_settings(self) -> None:
        """Move legacy reminder templates without losing customized text."""
        assert self.connection is not None
        await self.connection.execute(
            """INSERT OR IGNORE INTO guild_text_settings(guild_id,key,value)
               SELECT guild_id,key,CAST(value AS TEXT) FROM guild_settings
               WHERE key IN ('reminder_title_tpl','reminder_body_tpl')"""
        )
        await self.connection.execute(
            "DELETE FROM guild_settings WHERE key IN ('reminder_title_tpl','reminder_body_tpl')"
        )

    async def _migrate_applications(self) -> None:
        """Preserve legacy channel applications as an archive before creating the new table."""
        assert self.connection is not None
        async with self.connection.execute("PRAGMA table_info(applications)") as cursor:
            columns = {row["name"] for row in await cursor.fetchall()}
        if not columns or "rp_name" in columns:
            return
        await self.connection.execute("BEGIN IMMEDIATE")
        try:
            await self.connection.execute("ALTER TABLE applications RENAME TO applications_legacy")
            await self.connection.execute("DROP INDEX IF EXISTS uq_open_application_per_user")
            await self.connection.commit()
        except Exception:
            await self.connection.rollback()
            raise

    async def create_role_application(
        self, guild_id: int, user_id: int, rp_name: str, static_id: str, rank_num: int,
    ) -> int | None:
        assert self.connection is not None
        try:
            async with self._write_lock, self.connection.execute(
                "INSERT INTO applications(guild_id,user_id,rp_name,static_id,rank_num,status,created_at) "
                "VALUES(?,?,?,?,?,'pending',?)",
                (guild_id, user_id, rp_name, static_id, rank_num, now_iso()),
            ) as cursor:
                return cursor.lastrowid
        except aiosqlite.IntegrityError:
            return None

    async def claim_application_review(self, application_id: int, guild_id: int, reviewer_id: int) -> bool:
        assert self.connection is not None
        return await self.execute_changed(
            "UPDATE applications SET review_claim_id=? WHERE id=? AND guild_id=? "
            "AND status='pending' AND review_claim_id IS NULL",
            (reviewer_id, application_id, guild_id),
        ) == 1

    async def finish_application_review(
        self, application_id: int, guild_id: int, reviewer_id: int, status: str, reason: str | None = None,
    ) -> None:
        await self.execute(
            "UPDATE applications SET status=?,reviewer_id=?,rejection_reason=?,review_claim_id=NULL "
            "WHERE id=? AND guild_id=? AND status='pending' AND review_claim_id=?",
            (status, reviewer_id, reason, application_id, guild_id, reviewer_id),
        )

    async def release_application_review(self, application_id: int, guild_id: int, reviewer_id: int) -> None:
        await self.execute(
            "UPDATE applications SET review_claim_id=NULL WHERE id=? AND guild_id=? AND review_claim_id=?",
            (application_id, guild_id, reviewer_id),
        )

    async def _migrate_report_status(self) -> None:
        """Expand old open/paid CHECK constraints without losing report rows."""
        assert self.connection is not None
        async with self.connection.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='reports'") as cursor:
            row = await cursor.fetchone()
        sql = row["sql"].lower() if row else ""
        async with self.connection.execute("PRAGMA table_info(reports)") as cursor:
            columns = {column["name"] for column in await cursor.fetchall()}
        if not row or ("'rejected'" in sql and "'approved'" in sql and {"reviewed_by", "reviewed_at"} <= columns):
            return
        await self.connection.execute("BEGIN IMMEDIATE")
        try:
            await self._rebuild_reports()
            await self.connection.commit()
        except BaseException:
            await self.connection.rollback()
            raise

    async def _rebuild_reports(self) -> None:
        assert self.connection is not None
        await self.connection.execute("DROP INDEX IF EXISTS idx_reports_status")
        await self.connection.execute("ALTER TABLE reports RENAME TO reports_legacy")
        await self.connection.execute("""CREATE TABLE reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL,
            author_id INTEGER NOT NULL, nickname TEXT NOT NULL, work TEXT NOT NULL,
            details TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, message_id INTEGER,
            status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','approved','rejected','paid')),
            paid_by INTEGER, paid_at TEXT, reviewed_by INTEGER, reviewed_at TEXT
        )""")
        await self.connection.execute("""INSERT INTO reports
            (id,guild_id,author_id,nickname,work,details,created_at,message_id,status,paid_by,paid_at,reviewed_by,reviewed_at)
            SELECT id,guild_id,author_id,nickname,work,details,created_at,message_id,status,paid_by,paid_at,NULL,NULL
            FROM reports_legacy""")
        await self.connection.execute("DROP TABLE reports_legacy")
        await self.connection.execute("CREATE INDEX idx_reports_status ON reports(status)")

    async def close(self) -> None:
        if self.connection is not None:
            await self.connection.close()
            self.connection = None

    async def execute(self, query: str, params: tuple = ()) -> int:
        assert self.connection is not None
        async with self._write_lock:
            async with self.connection.execute(query, params) as cursor:
                return cursor.lastrowid or 0

    async def execute_changed(self, query: str, params: tuple = ()) -> int:
        assert self.connection is not None
        async with self._write_lock:
            async with self.connection.execute(query, params) as cursor:
                return cursor.rowcount

    async def execute_many(self, query: str, params: list[tuple]) -> None:
        assert self.connection is not None
        async with self._write_lock:
            async with self.connection.executemany(query, params):
                pass

    async def replace_channel_id(self, guild_id: int, old_id: int, new_id: int) -> None:
        """Move channel references together, without changing role IDs or other guilds."""
        assert self.connection is not None
        keys = ("sbor_channel_id", "reports_channel_id", "apply_channel_id", "apply_review_channel_id",
                "mod_log_channel_id", "welcome_channel_id", "voice_trigger_channel_id",
                "reminder_channel_id", "buyers_source_channel_id", "buyers_target_channel_id",
                "weekly_channel_id", "error_log_channel_id")
        async with self._write_lock:
            await self.connection.execute("BEGIN IMMEDIATE")
            try:
                placeholders = ",".join("?" for _ in keys)
                await self.connection.execute(
                    f"UPDATE guild_settings SET value=? WHERE guild_id=? AND value=? AND key IN ({placeholders})",
                    (new_id, guild_id, old_id, *keys),
                )
                await self.connection.execute(
                    "UPDATE reminder_cards SET channel_id=? WHERE guild_id=? AND channel_id=?",
                    (new_id, guild_id, old_id),
                )
                await self.connection.execute(
                    "UPDATE sbor_events SET channel_id=? WHERE guild_id=? AND channel_id=?",
                    (new_id, guild_id, old_id),
                )
                # The cloned channel has no previous buyers card.
                await self.connection.execute(
                    "UPDATE guild_settings SET value=0 WHERE guild_id=? AND key='buyers_last_message_id' "
                    "AND EXISTS (SELECT 1 FROM guild_settings WHERE guild_id=? AND key='buyers_target_channel_id' AND value=?)",
                    (guild_id, guild_id, new_id),
                )
                await self.connection.commit()
            except BaseException:
                await self.connection.rollback()
                raise

    async def fetchone(self, query: str, params: tuple = ()) -> aiosqlite.Row | None:
        assert self.connection is not None
        async with self.connection.execute(query, params) as cursor:
            return await cursor.fetchone()

    async def fetchall(self, query: str, params: tuple = ()) -> list[aiosqlite.Row]:
        assert self.connection is not None
        async with self.connection.execute(query, params) as cursor:
            return list(await cursor.fetchall())

    async def clear_warnings(self, guild_id: int, user_id: int) -> int:
        """Atomically clear one member's warnings and return the removed count."""
        assert self.connection is not None
        return await self.execute_changed(
            "DELETE FROM warnings WHERE guild_id=? AND user_id=?",
            (guild_id, user_id),
        )

    async def get_setting(self, guild_id: int, key: str) -> int | None:
        row = await self.fetchone("SELECT value FROM guild_settings WHERE guild_id=? AND key=?", (guild_id, key))
        return int(row["value"]) if row else None

    async def set_setting(self, guild_id: int, key: str, value: int) -> None:
        await self.execute(
            "INSERT INTO guild_settings(guild_id,key,value) VALUES(?,?,?) "
            "ON CONFLICT(guild_id,key) DO UPDATE SET value=excluded.value",
            (guild_id, key, value),
        )

    async def get_all_settings(self, guild_id: int) -> dict[str, int]:
        rows = await self.fetchall("SELECT key,value FROM guild_settings WHERE guild_id=?", (guild_id,))
        return {str(row["key"]): int(row["value"]) for row in rows}

    async def get_text_setting(self, guild_id: int, key: str) -> str | None:
        row = await self.fetchone("SELECT value FROM guild_text_settings WHERE guild_id=? AND key=?", (guild_id, key))
        return str(row["value"]) if row else None

    async def set_text_setting(self, guild_id: int, key: str, value: str) -> None:
        await self.execute(
            "INSERT INTO guild_text_settings(guild_id,key,value) VALUES(?,?,?) "
            "ON CONFLICT(guild_id,key) DO UPDATE SET value=excluded.value",
            (guild_id, key, value),
        )

    async def set_sbor_response(self, event_id: int, user_id: int, response: str) -> None:
        await self.execute("""INSERT INTO sbor_responses(event_id,user_id,response,updated_at)
            VALUES(?,?,?,?) ON CONFLICT(event_id,user_id)
            DO UPDATE SET response=excluded.response,updated_at=excluded.updated_at""",
            (event_id, user_id, response, now_iso()))

    async def resolve_report(self, report_id: int, status: str, staff_id: int) -> bool:
        """Atomically transition one open report; concurrent clicks cannot win twice."""
        reviewed_at = now_iso()
        return await self.execute_changed(
            """UPDATE reports SET status=?,reviewed_by=?,reviewed_at=?,
            paid_by=CASE WHEN ?='paid' THEN ? ELSE paid_by END,
            paid_at=CASE WHEN ?='paid' THEN ? ELSE paid_at END
            WHERE id=? AND status='open'""",
            (status, staff_id, reviewed_at, status, staff_id, status, reviewed_at, report_id),
        ) == 1

    async def claim_application(self, guild_id: int, user_id: int) -> int | None:
        raise RuntimeError("Legacy channel applications are no longer supported")

    async def finish_application(self, application_id: int, thread_id: int | None, status: str) -> None:
        await self.execute("UPDATE applications SET thread_id=?,status=? WHERE id=?", (thread_id, status, application_id))
