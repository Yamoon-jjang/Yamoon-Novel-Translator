from hashlib import sha256
import sqlite3
from pathlib import Path

import pytest

from novel_translator.db_generation import prepare_database
from novel_translator.storage import Database, TRANSLATION_DB_NAME, LEGACY_DB_NAME
from novel_translator.workspace import WorkspaceStore


def test_upgrade_decline_does_not_touch_old_records(tmp_path):
    old = tmp_path / LEGACY_DB_NAME
    with sqlite3.connect(old) as con:
        con.execute('CREATE TABLE old_records(value TEXT)')
        con.execute("INSERT INTO old_records VALUES('old translation')")
    before = old.read_bytes()
    assert not prepare_database(tmp_path, lambda: False)
    assert not (tmp_path / TRANSLATION_DB_NAME).exists()
    assert old.read_bytes() == before
    assert prepare_database(tmp_path, lambda: True)
    assert old.read_bytes() == before
    assert Database(tmp_path / TRANSLATION_DB_NAME).job_overview() == []
    assert prepare_database(tmp_path, lambda: pytest.fail('must not ask twice'))


def test_workspace_copies_are_independent(tmp_path):
    digest = sha256(b'same source').hexdigest()
    a = WorkspaceStore.key('single', tmp_path/'one.txt', 'zh-ko', digest)
    b = WorkspaceStore.key('single', tmp_path/'two.txt', 'zh-ko', digest)
    assert a != b
    assert a == WorkspaceStore.key('single', tmp_path/'one.txt', 'zh-ko', digest)


def test_output_ownership_and_interrupted_write(tmp_path):
    db = Database(tmp_path / TRANSLATION_DB_NAME)
    raw = b'source'
    digest = sha256(raw).hexdigest()
    a = db.get_or_create_project(str(tmp_path/'a.txt'),'zh','zh-ko',digest)
    b = db.get_or_create_project(str(tmp_path/'b.txt'),'zh','zh-ko',digest)
    out = tmp_path/'book.ko.partial.txt'
    out.write_bytes(b'old external result')
    assert not db.output_can_replace(a,out)
    out.unlink()
    first = sha256(b'first').hexdigest()
    db.reserve_output(a,out,first)
    out.write_bytes(b'first')
    assert db.output_can_replace(a,out)
    assert not db.output_can_replace(b,out)
    db.commit_output(a,out,first)
    second = sha256(b'second').hexdigest()
    db.reserve_output(a,out,second)
    assert db.output_can_replace(a,out)
    out.write_bytes(b'second')
    assert db.output_can_replace(a,out)
    db.commit_output(a,out,second)
    out.write_bytes(b'edited elsewhere')
    assert not db.output_can_replace(a,out)
    assert not db.output_can_replace(b,out)
    db.remove_projects([a])
    assert out.read_bytes() == b'edited elsewhere'
    assert not db.output_can_replace(b,out)


def test_cleanup_keeps_exact_refinement_generation(tmp_path):
    from novel_translator.db_cleanup import make_plan
    db = Database(tmp_path / TRANSLATION_DB_NAME)
    path = str(tmp_path / 'book.txt')
    digest = sha256(b'source').hexdigest()
    old = db.create_project(path, 'zh', 'zh-ko', digest)
    new = db.create_project(path, 'zh', 'zh-ko', digest)
    for pid in (old, new):
        db.upsert_chunk(pid, 0, 'source')
        db.set_chunk_status(pid, 0, 'COMPLETED', translation='번역')
    uid = db.project_by_id(old)['job_uid']
    plan = make_plan(db.path, {'refinement': {'kind': 'refine', 'origin': path, 'job_uid': uid}})
    assert [b.ids for b in plan.keep] == [[old]]
    assert plan.drop_ids == [new]


def test_folder_bindings_preserve_exact_paths_and_revisions(tmp_path, monkeypatch):
    from novel_translator import resume_work
    monkeypatch.setattr(resume_work, 'DATA_DIR', tmp_path)
    a, b = tmp_path/'a.txt', tmp_path/'b.txt'
    resume_work.mark('translation', {'kind':'folder','root':str(tmp_path)})
    resume_work.bind_folder_job(tmp_path, a, 'sha-a', 'job-a')
    resume_work.bind_folder_job(tmp_path, b, 'sha-b', 'job-b')
    note = resume_work.get('translation')
    assert resume_work.folder_binding(note, a, 'sha-a') == 'job-a'
    assert resume_work.folder_binding(note, b, 'sha-b') == 'job-b'
    assert resume_work.folder_binding(note, a, 'changed') == ''
    assert resume_work.folder_binding(note, tmp_path/'copy.txt', 'sha-a') == ''
    assert resume_work.protected_job_uids({'translation':note, 'refinement':{'job_uid':'job-c'}}) == {'job-a','job-b','job-c'}


def test_preview_generation_rename_preserves_records(tmp_path):
    from novel_translator.resume_work import FILE_NAME
    preview = tmp_path / 'translations_v2791.db'
    db = Database(preview)
    raw = b'original'
    digest = sha256(raw).hexdigest()
    pid = db.create_project('book.txt', 'zh', 'zh-ko', digest)
    db.store_source_snapshot(pid, raw)
    uid = db.project_by_id(pid)['job_uid']
    old_note = tmp_path / 'unfinished_work_v2791.json'
    old_note.write_text('{}', encoding='utf-8')
    assert prepare_database(tmp_path, lambda: pytest.fail('preview is not legacy'))
    assert not preview.exists() and not old_note.exists()
    assert (tmp_path / FILE_NAME).read_text(encoding='utf-8') == '{}'
    migrated = Database(tmp_path / TRANSLATION_DB_NAME)
    assert migrated.project_by_uid(uid)['id'] == pid
    assert migrated.read_source_snapshot(pid) == raw
    assert prepare_database(tmp_path, lambda: pytest.fail('must not ask twice'))
