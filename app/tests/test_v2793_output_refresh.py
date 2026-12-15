"""Regression cases for the v2.7.9.3 same-version output-name correction."""
from hashlib import sha256
from pathlib import Path
import pytest

from novel_translator.storage import Database, TRANSLATION_DB_NAME
from novel_translator.chunking import split_paragraphs, make_chunks
from novel_translator.rendering import render_snapshot, output_stem
from novel_translator.textio import atomic_write_owned_text
from novel_translator.result_names import result_name, translation_state, translation_sibling
from novel_translator.batch import discover_txt_files
from novel_translator import resume_work


def job(db, src, done=True):
    raw=src.read_bytes()
    pid=db.create_project(str(src),'zh','zh-ko',sha256(raw).hexdigest())
    chunks=make_chunks(split_paragraphs(raw.decode()),'zh',target_tokens=100,min_tokens=1,max_tokens=200)
    for c in chunks:
        db.upsert_chunk(pid,c.index,c.source_text)
        if done:
            db.set_chunk_status(pid,c.index,'COMPLETED',
                translation='\n\n'.join(f'<P{p.pid:06d}>\n번역 문단 {p.pid}.' for p in c.paragraphs))
    return pid,chunks


def finish(db,pid,chunks):
    for c in chunks:
        db.set_chunk_status(pid,c.index,'COMPLETED',
            translation='\n\n'.join(f'<P{p.pid:06d}>\n번역 문단 {p.pid}.' for p in c.paragraphs))


def save(db,pid,chunks,src,out):
    return render_snapshot(chunks,db.all_chunks(pid),src,out,out/'fallback',
                           job_db=db,job_id=pid)[0]


@pytest.fixture
def setup_book(tmp_path,monkeypatch):
    monkeypatch.setattr(resume_work,'DATA_DIR',tmp_path)
    src=tmp_path/'book.txt'
    src.write_text('原文第一段。\n\n原文第二段。',encoding='utf-8')
    out=tmp_path/'out'; out.mkdir()
    return Database(tmp_path/TRANSLATION_DB_NAME),src,out


def test_missing_complete_reuses_name_without_losing_translation(setup_book):
    db,src,out=setup_book
    a,ac=job(db,src); p=save(db,a,ac,src,out)
    before=db.translated_rows_for_project(a)[0]['translation']
    p.unlink()
    b,bc=job(db,src)
    assert save(db,b,bc,src,out)==p
    assert db.translated_rows_for_project(a)[0]['translation']==before
    assert db.output_can_replace(b,p) and not db.output_can_replace(a,p)


def test_existing_output_number_then_resume_keeps_family(setup_book):
    db,src,out=setup_book
    a,ac=job(db,src); p=save(db,a,ac,src,out)
    b,bc=job(db,src,False); q=save(db,b,bc,src,out)
    assert p.name=='book.ko.txt' and q.name=='book.ko (1).partial.txt'
    p.unlink()
    finish(db,b,bc)
    full=save(db,b,bc,src,out)
    assert full.name=='book.ko (1).txt' and not q.exists()
    assert q not in db.owned_output_paths(b)
    assert save(db,b,bc,src,out)==full


@pytest.mark.parametrize('protected,pending,done',[(True,False,True),(False,True,True),(False,False,False)])
def test_absent_foreign_path_is_reused_v2799(setup_book,protected,pending,done):
    # v2.7.9.9: no file of that name, so no number — whatever older job once wrote it.
    db,src,out=setup_book
    a,ac=job(db,src,done)
    p=save(db,a,ac,src,out)
    p.unlink()
    if protected:
        resume_work.mark('refinement',{'job_uid':db.project_by_id(a)['job_uid']})
    if pending:
        db.reserve_output(a,p,sha256(b'next').hexdigest())
    b,bc=job(db,src)
    q=save(db,b,bc,src,out)
    assert q.name=='book.ko.txt'
    if done and not protected and not pending:
        return
    # the older job, resumed later, never overwrites the new file: it takes the next name
    finish(db,a,ac)
    r=save(db,a,ac,src,out)
    assert r.name=='book.ko (1).txt' and q.exists() and q.read_bytes()!=b''


