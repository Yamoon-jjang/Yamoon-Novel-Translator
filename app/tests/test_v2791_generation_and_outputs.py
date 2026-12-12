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
