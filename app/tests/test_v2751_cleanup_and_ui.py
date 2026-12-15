"""v2.7.51: 번역 기록(DB) 정리, 고급 설정 순서, [말투표 건너뛰기] 버튼, 간략 요약 줄바꿈,
작품 개요의 분위기 문단."""
import json
import os
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtWidgets import QApplication, QCheckBox, QPushButton

from novel_translator import translation_settings as settings
from novel_translator.storage import Database
from novel_translator import db_cleanup
from novel_translator.ui import main_window as ui, advanced_dialog as advanced


@pytest.fixture(scope='module')
def qt_app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def sandbox(tmp_path):
    cfg = tmp_path / 'config'; shutil.copytree(ui.CONFIG_DIR, cfg)
    with patch.object(ui, 'CONFIG_DIR', cfg), patch.object(settings, 'CONFIG_DIR', cfg), \
            patch.object(advanced, 'CONFIG_DIR', cfg), patch.object(ui, 'DATA_DIR', tmp_path / 'data'):
        yield tmp_path, cfg


class _C:
    def __init__(self, i, text):
        self.index, self.source_text = i, text


def _job(db, path, chunks, done, big=0):
    pid = db.create_project(str(path), 'zh', 'zh-ko', 'sha-' + str(path) + str(chunks), '')
    db.upsert_chunks(pid, [_C(i, f'{path} 원문 {i} ' + 'x' * big) for i in range(chunks)])
    for i in range(done):
        db.set_chunk_status(pid, i, 'COMPLETED', translation='번역 ' + 'y' * big)
    return pid


# ------------------------------------------------------------------ 간략 요약 줄바꿈
def test_the_summary_puts_each_sentence_on_its_own_line():
    from novel_translator.book_overview import sentence_lines, summary_block
    assert sentence_lines('무협 소설이다. 육침성이 강호에 나간다. 결말은 없다.') == '무협 소설이다.\n육침성이 강호에 나간다.\n결말은 없다.'
    # paragraphs stay apart by one empty line
    assert sentence_lines('첫 문장. 둘째 문장.\n\n둘째 문단이다. 끝.') == '첫 문장.\n둘째 문장.\n\n둘째 문단이다.\n끝.'
    # never inside quotes / brackets, never after a number, an initial or Mr., never at ……
    assert sentence_lines('그는 "그만해. 이제 됐어." 하고 말했다. 다음 날 떠났다!') == '그는 "그만해. 이제 됐어." 하고 말했다.\n다음 날 떠났다!'
    assert sentence_lines('「도망쳐!」 그가 외쳤다. 모두 달렸다.') == '「도망쳐!」 그가 외쳤다.\n모두 달렸다.'
    assert sentence_lines('괄호(예: 가. 나.) 안은 그대로다. 끝.') == '괄호(예: 가. 나.) 안은 그대로다.\n끝.'
    assert sentence_lines('J. K. 롤링 같다. 3.5세기다? 아니다.') == 'J. K. 롤링 같다.\n3.5세기다?\n아니다.'
    assert sentence_lines('그녀는…… 떠났다. Mr. Smith는 남는다.') == '그녀는…… 떠났다.\nMr. Smith는 남는다.'
    assert sentence_lines('마침표 없는 한 문장') == '마침표 없는 한 문장'
    # the result block: one sentence a line, the size lines right below without a gap between them
    block = summary_block('가는 소설이다. 나는 인물이다.\n\n인물 성별: 가(남)', '원문 정보 · 파일 크기 1KB\n번역 결과 · 파일 크기 2KB')
    assert block == '[작품 소개]\n가는 소설이다.\n나는 인물이다.\n\n원문 정보 · 파일 크기 1KB\n번역 결과 · 파일 크기 2KB\n[소개 끝]'   # v2.7.9.7: [작품 소개]