def test_missing_old_partial_record_and_moved_result(setup_book):
    db,src,out=setup_book
    a,ac=job(db,src,False)
    q=save(db,a,ac,src,out)
    finish(db,a,ac)
    p=save(db,a,ac,src,out)
    assert not q.exists() and q not in db.owned_output_paths(a)
    moved=out/'moved.txt';p.rename(moved); old=moved.read_bytes()
    b,bc=job(db,src)
    assert save(db,b,bc,src,out)==p and moved.read_bytes()==old


def test_legacy_uid_family_and_external_edits(setup_book):
    db,src,out=setup_book
    a,ac=job(db,src,False)
    uid=db.project_by_id(a)['job_uid'][:12]
    partial=out/f'book_{uid}.ko.partial.txt'
    raw=b'old partial';d=sha256(raw).hexdigest()
    db.reserve_output(a,partial,d);partial.write_bytes(raw);db.commit_output(a,partial,d)
    finish(db,a,ac)
    full=save(db,a,ac,src,out)
    assert full.name==f'book_{uid}.ko.txt' and not partial.exists()
    full.write_bytes(b'external edit')
    new=save(db,a,ac,src,out)
    assert new.name=='book.ko.txt' and full.read_bytes()==b'external edit'


def test_multiple_occupied_families_and_refined_file(setup_book):
    db,src,out=setup_book
    for name in ('book.ko.txt','book.ko (1).partial.txt','book.ko (2).refined.txt'):
        (out/name).write_bytes(b'external')
    a,ac=job(db,src)
    assert save(db,a,ac,src,out).name=='book.ko (3).txt'
    assert all((out/name).read_bytes()==b'external' for name in
        ('book.ko.txt','book.ko (1).partial.txt','book.ko (2).refined.txt'))


def test_late_arrival_does_not_get_overwritten(setup_book,monkeypatch):
    from novel_translator import rendering
    db,src,out=setup_book
    first=out/'book.ko.txt'
    def race(path,text,expected):
        if path==first:
            path.write_bytes(b'late external')
        return atomic_write_owned_text(path,text,expected)
    monkeypatch.setattr(rendering,'atomic_write_owned_text',race)
    a,ac=job(db,src)
    assert save(db,a,ac,src,out).name=='book.ko (1).txt'
    assert first.read_bytes()==b'late external' and first not in db.owned_output_paths(a)


def test_interrupted_publication_keeps_recognized_predecessor(setup_book):
    db,src,out=setup_book
    a,ac=job(db,src)
    p=out/'book.ko.txt'; old=b'previous published'; d=sha256(old).hexdigest()
    db.reserve_output(a,p,d);p.write_bytes(old)
    next_digest=sha256(b'next').hexdigest()
    assert db.reserve_output_family(a,(p,),p,next_digest)==d
    assert db.output_can_replace(a,p)
    with db.connect() as con:
        row=con.execute('SELECT committed_sha,pending_sha FROM job_outputs').fetchone()
        assert tuple(row)==(d,next_digest)


def test_unknown_directory_and_late_existing_edit(setup_book):
    db,src,out=setup_book
    (out/'book.ko.txt').mkdir()
    a,ac=job(db,src)
    p=save(db,a,ac,src,out)
    assert p.name=='book.ko (1).txt'
    old=p.read_bytes()
    p.write_bytes(b'edited elsewhere')
    with pytest.raises(FileExistsError):
        atomic_write_owned_text(p,'not allowed',sha256(old).hexdigest())
    assert p.read_bytes()==b'edited elsewhere'


