"""v2.7.7.0: 말투 적용 (말투표대로 / 모델에 맡김), 문맥대로 rows, chapter headings with the original,
the analysis step line and the refinement's time notice from the book's translation time."""
from pathlib import Path

from novel_translator.speech_levels import (render_instruction, speech_mode, settle_votes, clean_rows,
                                            normalize_level, CONTEXT_LEVEL, EDITOR_LEVELS, LEVELS,
                                            SPEECH_KEY, SPEECH_MODE_KEY, SPEECH_MODES)
from novel_translator.speech_check import outliers
from novel_translator.language_options import prompt_instructions

ROWS = [{'speaker': '송청서', 'listener': '빙설아', 'level': '해요체', 'address': '누님', 'note': ''},
        {'speaker': '빙설아', 'listener': '송청서', 'level': '반말', 'address': '', 'note': ''}]


def R(sp, li, lv, a=''):
    return {'speaker': sp, 'listener': li, 'level': lv, 'note': '', 'address': a}


def test_two_modes_and_old_settings():
    assert SPEECH_MODES == ('model', 'fixed')
    assert speech_mode('default') == 'fixed' and speech_mode('fixed') == 'fixed'
    assert speech_mode('') == speech_mode(None) == speech_mode('model') == 'model'
    fixed = render_instruction(ROWS, mode='fixed')
    assert '송청서 → 빙설아: 해요체, 호칭 누님' in fixed and '빙설아 → 송청서: 반말' in fixed
    assert render_instruction(ROWS, None, 'default') == fixed
    model = render_instruction(ROWS, None, 'model')
    assert render_instruction(ROWS) == model
    assert '송청서 → 빙설아: 호칭 누님' in model and '빙설아 → 송청서' not in model
    assert '해요체' not in model and '반말' not in model
    sent = '\n'.join(prompt_instructions({SPEECH_KEY: ROWS, SPEECH_MODE_KEY: 'model'}))
    assert sent == model and 'matching source meaning' in sent and 'do not insert it' in sent


def test_context_rows_keep_only_their_address():
    assert normalize_level('문맥대로') == CONTEXT_LEVEL and EDITOR_LEVELS[-1] == CONTEXT_LEVEL
    assert CONTEXT_LEVEL not in LEVELS, 'the analysis prompts still ask for a real level'
    rows = clean_rows([R('갑', '을', CONTEXT_LEVEL, '누나'), R('병', '정', CONTEXT_LEVEL), R('을', '갑', '반말')])
    assert len(rows) == 3
    text = render_instruction(rows, mode='fixed')
    assert '- 갑 → 을: 호칭 누나' in text and '병 → 정' not in text and '- 을 → 갑: 반말' in text
    assert 'For unlisted or 문맥대로 pairs, use the scene and previous dialogue.' in text
    model = render_instruction(rows, mode='model')
    assert '- 갑 → 을: 호칭 누나' in model and '병 → 정' not in model and '을 → 갑' not in model
    # 문맥대로 is never corrected
    src = {1: '甲说：', 2: '甲道', 3: '甲道'}
    ko = {1: '갑이 말했다. "을아, 밥 먹어요."', 2: '갑이 말했다. "을아, 밥 먹어."', 3: '갑이 말했다. "을아, 가자."'}
    assert outliers(src, ko, [R('갑', '을', CONTEXT_LEVEL)], strict=True) == []