def test_the_saved_overview_and_the_request_are_not_reshaped():
    """Only the result file's block is shaped: what goes with a translation request is as before."""
    from novel_translator.book_overview import render_instruction
    text = '무협 소설이다. 육침성이 강호에 나간다.'
    assert text in render_instruction(text)


def test_the_overview_names_a_marked_mood_only_when_it_stands_out():
    from novel_translator.book_overview import build_prompts
    _system, user = build_prompts('원문', {'陆沉星': '육침성'}, 'zh')
    assert 'only when it stands out' in user and 'never a fixed list' in user
    assert 'do\n   not force one' in user or 'not force one' in user
    for word in ('comic', 'lyrical', 'horrifying', 'heavy', 'tragic'):
        assert word in user
    assert 'Do NOT tell the ending' in user and 'LAST paragraph' in user


# ------------------------------------------------------------------ 번역 기록 정리 (logic)
def test_the_plan_keeps_the_work_to_go_on_with_and_drops_the_rest(tmp_path):
    db_path = tmp_path / 'translations.db'; db = Database(db_path)
    books = tmp_path / 'books'; books.mkdir()
    folder = tmp_path / 'folder'; folder.mkdir()
    cont = books / '삼국지연의.txt'; done = books / 'done.txt'; left = books / 'left.txt'
    opened_done = books / 'open_done.txt'; opened_left = books / 'open_left.txt'
    f1, f2 = folder / 'a.txt', folder / 'b.txt'
    _job(db, cont, 10, 4)
    _job(db, done, 5, 5)
    old = _job(db, left, 8, 2); _job(db, left, 8, 3)          # two distinct generations of the same path
    _job(db, f1, 3, 3); _job(db, f2, 3, 1)                      # folder run: finished and not
    _job(db, opened_done, 2, 2); _job(db, opened_left, 2, 1)
    notes = {'translation': {'kind': 'single', 'path': str(cont)}}
    plan = db_cleanup.make_plan(db_path, notes, open_path=opened_left)
    keep = {Path(b.path).name for b in plan.keep}
    drop = {Path(b.path).name for b in plan.drop}
    assert keep == {'삼국지연의.txt', 'open_left.txt'}
    # an open book that is finished goes like any finished book
    assert drop == {'done.txt', 'left.txt', 'a.txt', 'b.txt', 'open_done.txt'}
    assert plan.drop_finished == 3 and plan.drop_stopped == 3       # done · a · open_done / left x2 · b
    assert len(plan.drop_ids) == 6
    assert old in plan.drop_ids
    kept_book = [b for b in plan.keep if b.name == '삼국지연의.txt'][0]
    assert kept_book.percent == 40 and not kept_book.finished

    # a folder run keeps every file of the folder (its finished files too: never translated again)
    notes = {'translation': {'kind': 'folder', 'root': str(folder), 'names': [str(f1), str(f2)]}}
    plan = db_cleanup.make_plan(db_path, notes)
    assert {Path(b.path).name for b in plan.keep} == {'a.txt', 'b.txt'} and plan.keep_folder == 'folder'
    notes = {'translation': {'kind': 'folder', 'root': str(folder)}}   # no list: by the folder itself
    assert {Path(b.path).name for b in db_cleanup.make_plan(db_path, notes).keep} == {'a.txt', 'b.txt'}

    # a refinement note keeps the translation it came from
    notes = {'refinement': {'kind': 'refine', 'path': str(tmp_path / 'x.ko.txt'), 'origin': str(done)}}
    assert {Path(b.path).name for b in db_cleanup.make_plan(db_path, notes).keep} == {'done.txt'}

    # nothing to go on with: everything goes
    assert db_cleanup.make_plan(db_path, {}).keep == []


