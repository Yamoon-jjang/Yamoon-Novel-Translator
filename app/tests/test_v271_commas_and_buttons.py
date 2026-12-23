"""v2.7.1: English dialogue commas in Korean, and the bottom buttons.

1. Commas copied from English punctuation ("Yes," he said. / Free at last, he thought.) are
   written as Korean marks by the result file's punctuation step (문장부호 정리). Like the rest
   of that step it changes only what is written and shown: the stored translation, the request
   and the job identity stay the same, so a book being translated picks it up on resume.
2. [처음부터 다시] is dimmed while the opened book has nothing translated yet (a new book is
   started with [번역 시작 / 계속]), stands apart from [일시정지] [번역 시작 / 계속], and the
   main button's width follows its caption.
"""
from __future__ import annotations

import pytest

from novel_translator.punctuation import korean_punctuation as k


@pytest.mark.parametrize('src,expected', [
    # a line of speech closed with a comma -> full stop
    ('"예," 그가 말했다.', '"예." 그가 말했다.'),
    ('“그래,” 롤랜드가 고개를 끄덕이며 말했다.', '"그래." 롤랜드가 고개를 끄덕이며 말했다.'),
    ('"자, 얘들아," 그가 말했다. "이야기를 들려주렴."', '"자, 얘들아." 그가 말했다. "이야기를 들려주렴."'),
    ('"자기야, 정말 순결했다면," 그가 말했다, "금이 가 있지는 않았을 거야."',
     '"자기야, 정말 순결했다면." 그가 말했다, "금이 가 있지는 않았을 거야."'),
    ("'잘난 척하기는,' 제이크는 생각했다.", "'잘난 척하기는.' 제이크는 생각했다."),
    ('"샤싯(Chassit)," 그들이 말했다.', '"샤싯(Chassit)." 그들이 말했다.'),
    ('"그래,"', '"그래."'),                                     # the line ends there
    ('"그건……," 그가 말했다.', '"그건……" 그가 말했다.'),       # after an ellipsis: dropped
    ('"좋아~," 그녀가 말했다.', '"좋아~" 그녀가 말했다.'),
    # a comma right after a dash
    ('폴라로이드—아마도 조카딸이리라—, 처음엔 폭탄인 줄', '폴라로이드—아마도 조카딸이리라— 처음엔 폭탄인 줄'),
    # a finished thought or speech, then its speaker
    ('마침내 자유다, 그는 생각했다.', '마침내 자유다. 그는 생각했다.'),
    ('그가 우리를 알아챌 거야, 롤랜드는 생각했다.', '그가 우리를 알아챌 거야. 롤랜드는 생각했다.'),
    ('잘 들려요, 수잔나가 말했다.', '잘 들려요. 수잔나가 말했다.'),
    ('저 뒤에서 무슨 일이 벌어지고 있군, 캘러핸은 생각했다. 그러자', '저 뒤에서 무슨 일이 벌어지고 있군. 캘러핸은 생각했다. 그러자'),
    # kept as they are
    ('청년이 말을 멈추자, 건슬링어가 물었다.', '청년이 말을 멈추자, 건슬링어가 물었다.'),      # 연결어미
    ('대답하지 않았으나, 수잔나는 대답했다.', '대답하지 않았으나, 수잔나는 대답했다.'),
    ('그는 문을 열었다, 그리고 나갔다.', '그는 문을 열었다, 그리고 나갔다.'),              # not a speaker
    ('마침내 자유다, 그는 생각했다고 믿었다.', '마침내 자유다, 그는 생각했다고 믿었다.'),
    ('그가 말했다, "지금처럼."', '그가 말했다, "지금처럼."'),                            # opening quote
    ('"예,"라고 했다.', '"예,"라고 했다.'),                                               # glued to 라고
    ('"1," 그가 셌다.', '"1," 그가 셌다.'),                                               # a number
    ('"Yes," he said.', '"Yes," he said.'),                                               # untranslated
    ('“我，”他说。', '“我，”他说。'),
    ('"하나, 둘, 셋."', '"하나, 둘, 셋."'),
    ('그래, 좋아.', '그래, 좋아.'),
    ('메이먼은 두 걸음, 그리고 세 걸음 뒤로 물러났다.', '메이먼은 두 걸음, 그리고 세 걸음 뒤로 물러났다.'),
])
def test_english_dialogue_commas(src, expected):
    assert k(src) == expected