def test_votes_leave_split_pairs_open():
    res = [[R('A', 'B', '반말'), R('C', 'D', '해요체'), R('E', 'F', '해요체', '누나'), R('G', 'H', '합쇼체')],
           [R('A', 'B', '해요체'), R('C', 'D', '합쇼체'), R('E', 'F', '반말', '누나')],
           [R('C', 'D', '반말')]]
    rows, voted, opened = settle_votes(res)
    got = {(r['speaker'], r['listener']): r for r in rows}
    assert got[('A', 'B')]['level'] == CONTEXT_LEVEL and got[('E', 'F')]['level'] == CONTEXT_LEVEL
    assert got[('E', 'F')]['address'] == '누나', '호칭 stays fixed'
    assert got[('C', 'D')]['level'] == CONTEXT_LEVEL, 'v2.7.7.1: 존댓말 · 존댓말 · 반말 is a split too'
    assert got[('C', 'D')]['note'] == '해요체 → 반말', 'the change in book order'
    assert got[('A', 'B')]['note'] == '반말 → 해요체'
    assert got[('G', 'H')]['level'] == '합쇼체', 'seen once: kept'
    assert {(a, b) for a, b, _ in opened} == {('A', 'B'), ('C', 'D'), ('E', 'F')} and voted == 3
    rows, _, opened = settle_votes([[R('A', 'B', '해요체')], [R('A', 'B', '합쇼체')], [R('A', 'B', '해요체')]])
    assert not opened and rows[0]['level'] == '해요체', '해요체 · 합쇼체 are one family: agreed'
    row = dict(R('주지약', '송청서', CONTEXT_LEVEL), note='해요체 → 반말')
    sent = render_instruction([row], mode='fixed')
    assert '- 주지약 → 송청서: 해요체 → 반말' in sent, 'explicit fixed mode keeps the relationship note'
    assert '주지약 → 송청서' not in render_instruction([row], mode='model')
    rows, _, opened = settle_votes([[R('A', 'B', '해요체'), R('X', 'Y', '반말')], [R('A', 'B', '해요체')]])
    assert not opened and rows[0]['level'] == '해요체'


def test_strict_check_fixes_a_run_of_stray_lines():
    """빙설아 → 송청서 in 반말 for several lines in a row: still corrected (the old 기본 left it)."""
    rows = [R('빙설아', '송청서', '해요체')]
    src = {i: '冰雪儿道' for i in range(1, 5)}
    ko = {1: '빙설아가 말했다. "송청서, 어디 가는 거야?"', 2: '빙설아가 말했다. "송청서, 빨리 와."',
          3: '빙설아가 말했다. "송청서, 거기 서 있어."', 4: '빙설아가 웃으며 말했다. "송청서, 고마워요."'}
    found = outliers(src, ko, rows, strict=True)
    assert [p for p, _ in found] == [1, 2, 3]


def test_chapter_headings_show_the_original():
    from novel_translator.front_matter import front_labels, apply, is_marked_line

    class P:
        def __init__(self, pid, text):
            self.pid, self.text, self.translatable = pid, text, True
    labels = front_labels([P(1, '陆沉星传'), P(2, '作者：陆沉'), P(3, '第一章 归来'), P(4, '他回来了。'),
                           P(900, '第二章 夜雨'), P(901, 'Chapter 3'), P(902, '她笑了。')])
    assert labels == {1: 'title', 2: 'author', 3: 'heading', 900: 'heading', 901: 'heading'}
    assert apply('heading', '第一章 归来', '제1장 귀환') == '제1장 귀환(第一章 归来)'
    assert apply('heading', 'Chapter 3', '제3장') == '제3장(Chapter 3)'
    assert apply('heading', '12', '12') == '12' and apply('heading', '第一章', '第一章') == '第一章'
    assert apply('heading', '第一章（上）', '제1장(상)') == '제1장(상)', 'brackets of its own: unchanged'
    # the refinement keeps such a line anywhere in the book, and counts no leftover Han in it
    assert is_marked_line('제2장 밤비(第二章 夜雨)', 5000)
    assert not is_marked_line('그는 웃었다(哈哈)', 5000) and not is_marked_line('제2장 밤비(第二章 夜雨)는 끝', 5000)


