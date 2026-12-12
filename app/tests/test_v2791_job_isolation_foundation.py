"""v2.7.9.1 development: independent paths/generations and bounded source storage."""
from hashlib import sha256
from types import SimpleNamespace

import pytest
from novel_translator.storage import Database


def test_same_bytes_different_paths_are_independent(tmp_path):
    db = Database(tmp_path / "record.db")
    raw = "同じ原文".encode()
    digest = sha256(raw).hexdigest()
    a, b = str(tmp_path / "complete.txt"), str(tmp_path / "test.txt")
    first = db.get_or_create_project(a, "ja", "ja-ko", digest, "fp", "settings")
    db.upsert_chunks(first, [SimpleNamespace(index=0, source_text="同じ原文")])
    db.set_chunk_status(first, 0, "COMPLETED", translation="이전 번역")
    db.replace_terms(first, {"原文": "이전 원문"})
    second = db.get_or_create_project(b, "ja", "ja-ko", digest, "fp", "settings")
    assert first != second
    assert db.find_project(a, "ja", "ja-ko", digest, "fp")["id"] == first
    assert db.find_project(b, "ja", "ja-ko", digest, "fp")["id"] == second
    assert db.latest_terms_for_source(digest, "ja-ko", source_path=b) == {}
    assert not db.has_progress_for_source(digest, "ja-ko", source_path=b)
    assert db.best_project_for_source(digest, "ja", "ja-ko", source_path=b) is None
    assert not db.translated_rows_for_project(second)
    assert db.translated_rows_for_project(first)[0]["translation"] == "이전 번역"
    assert db.find_project(a, "ja", "ja-ko", digest, "fp")["source_path"] == a


def test_fresh_generation_does_not_adopt_older_larger_job(tmp_path):
    db = Database(tmp_path / "record.db")
    path = str(tmp_path / "book.txt")
    digest = sha256(b"source").hexdigest()
    old = db.get_or_create_project(path, "zh", "zh-ko", digest, "fp", "settings")
    db.upsert_chunks(old, [SimpleNamespace(index=0, source_text="source")])
    db.set_chunk_status(old, 0, "COMPLETED", translation="old")
    new = db.get_or_create_project(path, "zh", "zh-ko", digest, "fp", "settings", fresh=True)
    assert new != old
    assert db.find_project(path, "zh", "zh-ko", digest, "fp")["id"] == new
    assert db.best_project_for_source(digest, "zh", "zh-ko", source_path=path) is None
    assert db.progress_counts(old) == (1, 1)
    assert db.progress_counts(new) == (0, 0)


def test_original_snapshot_shared_and_gc(tmp_path):
    db = Database(tmp_path / "record.db")
    raw = ("\ufeff원문\r\n繁體中文\n" * 1000).encode("utf-8")
    digest = sha256(raw).hexdigest()
    a = db.get_or_create_project(str(tmp_path / "a.txt"), "zh", "zh-ko", digest)
    b = db.get_or_create_project(str(tmp_path / "b.txt"), "zh", "zh-ko", digest)
    for _ in range(5):
        db.store_source_snapshot(a, raw)
        db.store_source_snapshot(b, raw)
    with db.connect() as con:
        row = con.execute("SELECT COUNT(*), SUM(length(compressed)) FROM source_snapshots").fetchone()
        assert row[0] == 1
        assert row[1] < len(raw)
    assert db.read_source_snapshot(a) == raw
    assert db.read_source_snapshot(b) == raw
    with pytest.raises(ValueError):
        db.store_source_snapshot(a, b"other source")
    db.remove_projects([a])
    assert db.read_source_snapshot(b) == raw
    db.remove_projects([b])
    with db.connect() as con:
        assert con.execute("SELECT COUNT(*) FROM source_snapshots").fetchone()[0] == 0


def test_same_path_changed_bytes_are_new_revision(tmp_path):
    db = Database(tmp_path / "record.db")
    path = str(tmp_path / "book.txt")
    a = db.get_or_create_project(path, "zh", "zh-ko", sha256(b"old").hexdigest(), "fp")
    b = db.get_or_create_project(path, "zh", "zh-ko", sha256(b"new").hexdigest(), "fp")
    assert a != b
    assert db.find_project(path, "zh", "zh-ko", sha256(b"new").hexdigest(), "fp")["id"] == b
