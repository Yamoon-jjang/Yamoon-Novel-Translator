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


def _adopt_preview_generation(root: Path, target: Path) -> bool:
    """Rename the test generation once, under the application instance lock."""
    source = root / 'translations_v2791.db'
    note = root / 'unfinished_work_v2791.json'
    from .resume_work import FILE_NAME
    new_note = root / FILE_NAME
    suffixes = ('-wal', '-shm', '-journal')
    if not source.exists():
        if any(Path(str(source)+x).exists() for x in suffixes):
            raise RuntimeError('시험판 DB 본체가 없습니다. 보조 파일을 보존합니다.')
        return False
    if any(Path(str(target)+x).exists() for x in suffixes):
        raise FileExistsError('새 DB 보조 파일이 이미 존재합니다.')
    if note.exists() and new_note.exists():
        raise FileExistsError('미완료 기록 두 개가 존재합니다. 덮어쓰지 않습니다.')
    con = sqlite3.connect(source, timeout=30)
    try:
        if con.execute('PRAGMA user_version').fetchone()[0] != DATA_VERSION:
            raise RuntimeError('시험판 DB 스키마 불일치')
        if con.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
            raise RuntimeError('시험판 DB 무결성 검사 실패')
        if con.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0] != 0:
            raise RuntimeError('시험판 DB 사용 중')
        if str(con.execute('PRAGMA journal_mode=DELETE').fetchone()[0]).lower() != 'delete':
            raise RuntimeError('시험판 DB 저널 정리 실패')
    finally:
        con.close()
    if any(Path(str(source)+x).exists() for x in suffixes):
        raise RuntimeError('시험판 DB 보조 파일이 남아 있습니다.')
    # Note first: interruption between renames is retryable on the next launch.
    if note.exists():
        note.rename(new_note)
    source.rename(target)
    return True


def prepare_database(root: Path, approve) -> bool:
    root = Path(root)
    target = root / TRANSLATION_DB_NAME
    if target.exists():
        # Do not replace or reset a damaged or unreadable existing new DB.
        # Normal DB recovery remains the application's responsibility.
        return True
    if _adopt_preview_generation(root, target):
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