def test_resume_never_reads_the_heading_original_as_untranslated(tmp_path):
    """The original is added to the result file only: the stored translation (what resuming and
    the untranslated check read) keeps the Korean heading alone."""
    from novel_translator.rendering import render_snapshot
    from novel_translator.chunking import split_paragraphs, mark_translatable, make_chunks
    from novel_translator.validation import leftover_needs_fix
    text = '第一章 归来\n\n他回来了。'
    ps = mark_translatable(split_paragraphs(text), 'zh'); cs = make_chunks(ps, 'zh', 800, 1, 4000)
    ids = [p.pid for p in ps]
    stored = f'<P{ids[0]:06d}>\n제1장 귀환\n\n<P{ids[1]:06d}>\n그가 돌아왔다.'
    rows = [{'chunk_index': 0, 'source_text': cs[0].source_text if hasattr(cs[0], 'source_text') else
             '\n'.join(f'<P{p.pid:06d}>' for p in ps), 'status': 'COMPLETED', 'translation': stored,
             'error_type': None, 'error_message': None}]
    from novel_translator.front_matter import front_labels
    src = tmp_path / 'b.txt'; src.write_text(text, encoding='utf-8')
    out, failed, *_ = render_snapshot(cs, rows, src, tmp_path, tmp_path, ps, front=front_labels(ps))
    body = Path(out).read_text(encoding='utf-8')
    assert '제1장 귀환(第一章 归来)' in body and not failed
    assert not leftover_needs_fix('제1장 귀환'), 'the stored heading has no Han: nothing to retranslate'


def test_book_time_and_refinement_estimate(tmp_path):
    from novel_translator.translate_time import note, whole_book_seconds
    f = tmp_path / 't.json'
    assert whole_book_seconds('abc', f) is None
    note('abc', 3600 * 4, 0.02, f)
    assert whole_book_seconds('abc', f) is None, 'under 5 % timed: no guess'
    note('abc', 3600 * 18, 0.98, f)                 # resumed run finishing the book
    assert abs(whole_book_seconds('abc', f) - 3600 * 22) < 1
    note('abc', 10, 0.5, f)                         # too short to count
    assert abs(whole_book_seconds('abc', f) - 3600 * 22) < 1


def test_analysis_step_line():
    from novel_translator.ui.main_window import analysis_step
    assert analysis_step('① 작품 개요(요약) 만들기 · 로컬 요청 중') == '① 작품 개요 만드는 중'
    assert analysis_step('② 말투 분석 2/3묶음 · 로컬 LLM 요청 중') == '② 말투표 만드는 중 2/3묶음'
    assert analysis_step('③ 빠진 인물 말투 1/2 · 갑, 을 · 로컬') == '③ 빠진 인물 말투 보강 중 1/2'
    assert analysis_step('대사 분석 1/3묶음 · 로컬') == '말투표 만드는 중 1/3묶음'
    assert analysis_step('로컬 LLM 요청 중') == '' and analysis_step('') == ''