def test_numbered_names_and_literal_title(tmp_path):
    from novel_translator.refinement_runtime import is_unfinished_result, unfinished_sibling
    from novel_translator.ui.refinement_run_dialog import refined_output_path, is_unfinished_translation
    for name in ('book.ko.txt','book.ko (1).txt','book.ko (1).partial.txt',
                 'book.ko (1).partial.refined.txt','book.ko (1).refined.txt',
                 'book_ab12cd34ef56.ko.txt','book.ko (2).pdf','book.ko (2).epub'):
        (tmp_path/name).write_bytes(b'x')
        assert result_name(name)
    (tmp_path/'book (1).txt').write_bytes(b'source')
    assert [p.name for p in discover_txt_files(tmp_path)]==['book (1).txt']
    assert output_stem(tmp_path/'book (1).txt')=='book (1)'
    assert output_stem(tmp_path/'book.ko (1).partial.txt')=='book'
    full=tmp_path/'book.ko (1).txt'; part=tmp_path/'book.ko (1).partial.txt'
    assert translation_state(full)=='' and translation_sibling(full,'.partial')==part
    assert is_unfinished_result(part) and is_unfinished_translation(part)
    assert unfinished_sibling(full)==part
    assert unfinished_sibling(tmp_path/'BOOK.KO (1).TXT').name=='BOOK.ko (1).partial.txt'
    assert unfinished_sibling(tmp_path/'책.KO.TXT').name=='책.ko.partial.txt'
    assert refined_output_path(full)==tmp_path/'book.ko (1).refined.txt'
    assert refined_output_path(part)==tmp_path/'book.ko (1).partial.refined.txt'


def test_reused_path_does_not_adopt_old_reference(setup_book):
    from novel_translator.refinement_links import record_translation, find_reference
    db,src,out=setup_book
    a,ac=job(db,src); p=save(db,a,ac,src,out); text=p.read_text(encoding='utf-8-sig')
    assert record_translation(p,text,[],{'A':'갑'},root=db.path.parent,job_uid=db.project_by_id(a)['job_uid'])
    assert find_reference(p,text,db.path.parent)['job_uid']==db.project_by_id(a)['job_uid']
    p.unlink()
    b,bc=job(db,src)
    assert save(db,b,bc,src,out)==p
    assert find_reference(p,text,db.path.parent) is None
    assert record_translation(p,text,[],{'B':'을'},root=db.path.parent,job_uid=db.project_by_id(b)['job_uid'])
    assert find_reference(p,text,db.path.parent)['job_uid']==db.project_by_id(b)['job_uid']


def test_old_missing_partial_row_from_released_build(setup_book):
    db,src,out=setup_book
    a,ac=job(db,src)
    partial=out/'book.ko.partial.txt'; raw=b'old saved partial'; digest=sha256(raw).hexdigest()
    db.reserve_output(a,partial,digest); partial.write_bytes(raw); db.commit_output(a,partial,digest)
    # Older releases removed the partial from disk but kept its ownership row.
    partial.unlink()
    b,bc=job(db,src)
    assert save(db,b,bc,src,out).name=='book.ko.txt'
    assert partial not in db.owned_output_paths(a)
    assert db.progress_counts(a)==(len(ac),len(ac))


def test_moved_old_reference_survives_reuse(setup_book):
    from novel_translator.refinement_links import record_translation, find_reference
    db,src,out=setup_book
    a,ac=job(db,src); p=save(db,a,ac,src,out); old=p.read_text(encoding='utf-8-sig')
    uid_a=db.project_by_id(a)['job_uid']
    assert record_translation(p,old,[],{'A':'갑'},root=db.path.parent,job_uid=uid_a)
    moved=out/'moved.txt'; p.rename(moved)
    b,bc=job(db,src)
    for c in bc:
        db.set_chunk_status(b,c.index,'COMPLETED',
            translation='\n\n'.join(f'<P{x.pid:06d}>\n새 번역 문단 {x.pid}.' for x in c.paragraphs))
    assert save(db,b,bc,src,out)==p
    new=p.read_text(encoding='utf-8-sig')
    assert new!=old
    uid_b=db.project_by_id(b)['job_uid']
    assert record_translation(p,new,[],{'B':'을'},root=db.path.parent,job_uid=uid_b)
    assert find_reference(moved,old,db.path.parent)['job_uid']==uid_a
    assert find_reference(p,new,db.path.parent)['job_uid']==uid_b
