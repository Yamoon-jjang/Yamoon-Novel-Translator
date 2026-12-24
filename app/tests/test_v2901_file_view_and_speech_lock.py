"""v2.9.0.1: 인물 말투 is locked the same way in every run, and 원문 · 번역 결과 show one file.

* While a job runs the 말투 boxes are locked for a single file and for every folder file,
  half-done and finished ones included, and stay locked when the rows are sorted.
* 번역 결과 holds the file being translated only; a file opened from 작업 목록 is shown with its
  own saved result, and the live translation is never mixed into it.
"""
from __future__ import annotations

import pytest
from PySide6.QtWidgets import QAbstractItemView

from test_alpha17 import _wait, qt_app, sandbox  # noqa: F401 (pytest fixtures)
from test_v258_folder_terms_speech import world, book, _new_window, _open_folder, _run, _saved_chunks, _no_double_translation  # noqa: F401

NAMES = {'1.txt': ['林雨', '苏晴'], '2.txt': ['赵敏', '陈屿'], '3.txt': ['周芸', '韩冬']}


def _books(world):
    d = world.root / 'books'; d.mkdir()
    for (n, names), tag in zip(NAMES.items(), 'ABC'):
        (d / n).write_text(book(names, tag, n=60), encoding='utf-8')
    return d


def _boxes(w):
    return [w.speech_table.cellWidget(r, 2) for r in range(w.speech_table.rowCount())]


def _running(w):
    return bool(w.worker and w.worker.isRunning())


@pytest.mark.parametrize('relation', ['independent', 'continuous'])
def test_speech_boxes_are_locked_in_every_folder_file(qt_app, world, monkeypatch, relation):
    d = _books(world); w = _new_window(world, monkeypatch); world.delay = 0.03
    seen = set(); bad = []

    def look():
        if _running(w) and w.speech_table.rowCount():
            seen.add((world.run, w.source_path.name))
            if any(b.isEnabled() for b in _boxes(w)): bad.append((world.run, w.source_path.name))
    try:
        _open_folder(w, d, relation)
        assert _run(qt_app, w, stop_when=lambda: (look(), _saved_chunks(world, '2.txt') >= 1)[1]) == 'stopped'
        assert _run(qt_app, w, stop_when=lambda: (look(), False)[1]) == 'done'
        assert (2, '2.txt') in seen and (2, '3.txt') in seen, seen      # the half-done file and a new one
        assert not bad, bad
        assert not w.speech_lock_note.text() and all(b.isEnabled() for b in _boxes(w))
        w._add_speech_row({'speaker': 'a', 'listener': 'b', 'level': '반말'})
        assert _boxes(w)[-1].isEnabled() and w.speech_add.isEnabled()
        _no_double_translation(world); assert not world.asked
    finally:
        w.close()


def test_single_file_lock_survives_sorting_and_opens_again(qt_app, world, monkeypatch):
    p = world.root / 'one.txt'; p.write_text(book(['林雨', '苏晴'], 'S', n=60), encoding='utf-8')
    w = _new_window(world, monkeypatch); world.delay = 0.03
    try:
        w._open_txt_path(str(p)); w._apply_profile('zh-ko'); w.start_translation()
        assert _wait(qt_app, lambda: _running(w) and w.speech_table.rowCount(), 30)
        w._sort_speech_rows(0)
        assert _boxes(w) and not any(b.isEnabled() for b in _boxes(w))
        assert '변경할 수 없' in _boxes(w)[0].toolTip() and '변경할 수 없음' in w.speech_lock_note.text()
        assert w.speech_mode.isEnabled(), '말투 적용 works from the next request and stays open'
        assert _wait(qt_app, lambda: not _running(w) and w.start.text() == '번역 시작 / 계속', 30)
        assert all(b.isEnabled() and not b.toolTip() for b in _boxes(w)) and not w.speech_lock_note.text()
    finally:
        w.close()


