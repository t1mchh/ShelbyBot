"""Consistent SQLite snapshots and retention."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone, timedelta
from pathlib import Path

MSK = timezone(timedelta(hours=3))


def create_backup(path: Path, directory: Path, now: datetime | None = None) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now(MSK)).astimezone(MSK).strftime("%Y-%m-%d-%H%M")
    target = directory / f"shelby-{stamp}.sqlite3"
    temporary = directory / f".shelby-{stamp}.tmp"
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)) as source:
            with closing(sqlite3.connect(temporary)) as destination:
                source.backup(destination)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    for old in sorted(directory.glob("shelby-????-??-??-????.sqlite3"), reverse=True)[14:]:
        old.unlink()
    return target