def test_cleaning_removes_only_the_planned_records_and_always_shrinks(tmp_path):
    db_path = tmp_path / 'translations.db'; db = Database(db_path)
    keep_src = tmp_path / 'keep.txt'
    keep_id = _job(db, keep_src, 6, 3, big=2000)
    for n in range(12):
        _job(db, tmp_path / f'old{n}.txt', 20, 20 if n % 2 else 5, big=2000)
    db.replace_terms(keep_id, {'陆沉星': '육침성'})
    before = db_cleanup.db_size(db_path)
    plan = db_cleanup.make_plan(db_path, {'translation': {'kind': 'single', 'path': str(keep_src)}})
    assert len(plan.drop) == 12 and plan.drop_finished == 6 and plan.drop_stopped == 6
    b, a, shrunk = db_cleanup.run_plan(db_path, plan, tmp_path / 'logs')
    assert shrunk and a < before / 3 and b >= a
    db = Database(db_path)
    left = db.job_overview()
    assert [j['id'] for j in left] == [keep_id] and left[0]['done'] == 3 and left[0]['total'] == 6
    assert db.project_terms(keep_id) == {'陆沉星': '육침성'}          # the kept book's glossary stays
    with db.connect() as con:
        assert con.execute('SELECT COUNT(*) FROM chunks').fetchone()[0] == 6
    log = (tmp_path / 'logs' / 'db_cleanup.log').read_text(encoding='utf-8')
    assert '[번역 기록 정리] 기록 12권' in log and '→' in log
    # the kept job goes on exactly as before
    assert len(db.pending_chunks(keep_id)) == 3 and len(db.completed_translations(keep_id)) == 3


def test_the_close_time_cleanup_is_unchanged(tmp_path):
    """The automatic cleanup on closing keeps its own rule (90 days, shrink only when much is free)."""
    db = Database(tmp_path / 't.db')
    _job(db, tmp_path / 'a.txt', 3, 3)
    assert db.remove_old_projects(90) == (0, 0)
    assert db.compact() is False            # little free space: not shrunk without force


# ------------------------------------------------------------------ 번역 기록 정리 (window)
def test_the_window_is_short_and_says_only_the_db_is_cleaned(qt_app, tmp_path):
    from novel_translator.ui.db_cleanup_dialog import DbCleanupDialog
    db_path = tmp_path / 'translations.db'; db = Database(db_path)
    cont = tmp_path / '삼국지연의.txt'
    _job(db, cont, 10, 4, big=500); _job(db, tmp_path / 'd.txt', 4, 4, big=500); _job(db, tmp_path / 's.txt', 4, 1, big=500)
    d = DbCleanupDialog({'translation': {'kind': 'single', 'path': str(cont)}}, None, None, db_path=db_path)
    try:
        texts = [d.size_line.text(), d.main_line.text(), d.drop_line.text(), d.keep_line.text()]
        assert '번역 기록(DB)' in texts[0] and texts[1] == 'DB만 정리 · 번역된 TXT는 지우지 않음'
        assert texts[2] == '· 지울 기록 2권 (다 번역 1 · 중단 1)'
        assert texts[3] == '· 남길 기록 1권 : 삼국지연의.txt (40%, 이어서 번역)'
        names = {b.text() for b in d.findChildren(QPushButton)}
        assert names == {'정리', '닫기'}                              # nothing to choose, no list
        d.run_btn.click()
        assert d._busy and not d.close_btn.isEnabled()
        d.reject()                                                     # cannot leave while busy
        for _ in range(400):
            qt_app.processEvents()
            if not d._busy:
                break
            d._thread.wait(25)
        qt_app.processEvents()
        assert not d._busy and '줄었습니다' in d.result_text and '→' in d.result_text
        assert d.close_btn.isEnabled() and d.drop_line.text() == '· 지울 기록 없음'
    finally:
        if d._thread: d._thread.wait(5000)
        d.close()
    assert [Path(j['path']).name for j in Database(db_path).job_overview()] == ['삼국지연의.txt']


