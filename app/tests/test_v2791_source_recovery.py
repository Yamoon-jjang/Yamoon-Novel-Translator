from hashlib import sha256
from pathlib import Path
from novel_translator.storage import Database, TRANSLATION_DB_NAME
from novel_translator.job_recovery import inspect_single, recover_source


def test_changed_or_deleted_source_recovers_exact_selected_job(tmp_path):
    raw = "原文\r\n".encode()
    path = tmp_path / 'book.txt'
    path.write_bytes(raw)
    db = Database(tmp_path/TRANSLATION_DB_NAME)
    digest = sha256(raw).hexdigest()
    a = db.get_or_create_project(str(path),'zh','zh-ko',digest,'fp')
    db.store_source_snapshot(a,raw)
    uid = db.project_by_id(a)['job_uid']
    entry = {'kind':'single','path':str(path),'job_uid':uid,'source_sha':digest,'profile':'zh-ko'}
    assert inspect_single(tmp_path,entry)[2] == {}
    path.write_bytes(b'other novel')
    verdict, chosen, info = inspect_single(tmp_path,entry)
    assert verdict == 'ask' and info['recover_source'] and info['source_changed']
    recovered = recover_source(tmp_path,chosen)
    assert recovered.read_bytes() == raw
    assert path.read_bytes() == b'other novel'
    assert db.project_by_uid(uid)['original_source_path'] == str(path)
    assert db.project_by_uid(uid)['source_path'] == str(recovered)
    assert inspect_single(tmp_path,entry)[1]['path'] == str(recovered)
    recovered.unlink()
    assert inspect_single(tmp_path,entry)[2]['recover_source']
    assert recover_source(tmp_path,entry).read_bytes() == raw


def test_removed_uid_does_not_choose_another_copy(tmp_path):
    raw=b'same original'
    digest=sha256(raw).hexdigest()
    db=Database(tmp_path/TRANSLATION_DB_NAME)
    a=tmp_path/'a.txt'
    b=tmp_path/'b.txt'
    a.write_bytes(raw)
    b.write_bytes(raw)
    first=db.get_or_create_project(str(a),'zh','zh-ko',digest)
    other=db.get_or_create_project(str(b),'zh','zh-ko',digest)
    db.store_source_snapshot(first,raw)
    db.store_source_snapshot(other,raw)
    entry={'kind':'single','path':str(a),'job_uid':db.project_by_id(first)['job_uid'],
           'source_sha':digest,'profile':'zh-ko'}
    db.remove_projects([first])
    assert inspect_single(tmp_path,entry)[0] == 'drop'
    assert db.read_source_snapshot(other)==raw
