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
from novel_translator.storage import Database  # noqa: E402
import hashlib  # noqa: E402


def _open(w, path):
    w._open_txt_path_now(str(path))
    w._update_ready_state()


def test_restart_dimmed_for_a_new_book_and_usable_with_a_record(qt_app, sandbox, monkeypatch):
    root, _ = sandbox
    book = root / '새 소설.txt'
    book.write_text('第一章\n\n他静静地看着窗外的雨。\n\n她笑了。', encoding='utf-8')
    w = _window(monkeypatch)
    try:
        _open(w, book)
        assert w.start.isEnabled() and w.start.text() == '번역 시작 / 계속'
        assert not w.restart_btn.isEnabled(), 'nothing translated yet: [번역 시작 / 계속] starts it'
        # the same text already has translated parts (any file name): [처음부터 다시] is usable
        raw = book.read_bytes()
        db = Database(ui.DATA_DIR / 'translations.db')
        with db.connect() as con:
            pid = con.execute("INSERT INTO projects(source_path,source_language,profile_id,source_sha256) VALUES(?,?,?,?)",
                              ('다른 이름.txt', 'zh', w.pm.active.id, hashlib.sha256(raw).hexdigest())).lastrowid
            con.execute("INSERT INTO chunks(project_id,chunk_index,source_text,translation,status,source_sha) VALUES(?,?,?,?,'COMPLETED','x')",
                        (pid, 0, '他', '그'))
        w._set_running_ui(True); w._set_running_ui(False)   # a run ended: looked up again
        w._update_ready_state()
        assert w.restart_btn.isEnabled()
        # another book with no record: dimmed again
        other = root / '다른 소설.txt'
        other.write_text('第二章\n\n雨停了。', encoding='utf-8')
        _open(w, other)
        assert not w.restart_btn.isEnabled() and w.start.isEnabled()
    finally:
        w.close()


def test_restart_lookup_is_cached_per_book(qt_app, sandbox, monkeypatch):
    root, _ = sandbox
    book = root / 'a.txt'
    book.write_text('第一章\n\n雨。', encoding='utf-8')
    w = _window(monkeypatch)
    calls = []
    real = Database.has_progress_for_source
    monkeypatch.setattr(Database, 'has_progress_for_source', lambda self, *a: calls.append(a) or real(self, *a))
    try:
        _open(w, book)
        n = len(calls)
        for _ in range(5):
            w._update_ready_state()
        assert len(calls) == n, 'the record is not looked up on every refresh'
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
        assert w.start.minimumHeight() == 40
        assert bottom is not None
    finally:
        w.close()