def test_only_speaker_and_listener_headers_take_clicks():
    import os
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtWidgets import QApplication, QTableWidget
    from PySide6.QtCore import Qt, QPoint
    from PySide6.QtTest import QTest
    from novel_translator.ui.main_window import SortableHeaderGuard
    app = QApplication.instance() or QApplication([])
    t = QTableWidget(2, 5); t.resize(600, 200); t.show()
    hh = t.horizontalHeader(); hh.setSectionsClickable(True); hh.setSortIndicatorShown(True)
    clicked = []; hh.sectionClicked.connect(clicked.append)
    g = SortableHeaderGuard(hh, (0, 1)); hh.viewport().installEventFilter(g)
    def at(col):
        return QPoint(hh.sectionViewportPosition(col) + hh.sectionSize(col) // 2, hh.height() // 2)
    QTest.mouseClick(hh.viewport(), Qt.LeftButton, pos=at(3))
    QTest.mouseClick(hh.viewport(), Qt.LeftButton, pos=at(0))
    assert clicked == [0]
    # a move event sent straight to the filter (QTest.mouseMove moves the real cursor on Windows)
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtCore import QEvent, QPointF
    def move(col):
        pt = QPointF(at(col))
        g.eventFilter(hh.viewport(), QMouseEvent(QEvent.MouseMove, pt, hh.viewport().mapToGlobal(pt), Qt.NoButton, Qt.NoButton, Qt.NoModifier))
        return hh.viewport().cursor().shape()
    assert move(1) == Qt.PointingHandCursor and move(4) == Qt.ArrowCursor


def _fix_worker(answer):
    from types import SimpleNamespace
    from novel_translator.chunking import Chunk, Paragraph
    from novel_translator.ui.worker import TranslationWorker as W
    from test_v2754_final_check import _Sig
    ko = {1: '주지약이 말했다. "송청서, 어디 가는 거야?"', 2: '주지약이 말했다. "송청서, 빨리 와."',
          3: '주지약이 웃으며 말했다. "송청서, 고마워요."'}
    c = Chunk(0, [Paragraph(i, '朱芷若道') for i in ko], 100)
    text = '\n\n'.join(f'<P{k:06d}>\n{v}' for k, v in ko.items())
    w = W.__new__(W)
    w.speech_table = [R('주지약', '송청서', '해요체')]; w.profile = SimpleNamespace(source_language='zh')
    w.issue = _Sig(); w._chunk_label = '청크 1'; w._chunk_exclusions = []; w._pending_traces = []; w._para_text = {}
    w._down = {}; w._benched = {}; w.context_chars = 3000; w._speech_mode_value = 'fixed'
    w._speech_mode = lambda: 'fixed'
    w._roll_context = lambda prev, t, n: t
    calls = []
    def tr(engines, work, ctx):
        calls.append(work.paragraphs[0].pid)
        return (f'<P{work.paragraphs[0].pid:06d}>\n' + answer[0],)
    w._translate_with_engines = tr
    return w, c, text, calls


def test_a_pair_the_model_refuses_twice_is_left_alone():
    """주지약 → 송청서: the table's level does not fit; after two refused rounds no more requests."""
    answer = ['주지약이 말했다. "송청서, 어디 가는 거야?"']           # the model keeps its own level
    w, c, text, calls = _fix_worker(answer)
    assert w._speech_fix(c, text, [], '') == text and len(calls) == 2
    assert w._speech_fix(c, text, [], '') == text and len(calls) == 4
    assert w._speech_fix(c, text, [], '') == text and len(calls) == 4, 'held: no request any more'


def test_a_model_slip_is_corrected_every_time():
    """빙설아 → 송청서 style slip: the model follows when told, so the pair is never held."""
    answer = ['주지약이 말했다. "송청서, 어디 가세요?"']
    w, c, text, calls = _fix_worker(answer)
    for n in range(3):
        out = w._speech_fix(c, text, [], '')
        assert '어디 가세요' in out and len(calls) == 2 * (n + 1)
    assert not getattr(w, '_speech_held', set())

def test_traditional_heading_and_original_line_separators(tmp_path):
    from novel_translator.front_matter import is_heading, front_labels, apply, is_marked_line
    from novel_translator.chunking import split_paragraphs, mark_translatable
    from novel_translator.dynamic_requests import make_work
    from novel_translator.rendering import render_snapshot
    for src,ko in [('第兩卷 雨夜','제2권 비 오는 밤'),('第貳章 歸來','제2장 귀환'),
                   ('第一萬章 歸來','제10000장 귀환'),('第陸回 山谷','제6회 산골짜기')]:
        assert is_heading(src)
        marked=apply('heading',src,ko)
        assert marked==f'{ko}({src})'
        assert is_marked_line(marked,5000)
    assert not is_heading('他翻到第兩卷。')
    text='\n第兩卷 雨夜\n\n\n他回來了。\n\n……\n她笑了。\n'
    paras=mark_translatable(split_paragraphs(text),'zh')
    translated=[p for p in paras if p.translatable]
    assert len(translated)==3
    work=make_work(0,translated,'zh')
    values=['제2권 비 오는 밤','그가 돌아왔다.','그녀가 웃었다.']
    stored='\n\n'.join(f'<P{p.pid:06d}>\n{v}' for p,v in zip(translated,values))
    rows=[{'chunk_index':0,'source_text':work.source_text,'status':'COMPLETED',
           'translation':stored,'error_type':None,'error_message':None}]
    src=tmp_path/'book.txt'; src.write_text(text,encoding='utf-8')
    out,failed,*_=render_snapshot([work],rows,src,tmp_path,tmp_path,paras,
                                  korean_punct=False,front=front_labels(paras))
    assert not failed
    # v2.7.9.9: one blank line after a chapter heading, whatever the source had (\n\n\n here)
    assert Path(out).read_text(encoding='utf-8-sig')=='\n제2권 비 오는 밤(第兩卷 雨夜)\n\n그가 돌아왔다.\n\n……\n그녀가 웃었다.\n'
    assert '第兩卷' not in stored
