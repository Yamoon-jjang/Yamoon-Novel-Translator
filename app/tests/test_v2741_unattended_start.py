"""v2.7.41: a run started at bedtime never stops at a window after the automatic analysis.

Every question that needs a person (원문 언어 · 깨진 글자 · 결과 폴더 · 이전 번역 이어 쓰기 ·
확정 용어 충돌) is asked before the glossary / 말투표 / 작품 개요 requests start; the start
that follows the analysis (and an automatic retry of the same job) asks nothing again.
"""
import json
import shutil
from unittest.mock import patch

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox, QTableWidgetItem

from novel_translator import translation_settings as settings
from novel_translator.ui import main_window as ui, advanced_dialog as advanced


@pytest.fixture(scope='module')
def qt_app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def sandbox(tmp_path):
    cfg = tmp_path / 'config'; shutil.copytree(ui.CONFIG_DIR, cfg)
    app_cfg = json.loads((cfg / 'app.json').read_text(encoding='utf-8')); app_cfg['auto_extract_terms'] = False
    (cfg / 'app.json').write_text(json.dumps(app_cfg, ensure_ascii=False), encoding='utf-8')
    with patch.object(ui, 'CONFIG_DIR', cfg), patch.object(settings, 'CONFIG_DIR', cfg), \
            patch.object(advanced, 'CONFIG_DIR', cfg), patch.object(ui, 'DATA_DIR', tmp_path / 'data'):
        yield tmp_path, cfg


def _window(root):
    w = ui.MainWindow()
    source = root / 'book.txt'; source.write_text('林雨推开门。\n\n“你来了。”\n\n苏晴没有回头。\n', encoding='utf-8')
    w.input_mode = 'single'; w.source_path = source; w.source_bytes = source.read_bytes()
    w.source_text = source.read_text(encoding='utf-8'); w._rechunk()
    w.secrets = {'gemini': {'keys': [{'id': 'g', 'secret': 'dummy', 'enabled': True}]}}
    return w


class Recorder:
    def __init__(self):
        self.calls = []

    def check(self, name, result=True):
        def f(*a, **k):
            self.calls.append(name); return result
        return f


@pytest.mark.parametrize('plan', ['extract', 'speech'])
def test_questions_come_before_the_analysis_and_never_after_it(qt_app, sandbox, plan):
    root, _ = sandbox; w = _window(root); rec = Recorder()
    try:
        with patch.object(w, '_auto_terms_plan', return_value=('extract' if plan == 'extract' else 'skip', '')), \
                patch.object(w, '_speech_auto_due', return_value=(plan == 'speech')), \
                patch.object(w, '_begin_term_extraction', rec.check('analysis')), \
                patch.object(w, '_begin_speech_extraction', rec.check('analysis')), \
                patch.object(w, '_language_mismatch_warning', rec.check('language')), \
                patch.object(w, '_preflight_output', rec.check('output')), \
                patch.object(w, '_confirm_identity_change', rec.check('identity')), \
                patch.object(w, '_start_one_worker', rec.check('worker')), \
                patch.object(QMessageBox, 'warning', rec.check('box')), \
                patch.object(QMessageBox, 'question', rec.check('box')):
            w.start_translation(force_restart=False)
            # the user is still at the PC: every question first, then the long analysis
            assert rec.calls[-1] == 'analysis' and 'worker' not in rec.calls
            assert rec.calls.index('language') < rec.calls.index('analysis')
            assert rec.calls.index('output') < rec.calls.index('analysis')
            asked_before = list(rec.calls)
            rec.calls.clear()
            # ... hours later the analysis ends and starts the translation by itself
            w._auto_start(False, ['note'])
            assert rec.calls == ['worker'], rec.calls     # no window, straight to the translation
        assert 'identity' in asked_before
    finally:
        w._set_running_ui(False); w.close()


def test_a_cancelled_question_never_starts_the_analysis(qt_app, sandbox):
    root, _ = sandbox; w = _window(root); rec = Recorder()
    try:
        with patch.object(w, '_auto_terms_plan', return_value=('extract', '')), \
                patch.object(w, '_begin_term_extraction', rec.check('analysis')), \
                patch.object(w, '_language_mismatch_warning', rec.check('language', False)), \
                patch.object(w, '_start_one_worker', rec.check('worker')):
            w.start_translation(force_restart=True)
        assert rec.calls == ['language']                  # 아니요: nothing is requested
    finally:
        w.close()


def test_a_glossary_conflict_after_the_analysis_is_logged_not_asked(qt_app, sandbox):
    root, _ = sandbox; w = _window(root); rec = Recorder()
    try:
        for a, b in (('林雨', '임우'), ('林雨', '린위')):
            r = w.term_table.rowCount(); w.term_table.insertRow(r)
            w.term_table.setItem(r, 0, QTableWidgetItem(a)); w.term_table.setItem(r, 1, QTableWidgetItem(b))
        with patch.object(w, '_start_one_worker', rec.check('worker')), \
                patch.object(w, '_language_mismatch_warning', rec.check('language')), \
                patch.object(w, '_preflight_output', rec.check('output')), \
                patch.object(QMessageBox, 'warning', rec.check('box')):
            w.start_translation(force_restart=True)       # the user is here: asked, not started
            assert rec.calls == ['box']
            rec.calls.clear()
            w._auto_start(True, [])                       # after an automatic analysis: logged, started
            assert rec.calls == ['worker']
        assert '확정 용어 충돌' in w.error_view.toPlainText()
    finally:
        w._set_running_ui(False); w.close()


def test_an_automatic_retry_asks_nothing_again(qt_app, sandbox):
    root, _ = sandbox; w = _window(root); rec = Recorder()
    try:
        with patch.object(w, '_language_mismatch_warning', rec.check('language')), \
                patch.object(w, '_preflight_output', rec.check('output')), \
                patch.object(w, '_confirm_identity_change', rec.check('identity')), \
                patch.object(w, '_start_one_worker', rec.check('worker')):
            w._auto_retrying = True
            w.start_translation(force_restart=False)
        assert rec.calls == ['worker']
    finally:
        w._set_running_ui(False); w.close()
