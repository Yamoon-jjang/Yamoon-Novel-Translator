"""v2.7.9.7: chapter-heading rule (卷 · 部 · 集 · 節 …), the 간략 요약 요약집 of the finished book
(result file only), the source file's name in the summary block, and the refinement
keeping the whole block. The translation requests must not change at all."""
from __future__ import annotations
from pathlib import Path

import pytest

from novel_translator.providers.base import TranslationResponse
import novel_translator.ui.worker as worker_mod
from novel_translator import book_digest as bd
from test_refusal_recovery import ScriptedProvider, make_worker


# ---------------------------------------------------------------- chapter headings
def test_ordinary_sentences_starting_with_juan_bu_ji_jie_are_not_headings():
    from novel_translator.front_matter import is_heading, apply
    for t in ['第二節下課的大課間鈴聲響起，高三學生紛紛湧出教室透氣。', '第一卷今天全部發完了～～',
              '第三卷也完成啦！希望大家看得開心盡興。', '第三章寫完了，明天繼續。', '第一部電影上映後，他便紅了',
              '第二集播出後，熱搜爆了', '他翻到第兩卷。']:
        assert not is_heading(t), t
    for t in ['第一章 雪落', '第一章雪落', '第十二章 他來了，她走了', '第5章 你是誰？', '第二章｜素手添香',
              '第 22 章｜調音台上的失控沉淪', '第一卷 風起', '第一卷', '第三卷：雲湧', '第二節 開學', '第十集',
              '第二部 歸來', '第兩卷 雨夜', '第陸回 山谷', '楔子', '番外一｜本源神殿', 'Chapter 3']:
        assert is_heading(t), t
    # a real heading still shows its original; the sentence above no longer gets one
    assert apply('heading', '第一卷 風起', '제1권 바람이 일다') == '제1권 바람이 일다(第一卷 風起)'


# ---------------------------------------------------------------- the 요약집 plan
def _book(arcs=('古代修真', '古代宅鬥', '現代校園'), per=12, ending='【六世歸一】（全書完）', extra=True):
    lines = ['正文卷', '', '楔子', '', '序幕的內容在這裡展開。' * 20, '']
    for arc in arcs:
        for n in range(1, per + 1):
            lines += [f'【{arc}】{n:02d}', '', f'{n:02d}｜{arc}之章{n}', '', (f'{arc}的第{n}章正文，主角虞清嫵在此登場。' * 60), '']
    if ending:
        lines += [ending, '', '大結局的內容，誰和誰最後在一起。' * 80, '']
        if extra:
            lines += ['番外一｜後日談', '', '番外的內容。' * 80, '']
    return '\n'.join(lines)


def test_plan_reads_up_to_the_ending_and_sends_the_table_of_contents(monkeypatch):
    monkeypatch.setattr(bd, 'MIN_CHARS', {'zh': 0, 'ja': 0, 'en': 0})
    p = bd.plan(_book(), 'zh')
    assert p['cut_title'] == '【六世歸一】（全書完）'
    assert '大結局的內容' not in p['samples'] and '番外的內容' not in p['samples']
    assert '六世歸一' not in p['toc'] and '後日談' not in p['toc']
    for arc in ('古代修真', '古代宅鬥', '現代校園'):
        assert arc in p['toc'] and arc in p['samples']
    # two title lines in a row are one entry
    assert '【古代修真】01 01｜古代修真之章1' in p['toc']
    assert len(p['toc']) <= bd.TOC_MAX + 60 and len(p['samples']) <= bd.SAMPLE_CHARS['zh'] + 400


def test_plan_without_a_marked_ending_skips_the_last_part_and_short_books(monkeypatch):
    text = _book(ending='')
    monkeypatch.setattr(bd, 'MIN_CHARS', {'zh': 10 ** 9, 'ja': 10 ** 9, 'en': 10 ** 9})
    assert bd.plan(text, 'zh') is None                       # shorter than MIN_CHARS: [작품 소개] alone
    monkeypatch.setattr(bd, 'MIN_CHARS', {'zh': 0, 'ja': 0, 'en': 0})
    p = bd.plan(text, 'zh')
    last = [ln for ln in text.splitlines() if ln.strip()][-1]
    assert last not in p['samples']
    assert bd.plan(text, 'ko') is None