def test_curly_and_kept_quote_styles():
    assert k('“예,” 그가 말했다.', 'curly') == '“예.” 그가 말했다.'
    assert k('「예,」 그가 말했다.', 'keep') == '「예.」 그가 말했다.'


def test_rules_are_idempotent_and_keep_lines():
    text = '"예," 그가 말했다.\n\n  마침내 자유다, 그는 생각했다.\n"그건……," 그녀가 말했다.'
    once = k(text)
    assert k(once) == once
    assert once.count('\n') == text.count('\n') and once.split('\n')[2].startswith('  ')


# ---------------------------------------------------------------- bottom buttons
from test_alpha17 import _window, qt_app, sandbox  # noqa: E402,F401 (pytest fixtures)
import novel_translator.ui.main_window as ui  # noqa: E402
from novel_translator.storage import Database, TRANSLATION_DB_NAME  # noqa: E402
import hashlib  # noqa: E402


def _open(w, path):
    w._open_txt_path_now(str(path))
    w._update_ready_state()


def test_restart_always_usable_and_warns_only_with_a_record(qt_app, sandbox, monkeypatch):
    """v2.7.6.2: [처음부터 다시] is usable for any opened book; the record is looked up when it
    is pressed — none: starts at once with no warning; one: the warning (default No)."""
    from PySide6.QtWidgets import QMessageBox
    root, _ = sandbox
    book = root / '새 소설.txt'
    book.write_text('第一章\n\n他静静地看着窗外的雨。\n\n她笑了。', encoding='utf-8')
    w = _window(monkeypatch)
    asked, started = [], []
    monkeypatch.setattr(QMessageBox, 'question', staticmethod(lambda *a, **k: asked.append(a) or QMessageBox.No))
    monkeypatch.setattr(w, 'start_translation', lambda force=False: started.append(force))
    try:
        _open(w, book)
        assert w.start.isEnabled() and w.restart_btn.isEnabled()
        w._restart_translation()
        assert started == [True] and not asked, 'a new book starts with no warning'
        # A different path with identical text must not trigger this job's warning.
        raw = book.read_bytes()
        db = Database(ui.DATA_DIR / TRANSLATION_DB_NAME)
        with db.connect() as con:
            pid = con.execute("INSERT INTO projects(source_path,source_language,profile_id,source_sha256) VALUES(?,?,?,?)",
                              ('다른 이름.txt', 'zh', w.pm.active.id, hashlib.sha256(raw).hexdigest())).lastrowid
            con.execute("INSERT INTO chunks(project_id,chunk_index,source_text,translation,status,source_sha) VALUES(?,?,?,?,'COMPLETED','x')",
                        (pid, 0, '他', '그'))
        _open(w, book)
        assert w.restart_btn.isEnabled()
        w._restart_translation()
        assert started == [True, True] and not asked
        # Now seed a record for the exact opened path and verify cancellation.
        own = db.create_project(str(book), 'zh', w.pm.active.id, hashlib.sha256(raw).hexdigest())
        db.upsert_chunk(own, 0, '他')
        db.set_chunk_status(own, 0, 'COMPLETED', translation='그')
        w._restart_translation()
        assert len(asked) == 1 and started == [True, True]
        assert db.progress_counts(own) == (1, 1)
    finally:
        w.close()