def test_result_shows_one_file_and_a_listed_file_can_be_looked_at(qt_app, world, monkeypatch):
    d = _books(world); w = _new_window(world, monkeypatch); world.delay = 0.04
    log = {}

    def step():
        if not _running(w) or w.source_path.name != '2.txt' or not w._live_view or 'back' in log: return False
        if 'live' not in log:
            live = w._result_text; log['live'] = True
            assert '── 2.txt ──' in live and '1.txt' not in live and '린위' not in live
            assert w.job_table.editTriggers() == QAbstractItemView.NoEditTriggers
            w._open_job_file(0)                                      # a finished file
            assert w.tabs.currentWidget() is w.preview_tab and w._preview_mode == 'result'
            log['saved'] = w.preview.toPlainText(); log['n'] = len(w._result_text)
            assert '린위' in log['saved'] and '자오민' not in log['saved'] and '1.txt' in w.preview_hint.text()
            assert not w.view_back_btn.isHidden() and w.view_result_btn.text() == '번역 결과' and w.result_save_btn.isEnabled()
            w._show_preview('source'); assert w.preview.toPlainText().strip() == (d / '1.txt').read_text(encoding='utf-8').strip()
            w._show_preview('result')
        elif len(w._result_text) > log['n']:                         # more was translated meanwhile
            assert w.preview.toPlainText() == log['saved'], 'the live text is not mixed into the opened file'
            w._open_job_file(2)                                      # not translated yet
            assert w._preview_mode == 'source' and '周芸' in w.preview.toPlainText()
            w._show_preview('result'); assert '아직 번역 전' in w.preview.toPlainText() and not w.result_copy_btn.isEnabled()
            w.view_back_btn.click()
            assert w.preview.toPlainText() == w._result_text and w.view_back_btn.isHidden()
            w._open_job_file(0); w.tabs.setCurrentWidget(w.speech_tab); w.tabs.setCurrentWidget(w.preview_tab)
            assert w._view_file is None and w.preview.toPlainText() == w._result_text, 'another page and back: the live file'
            w._open_job_file(1); assert w._view_file is None and w._preview_mode == 'result'
            log['back'] = True
        return False
    try:
        _open_folder(w, d); w.tabs.setCurrentWidget(w.preview_tab)
        assert _run(qt_app, w, stop_when=step) == 'done'
        assert 'back' in log, log
        out = {n: w.batch_results[str(w.batch_files[i])][1] for i, n in enumerate(NAMES)}
        last = open(out['3.txt'], encoding='utf-8-sig').read()
        assert w._result_text == last and w.preview.toPlainText() == last, 'the end shows the last saved file only'
        w._open_job_file(1); assert '자오민' in w.preview.toPlainText() and '마지막' in w.view_back_btn.text()
        for i, n in enumerate(NAMES):                                # what is saved: each book its own names only
            text = open(out[n], encoding='utf-8-sig').read()
            assert ('린위' in text, '자오민' in text, '저우윈' in text) == (i == 0, i == 1, i == 2)
        _no_double_translation(world); assert not world.asked
    finally:
        w.close()


def test_reader_scrolled_up_keeps_the_finished_file(qt_app, world, monkeypatch):
    d = _books(world); w = _new_window(world, monkeypatch); world.delay = 0.03
    got = {}

    def step():
        if _running(w) and w.source_path.name == '1.txt' and w._live_view and w._preview_mode == 'result':
            sb = w.preview.verticalScrollBar()
            if sb.maximum() > 20: sb.setValue(3); got['up'] = True
        if _running(w) and w.source_path.name == '2.txt' and w._live_view and got.get('up') and 'kept' not in got:
            got['kept'] = (w._view_file or {}).get('path'); w.view_back_btn.click(); got['back'] = w.preview.toPlainText() == w._result_text
        return False
    try:
        _open_folder(w, d); w.resize(1100, 760); w.show(); w.tabs.setCurrentWidget(w.preview_tab)
        assert _run(qt_app, w, stop_when=step) == 'done'
        assert got.get('kept') and got['kept'].name == '1.txt' and got['back'], got
    finally:
        w.close()