def test_a_weak_end_mark_counts_only_at_the_very_end(monkeypatch):
    monkeypatch.setattr(bd, 'MIN_CHARS', {'zh': 0, 'ja': 0, 'en': 0})
    lines = [ln for ln in _book(ending='').splitlines() if ln.strip()]
    lines[len(lines) // 2] = '【古代宅鬥】06 （完）'              # an arc's own end in the middle: read on
    heads = bd.heading_indices(lines)
    assert bd.ending_cut(lines, heads) == int(len(lines) * bd.FALLBACK_CUT)


def test_table_of_contents_is_thinned_but_keeps_every_arc():
    titles = [f'【卷{a}】{n:02d} 標題標題標題' for a in range(8) for n in range(1, 60)]
    toc = bd.table_of_contents(titles, 1200)
    assert len(toc) <= 1200 + 40
    for a in range(8):
        assert f'【卷{a}】01' in toc


def test_prompt_fits_the_local_context_and_asks_for_no_ending(monkeypatch):
    from novel_translator.providers.local_llm import LocalLLMProvider as L
    monkeypatch.setattr(bd, 'MIN_CHARS', {'zh': 0, 'ja': 0, 'en': 0})
    p = bd.plan(_book(per=30), 'zh')
    system, user = bd.fit_samples(p, {'虞清嫵': '우청무'}, 'zh', L.estimate_tokens, 9000)
    assert L.estimate_tokens(system) + L.estimate_tokens(user) + bd.ANSWER_TOKENS + 512 <= 9000
    assert 'Never tell the ending' in user and '虞清嫵 = 우청무' in user and 'PLOT' in user
    _, user2 = bd.fit_samples(p, {}, 'zh', L.estimate_tokens, 0, '이미 쓴 소개다.')
    assert '이미 쓴 소개다.' in user2 and 'do not repeat it' in user2


def test_the_shortest_book_with_a_plot_depends_on_the_language():
    # about the same amount of story: Chinese packs the most into a character, English the least
    assert bd.MIN_CHARS == {'zh': 30_000, 'ja': 40_000, 'en': 90_000}
    zh = '\n'.join(['第%d章 標題' % n + '\n' + '他走進房間，看見她坐在窗邊。' * 20 for n in range(1, 130)])
    assert 30_000 < sum(len(x.strip()) for x in zh.splitlines()) < 40_000
    assert bd.plan(zh, 'zh') is not None and bd.plan(zh, 'ja') is None and bd.plan(zh, 'en') is None


def test_parse_answer():
    prose = ('이 소설은 쾌천물이다. ' * 30).strip()
    assert bd.parse_answer(prose) == prose
    assert bd.parse_answer('{"summary": "' + prose + '"}') == prose
    assert bd.parse_answer('짧다.') == ''
    cut = prose + ' 마지막 문장이 잘'
    assert bd.parse_answer(cut).endswith('이다.')


# ---------------------------------------------------------------- result block · refinement
def test_result_boxes_intro_with_file_lines_then_the_plot():
    from novel_translator.book_overview import summary_block, is_info_line, BODY_MAX
    ov = '무협 소설이다.\n\n인물 성별: 가(남)'
    b = summary_block(ov, '원문 정보 · 총 10자', source_name='여섯 번의 생, 한 번의 파계_快穿_誘他破戒.txt')
    assert b == ('[작품 소개]\n무협 소설이다.\n\n파일 이름 · 여섯 번의 생, 한 번의 파계_快穿_誘他破戒.txt\n'
                 '원문 정보 · 총 10자\n[소개 끝]')                          # no plot yet: [작품 소개] alone
    long = ('가나다라마바사. ' * 400).strip()
    d = summary_block(ov, '원문 정보 · 총 10자', source_name='a.txt', digest=long)
    intro, plot = d.split('\n\n[간략 요약]\n')
    assert intro.startswith('[작품 소개]\n무협 소설이다.') and intro.endswith('원문 정보 · 총 10자\n[소개 끝]')
    assert plot.endswith('\n[요약 끝]') and len(plot) > BODY_MAX + 100       # the plot has its own, larger limit
    assert is_info_line('파일 이름 · 여섯 번의 생, 한 번의 파계_快穿_誘他破戒.txt') and not is_info_line('파일 이름 · ')
    assert not is_info_line('그는 파일을 열었다.')
    assert summary_block('', '', source_name='a.txt') == ''              # no overview: no box, as before


def test_old_results_with_one_summary_box_are_still_recognised():
    from novel_translator.book_overview import strip_summary, summary_pids, summary_block
    from novel_translator.chunking import split_paragraphs
    old = '[간략 요약]\n옛 개요다.\n\n원문 정보 · 총 10자\n[요약 끝]\n\n제1장\n\n그가 왔다.'
    assert strip_summary(old) == '제1장\n\n그가 왔다.'
    new = summary_block('개요다.', '원문 정보 · 총 1자', source_name='a.txt', digest='줄거리다. 둘째다.') + '\n\n제1장\n\n그가 왔다.'
    assert strip_summary(new) == '제1장\n\n그가 왔다.'
    for text in (old, new):
        ps = split_paragraphs(text)
        boxed = summary_pids(ps)
        assert boxed and all(p.pid in boxed for p in ps if p.text.startswith('[')) and \
            not any(p.pid in boxed for p in ps if p.text in ('제1장', '그가 왔다.'))


def test_the_refinement_keeps_every_line_of_the_summary_block():
    from novel_translator.chunking import split_paragraphs
    from novel_translator.refinement_runtime import guard_paragraphs
    from novel_translator.book_overview import summary_block
    text = summary_block('긴 요약이다. 둘째 문장이다.', '원문 정보 · 총 10자', source_name='a_快穿.txt') + '\n\n그가 왔다.\n\n그녀가 웃었다.'
    paras = split_paragraphs(text)
    bodies = [p.text.replace('요약', '줄거리').replace('快穿', '쾌천') for p in paras]
    held = guard_paragraphs(paras, bodies, paras)
    boxed = [p.pid for p, b in zip(paras, bodies) if p.text != b and '그가' not in p.text]
    assert boxed and all(held.get(pid) for pid in boxed)
    assert not any(p.pid in held for p in paras if '그가' in p.text or '그녀가' in p.text)


# ---------------------------------------------------------------- the job: requests unchanged
JA = '\n\n'.join(f'第{n}章 はじまり{n}\n\n彼は静かに窓の外を見ていた。雨が降り続いている。番号{n}の話。' for n in range(1, 31))
DIGEST = ('이 책은 비 오는 날의 이야기를 다룬 소설이다. ' * 12).strip()


class DigestEngine:
    name = 'local'
    num_ctx = 14336

    def __init__(self, answer=DIGEST, fail=False):
        self.answer, self.fail, self.calls = answer, fail, []

    def translate(self, request, api_key):
        self.calls.append(request)
        if self.fail:
            raise RuntimeError('engine down')
        return TranslationResponse(self.answer, 'STOP', {})


def _run(tmp: Path, monkeypatch, engines, engine=None, overview='비 오는 날의 소설이다. 주인공이 창밖을 본다.'):
    monkeypatch.setattr(bd, 'MIN_CHARS', {'zh': 0, 'ja': 0, 'en': 0})
    from novel_translator.ui import main_window as mw
    if engine is not None:
        monkeypatch.setattr(mw, '_make_provider', lambda *a, **k: engine)
    tmp.mkdir(parents=True, exist_ok=True)
    provider = ScriptedProvider()
    w, _, events = make_worker(tmp, JA, provider, chunk_limits=(200, 20, 400))
    w.book_overview = overview
    w.digest_engines = engines
    done = []; w.finished_ok.connect(done.append)
    w.run()
    assert done, events
    out = Path(done[0].split('\n')[0])
    return provider, out.read_text(encoding='utf-8-sig').replace('\r\n', '\n'), events


def test_translation_requests_are_byte_for_byte_the_same_with_the_digest(tmp_path, monkeypatch):
    base, text0, _ = _run(tmp_path / 'a', monkeypatch, [])
    engine = DigestEngine()
    with_digest, text1, events = _run(tmp_path / 'b', monkeypatch, [('local', 'local', 'm', 'http://x', {})], engine)
    a = [(r.system_prompt, r.user_prompt) for r in base.requests]
    b = [(r.system_prompt, r.user_prompt) for r in with_digest.requests]
    assert a and a == b                                                   # the translation never sees it
    # one question for the 줄거리, one for the 태그 (v2.9.0.2)
    assert len(engine.calls) == 2 and {c.purpose for c in engine.calls} == {'analysis'}
    assert DIGEST[:20] not in ''.join(x for pair in b for x in pair)
    # result: the file name first, the digest instead of the 작품 개요; the book unchanged
    assert text1.startswith('[작품 소개]\n비 오는 날의 소설이다.') and '\n파일 이름 · novel.txt\n' in text1
    assert '[소개 끝]\n\n[간략 요약]\n이 책은 비 오는 날의' in text1              # the plot under the intro
    assert text0.startswith('[작품 소개]\n비 오는 날의 소설이다.') and '[간략 요약]' not in text0
    from novel_translator.book_overview import strip_summary
    assert strip_summary(text0) == strip_summary(text1)
    assert any('간략 요약(줄거리) 만드는 중' in e for e in events) and any('간략 요약 완료' in e for e in events)


def test_the_saved_digest_is_reused_and_a_failure_keeps_the_overview(tmp_path, monkeypatch):
    engine = DigestEngine()
    _run(tmp_path / 'a', monkeypatch, [('local', 'local', 'm', 'http://x', {})], engine)
    assert len(engine.calls) == 2      # 줄거리 · 태그 (v2.9.0.2)
    # same book, same data folder: no new request
    import shutil
    shutil.rmtree(tmp_path / 'a' / 'out', ignore_errors=True)
    again = DigestEngine()
    worker_mod.DATA_DIR = tmp_path / 'a' / 'data'
    from novel_translator.ui import main_window as mw
    monkeypatch.setattr(mw, '_make_provider', lambda *a, **k: again)
    w, _, _ = make_worker(tmp_path / 'a', JA, ScriptedProvider(), chunk_limits=(200, 20, 400))
    w.book_overview = '개요다.'; w.digest_engines = [('local', 'local', 'm', 'http://x', {})]
    assert w._make_digest() and not again.calls and w._digest_text.startswith('이 책은')
    # an engine that fails: the job still finishes, with the 작품 개요 in the result
    _, text, events = _run(tmp_path / 'c', monkeypatch, [('local', 'local', 'm', 'http://x', {})], DigestEngine(fail=True))
    assert text.startswith('[작품 소개]') and '[간략 요약]' not in text and any('간략 요약을 만들지 못함' in e for e in events)


def test_no_digest_without_engines_overview_or_for_a_short_book(tmp_path, monkeypatch):
    engine = DigestEngine()
    _, text, events = _run(tmp_path / 'a', monkeypatch, [], engine)
    assert not engine.calls and any('간략 요약 건너뜀' in e for e in events) and '[간략 요약]' not in text
    _, text, events = _run(tmp_path / 'b', monkeypatch, [('local', 'local', 'm', 'http://x', {})], engine, overview='')
    assert not engine.calls and not text.startswith('[') and not any('간략 요약' in e for e in events)   # 개요 off: no box, no note
    monkeypatch.setattr(bd, 'MIN_CHARS', {'zh': 10 ** 9, 'ja': 10 ** 9, 'en': 10 ** 9})
    (tmp_path / 'c').mkdir(exist_ok=True)
    w, _, events = make_worker(tmp_path / 'c', JA, ScriptedProvider(), chunk_limits=(200, 20, 400))
    w.book_overview = '개요다.'; w.digest_engines = [('local', 'local', 'm', 'http://x', {})]
    assert not w._make_digest() and not engine.calls and any('짧음' in e for e in events)


def test_a_stop_during_the_digest_still_finishes_the_book(tmp_path, monkeypatch):
    class Slow(DigestEngine):
        def translate(self, request, api_key):
            self.calls.append(request)
            import time
            for _ in range(100):
                if request.cancel and request.cancel():
                    from novel_translator.providers.base import TranslationCancelled
                    raise TranslationCancelled('stop')
                time.sleep(0.01)
            return TranslationResponse(DIGEST, 'STOP', {})
    engine = Slow()
    monkeypatch.setattr(bd, 'MIN_CHARS', {'zh': 0, 'ja': 0, 'en': 0})
    from novel_translator.ui import main_window as mw
    monkeypatch.setattr(mw, '_make_provider', lambda *a, **k: engine)
    w, _, events = make_worker(tmp_path, JA, ScriptedProvider(), chunk_limits=(200, 20, 400))
    w.book_overview = '개요다. 비 오는 날.'; w.digest_engines = [('local', 'local', 'm', 'http://x', {})]
    w.digest_engines = w.digest_engines
    orig = w._make_digest
    def stopping():
        w._stop = True
        return orig()
    w._make_digest = stopping
    done, paused = [], []
    w.finished_ok.connect(done.append); w.paused.connect(lambda *a: paused.append(a))
    w.run()
    assert done and not paused
    assert '개요다' in Path(done[0].split('\n')[0]).read_text(encoding='utf-8-sig')