def test_restart_stands_apart_and_start_width_follows_caption(qt_app, sandbox, monkeypatch):
    w = _window(monkeypatch)
    try:
        w.resize(1300, 900); w.show(); qt_app.processEvents()
        bottom = w.start.parentWidget().layout()
        # order: … [처음부터 다시] (gap) [일시정지] [번역 시작 / 계속]
        xs = [w.restart_btn.geometry().x(), w.pause_btn.geometry().x(), w.start.geometry().x()]
        assert xs == sorted(xs)
        gap = w.pause_btn.geometry().left() - w.restart_btn.geometry().right()
        tight = w.start.geometry().left() - w.pause_btn.geometry().right()
        assert gap >= tight + 20
        wide = w.start.sizeHint().width()
        w.start.setText('번역 중지'); qt_app.processEvents()
        narrow = w.start.sizeHint().width()
        assert narrow < wide, 'the button is not one fixed width'
        fm = w.start.fontMetrics()
        assert narrow - fm.horizontalAdvance('번역 중지') <= 60, 'no wide empty margins around 번역 중지'
        assert w.start.minimumHeight() == 36
        assert bottom is not None
    finally:
        w.close()


# ---------------------------------------------------------------- v2.7.1 보완 (source review)
def test_inflight_recovery_only_at_session_start_and_translation_start(tmp_path):
    """Opening the record no longer puts a live request back to PENDING: only the first open
    of a session (the program stopped mid-request) and a translation start do."""
    import novel_translator.storage as st
    path = tmp_path / 'translations.db'
    db = st.Database(path)
    pid = db.create_project('a', 'en', 'en-ko', 'sha'); db.upsert_chunk(pid, 0, 'x')
    db.set_chunk_status(pid, 0, 'REQUESTING')
    st.Database(path)                                   # e.g. the screen checking for a record
    assert db.all_chunks(pid)[0]['status'] == 'REQUESTING'
    st._INFLIGHT_RECOVERED.discard(st._key(path))       # the program starts again
    st.Database(path)
    assert db.all_chunks(pid)[0]['status'] == 'PENDING'
    db.set_chunk_status(pid, 0, 'RECEIVED')
    st.Database(path, recover_inflight=True)            # a translation starts
    assert db.all_chunks(pid)[0]['status'] == 'PENDING'


def test_worker_recovers_inflight_at_start():
    import inspect
    from novel_translator.ui import worker
    assert "Database(DATA_DIR/TRANSLATION_DB_NAME, recover_inflight=True)" in inspect.getsource(worker.TranslationWorker.run)


def test_preview_edited_is_cached_until_the_text_changes(qt_app, sandbox, monkeypatch):
    root, _ = sandbox
    book = root / 'big.txt'
    book.write_text('第一章\n\n' + '他静静地看着窗外的雨。\n\n' * 2000, encoding='utf-8')
    w = _window(monkeypatch)
    try:
        _open(w, book)
        copies = []
        real = w.preview.toPlainText
        monkeypatch.setattr(w.preview, 'toPlainText', lambda: copies.append(1) or real())
        for _ in range(5):
            w._update_ready_state()
        assert not w._preview_edited() and len(copies) <= 1, 'the window text is not copied on every refresh'
        w.preview.appendPlainText('她笑了。')
        assert w._preview_edited(), 'an edit is seen at once'
        w.preview.undo()
        assert not w._preview_edited(), 'undone back to the loaded text'
    finally:
        w.close()


def test_back_to_idle_is_the_one_place():
    import inspect
    src = inspect.getsource(ui.MainWindow)
    assert src.count("self.start.setText('번역 시작 / 계속'); self._set_running_ui(False") <= 1
    assert src.count('self._back_to_idle(') >= 6


def test_bottom_buttons_one_height_and_firmer_outline(qt_app, sandbox, monkeypatch):
    w = _window(monkeypatch)
    try:
        w.resize(1300, 900); w.show(); qt_app.processEvents()
        row = (w.open_result, w.cleanreader_btn, w.restart_btn, w.pause_btn, w.start)
        assert len({b.height() for b in row}) == 1 and w.start.height() == 36
        assert all(b.property('bottomBar') for b in row)
        from novel_translator import theme
        css = theme.app_css()          # v2.9.0.0: every style is in theme.py
        assert 'QPushButton[bottomBar="true"]{' in css and theme.colour('edge') in css
        # the analysis caption style still wins on the main button while it is busy
        assert css.index('[analysisBusy="true"]:disabled') > css.index('#mainStart:disabled')
    finally:
        w.close()