def test_the_window_with_nothing_to_keep_and_a_folder(qt_app, tmp_path):
    from novel_translator.ui.db_cleanup_dialog import DbCleanupDialog
    db_path = tmp_path / 'translations.db'; db = Database(db_path)
    folder = tmp_path / '무협'; folder.mkdir()
    _job(db, folder / 'a.txt', 2, 2); _job(db, folder / 'b.txt', 2, 0)
    d = DbCleanupDialog({}, None, None, db_path=db_path)
    assert d.keep_line.text() == '· 남길 기록 없음'; d.close()
    d = DbCleanupDialog({'translation': {'kind': 'folder', 'root': str(folder)}}, None, None, db_path=db_path)
    assert d.keep_line.text() == '· 남길 기록 2권 : 무협 폴더 (일괄 번역, 이어서 번역)'
    assert d.drop_line.text() == '· 지울 기록 없음'; d.close()
    d = DbCleanupDialog({}, None, None, db_path=tmp_path / 'none.db')
    assert not d.run_btn.isEnabled(); d.close()


# ------------------------------------------------------------------ 고급 설정
def test_the_advanced_settings_follow_the_order_of_a_job(qt_app, sandbox):
    dlg = advanced.AdvancedSettingsDialog()
    try:
        boxes = [w.text() for w in dlg.findChildren(QCheckBox)]
        order = [dlg.book_overview, dlg.auto_refine, dlg.prevent_sleep, dlg.confirm_shutdown]
        lay = dlg.layout()
        idx = [lay.indexOf(w) for w in order]
        assert idx == sorted(idx) and -1 not in idx, idx
        assert dlg.db_cleanup_btn.text() == '번역 기록 정리'
        tip = dlg.db_cleanup_btn.toolTip()
        assert '번역된 TXT 파일' in tip and '이전 작업을 열까요?' in tip
        # the button sits on the left of 저장 / 취소
        dlg.show(); qt_app.processEvents()
        from PySide6.QtWidgets import QDialogButtonBox
        box = dlg.findChild(QDialogButtonBox)
        assert dlg.db_cleanup_btn.mapTo(dlg, dlg.db_cleanup_btn.rect().topLeft()).x() < box.mapTo(dlg, box.rect().topLeft()).x()
        assert len(boxes) == 4
    finally:
        dlg.close()


def test_the_cleanup_waits_while_a_job_is_alive(qt_app, sandbox):
    root, _ = sandbox
    w = ui.MainWindow()
    try:
        shown = []
        with patch.object(w, '_job_busy', return_value=True), \
                patch.object(ui.QMessageBox, 'information', lambda *a, **k: shown.append(a[2])):
            w.open_db_cleanup()
        assert shown and '끝나거나 중지된 뒤' in shown[0]
        shown.clear(); w._refining = True
        with patch.object(ui.QMessageBox, 'information', lambda *a, **k: shown.append(a[2])):
            w.open_db_cleanup()
        assert shown
    finally:
        w._refining = False; w.close()


# ------------------------------------------------------------------ [말투표 건너뛰기]
def test_the_moving_bar_keeps_its_size_while_the_speech_table_is_made(qt_app, sandbox):
    """At a normal window width the long caption used to squeeze the bar to a sliver."""
    w = ui.MainWindow()
    try:
        w.resize(1100, w.height()); w.show(); qt_app.processEvents()
        widths = {}
        for cap in ('용어 검출 중…', ui.SPEECH_SKIP_CAPTION, '말투표 검출 중…', '개요 만드는 중…'):
            w._set_analysis_busy(True, cap, 'x'); qt_app.processEvents(); qt_app.processEvents()
            widths[cap] = w.busy_bar.width()
            w._set_analysis_busy(False); qt_app.processEvents()
        base = widths['용어 검출 중…']
        assert ui.SPEECH_SKIP_CAPTION == '말투표 건너뛰기'
        for cap, width in widths.items():
            assert width >= base - 30, widths
        assert w.start.toolTip() == ''
    finally:
        w.close()
