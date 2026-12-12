"""Prepare a new, versioned translation database without touching old records.

Called after the process's single-instance lock, before MainWindow or any DB reader.
The legacy SQLite file and WAL remain in their original location for the old app.
No old projects, ownership records or automatic resume pointers are imported.
"""
from __future__ import annotations

import os
import sqlite3
import uuid
from pathlib import Path

from .storage import Database, DATA_VERSION, TRANSLATION_DB_NAME, LEGACY_DB_NAME


def prepare_database(root: Path, approve) -> bool:
    root = Path(root)
    target = root / TRANSLATION_DB_NAME
    if target.exists():
        # Do not replace or reset a damaged or unreadable existing new DB.
        # Normal DB recovery remains the application's responsibility.
        return True
    legacy = root / LEGACY_DB_NAME
    if (legacy.exists() or Path(str(legacy)+'-wal').exists()) and not approve():
        return False
    root.mkdir(parents=True, exist_ok=True)
    temp = root / (TRANSLATION_DB_NAME+'.creating_'+uuid.uuid4().hex)
    try:
        db = Database(temp)
        con = sqlite3.connect(temp)
        try:
            if con.execute('PRAGMA user_version').fetchone()[0] != DATA_VERSION:
                raise RuntimeError('new database schema version is invalid')
            if con.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                raise RuntimeError('new database integrity check failed')
            if con.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0] != 0:
                raise RuntimeError('new database checkpoint is busy')
            if str(con.execute('PRAGMA journal_mode=DELETE').fetchone()[0]).lower() != 'delete':
                raise RuntimeError('new database journal could not be finalized')
        finally:
            con.close()
        if target.exists():
            raise FileExistsError(str(target))
        os.replace(temp, target)
        return True
    finally:
        for candidate in (temp, Path(str(temp)+'-wal'), Path(str(temp)+'-shm'), Path(str(temp)+'-journal')):
            try:
                candidate.unlink(missing_ok=True)
            except OSError:
                pass
