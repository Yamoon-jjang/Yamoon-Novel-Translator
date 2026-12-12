"""Single-file resume recovery by durable job UID, never by matching another book."""
from __future__ import annotations

import os
from pathlib import Path

from .storage import Database, TRANSLATION_DB_NAME


def bound_job(root: Path, entry: dict):
    uid = str(entry.get('job_uid') or '')
    db_path = Path(root) / TRANSLATION_DB_NAME
    if not uid or not db_path.is_file():
        return None, None
    db = Database(db_path)
    row = db.project_by_uid(uid)
    if row is None or row['source_sha256'] != entry.get('source_sha') or row['profile_id'] != entry.get('profile'):
        return db, None
    return db, row


def inspect_single(root: Path, entry: dict):
    """None = legacy/no-bound-note handling; otherwise a resume_work.inspect verdict."""
    uid = str(entry.get('job_uid') or '')
    expected = str(entry.get('source_sha') or '')
    if not uid and not expected:
        return None
    db, row = bound_job(root, entry)
    if uid and row is None:
        return 'drop', entry, '저장된 작업 ID를 찾을 수 없습니다. 다른 작업으로 대신 이어 번역하지 않습니다.'
    chosen = dict(entry)
    if row is not None:
        chosen['path'] = row['source_path']
    path = Path(str(chosen['path']))
    exists = path.is_file()
    # PDF/EPUB source identity is the extracted text; the main window checks
    # the loaded bytes after opening. TXT can be verified directly here.
    if exists and path.suffix.casefold() in ('.pdf', '.epub'):
        return 'ask', chosen, {}
    try:
        matches = exists and Database.file_digest(path) == expected
    except OSError:
        return 'defer', chosen, '원문을 읽지 못했습니다. 이전 작업 기록을 보존합니다.'
    if matches:
        return 'ask', chosen, {}
    if row is not None and db.source_snapshot_available(int(row['id'])):
        return 'ask', chosen, {'recover_source': True, 'source_changed': bool(exists)}
    return 'drop', chosen, '이전 원문이 변경되었거나 없어졌으며 복구할 원본 스냅샷이 없습니다. 번역 기록은 보존됩니다.'


def recover_source(root: Path, entry: dict) -> Path:
    """Recover bytes under a job-specific directory, never replace the original.
    TXT bytes are exact; PDF/EPUB recover the saved extracted translation text as TXT.
    """
    db, row = bound_job(root, entry)
    if row is None:
        raise ValueError('저장된 작업 ID가 일치하지 않습니다.')
    latest = db.latest_project_for_source(row['source_sha256'], row['source_language'], row['profile_id'], source_path=row['source_path'])
    if latest is None or latest['job_uid'] != row['job_uid']:
        raise ValueError('다른 작업 세대가 현재 경로에 연결되어 있습니다. 이전 기록은 보존합니다.')
    raw = db.read_source_snapshot(int(row['id']))
    if raw is None:
        raise ValueError('복구할 원본 데이터가 없습니다.')
    folder = Path(root) / 'recovered_sources' / row['job_uid']
    folder.mkdir(parents=True, exist_ok=True)
    original = Path(row['original_source_path'] or row['source_path'])
    name = original.stem[:100] or 'source'
    suffix = '.txt' if original.suffix.casefold() in ('.pdf','.epub') else original.suffix or '.txt'
    for i in range(100):
        target = folder / (name + (f'_{i}' if i else '') + suffix)
        try:
            if target.exists():
                if target.is_file() and Database.file_digest(target) == row['source_sha256']:
                    db.relocate_project(row['job_uid'], target)
                    return target
                continue
            with target.open('xb') as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            db.relocate_project(row['job_uid'], target)
            return target
        except FileExistsError:
            continue
    raise FileExistsError('안전한 원본 복구 파일명을 만들 수 없습니다.')
