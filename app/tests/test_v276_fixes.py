"""v2.7.6: a lost chapter heading, the model's own notes left in a paragraph, a chunk whose
two whole redos were used up by an older build, main characters the speech table left out,
and the completion window's figures after retry rounds."""
from __future__ import annotations
import random
from types import SimpleNamespace

from novel_translator.validation import heading_lost, mixed_up_run, strip_id_residue
from novel_translator.speech_levels import missing_people, focused_samples, merge_rows
from test_v2754_final_check import book, tag, _DB, _worker, KO
from novel_translator.chunking import Chunk, Paragraph


def test_heading_lost_is_caught_and_a_kept_heading_is_not():
    assert heading_lost('第0619章 有影無形之劍', '품 안에 닿는 따스하고 부드러운 감촉과 함께, 코끝을 스치는 난초 같기도 하고 사향 같기도 한 소녀의 은은한 향기에 송청서는 단번에 정신이 번쩍 들었다.')
    assert not heading_lost('第0619章 有影無形之劍', '제0619장 그림자는 있으나 형체가 없는 검')
    assert not heading_lost('第十二章 夜', '제십이장 밤')
    assert not heading_lost('Chapter 3', '3장')
    assert not heading_lost('普通的一段话，没有章节。', KO)
    src, out = book(random.Random(1))
    src[6] = '第0007章 某某'
    out[6] = out[5]                     # the heading's place holds a neighbour's sentences
    assert 6 in mixed_up_run(src, out, list(src), 'zh')


def test_model_notes_are_removed_but_ordinary_text_stays():
    a = '"…만약……", // P050448을 위해 문장을 끊음. 원문 흐름에 따라 처리. 050447은'
    assert strip_id_residue(a, 50447, '原文') == '"…만약……"'
    assert strip_id_residue('"…아……", **P074486**:', 74485, '原文') == '"…아……"'
    far = '"…아……", **P000100**:'
    assert strip_id_residue(far, 74485, '原文') == far           # not this paragraph's number
    url = '그는 http://a.com/1234567 주소를 열었다.'
    assert strip_id_residue(url, 1, '原文') == url


def test_a_chunk_capped_by_an_older_build_gets_one_paragraph_pass():
    from novel_translator.ui.worker import TranslationWorker as W
    src, out = book(random.Random(2)); out[4] = '"음."'
    c = Chunk(0, [Paragraph(k, v) for k, v in src.items()], 100)
    db = _DB({0: tag(out)}); db.marks[0] = {'aaaa', 'bbbb'}          # both whole redos used up
    w = _worker([c])
    w._final_check(db, 1, dict(db.done), [], 3000)
    assert len(w.calls) == 1 and w.calls[0][1] == list(src)          # once, every paragraph
    w.calls.clear()
    for _ in range(2):
        w._final_check(db, 1, dict(db.done), [], 3000)
    assert w.calls == []                                             # never again


ROSTER = {'宋青書': '송청서', '冰雪兒': '빙설아', '黃蓉': '황용'}


def _source():
    lines = []
    for i in range(150):
        lines.append('　' * 1400)                     # long enough to count as a long book
        lines.append(f'「冰雪兒，你看這個。」宋青書笑道。{i}')
        lines.append(f'「叔叔，你在想什麼？」冰雪兒問道。{i}')
    return '\n'.join(lines)


def test_missing_main_characters_are_found_and_sampled():
    rows = [{'speaker': '송청서', 'listener': '황용', 'level': '반말', 'note': '', 'address': ''}]
    src = _source()
    assert missing_people(rows, src, ROSTER) == [('冰雪兒', '빙설아')]
    rows2 = rows + [{'speaker': '빙설아', 'listener': '송청서', 'level': '해요체', 'note': '', 'address': ''}]
    assert missing_people(rows2, src, ROSTER) == []
    assert missing_people(rows, src[:200], ROSTER) == []                # a minor character: no extra ask
    from novel_translator.speech_levels import fill_min_count
    assert fill_min_count('가' * 300_000) == 15 and fill_min_count('가' * 2_000_000) == 50
    assert fill_min_count('가' * 9_000_000) == 100
    text = focused_samples(src, ROSTER, ['冰雪兒'])
    assert '冰雪兒' in text and len(text) <= 6000


def test_fill_adds_only_new_pairs_and_cancel_is_kept():
    from novel_translator.ui.main_window import SpeechExtractThread as T
    t = T.__new__(T)
    t._cancel_requested = False
    t.isInterruptionRequested = lambda: False
    rows = [{'speaker': '송청서', 'listener': '황용', 'level': '반말', 'note': '', 'address': '형수님'}]
    t.fill = lambda r: [('빠진 인물', ('s', 'u'), ('ls', 'lu'))]
    answer = [{'speaker': '송청서', 'listener': '황용', 'level': '하오체', 'note': '', 'address': ''},
              {'speaker': '송청서', 'listener': '빙설아', 'level': '하오체', 'note': '', 'address': '형수님'}]
    new, n = t._fill_missing(list(rows), lambda *a: answer, {})
    assert n == 1 and new[0]['level'] == '반말' and new[1]['listener'] == '빙설아'
    assert t._fill_missing(list(rows), lambda *a: None, {}) == (None, 0)
    t.fill = lambda r: 1 / 0                                         # a failure keeps the table
    assert t._fill_missing(list(rows), lambda *a: answer, {}) == (rows, 0)
    t.fill = None
    assert t._fill_missing(list(rows), lambda *a: answer, {}) == (rows, 0)


def test_completion_window_shows_the_whole_book_after_retries():
    from novel_translator.ui.main_window import MainWindow as M
    m = M.__new__(M)
    m._main_report = '저장했습니다.\n경로\n처리 공급자: 로컬 LLM 3446청크\n소요 시간 533.8분'
    last = '저장했습니다. 조각 1개\n경로\n처리 공급자: 로컬 LLM 3청크\n소요 시간 1.5분'
    out = m._whole_job_report(last, 2)
    assert '조각 1개' in out and '3446청크' in out and '3청크' not in out and '재시도 2회' in out
    assert m._main_report == ''
    assert m._whole_job_report(last, 0) == last
