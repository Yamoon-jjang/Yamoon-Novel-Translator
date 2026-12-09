"""v2.7.6.1: speech levels kept steady at translation time, a glossary character the table
missed, and the refinement time texts."""
from __future__ import annotations

from novel_translator.speech_check import scene_rows, outliers, keeps_level, sentence_family, SCENE_ROWS_MIN
from novel_translator.speech_levels import missing_people, speaks_count

ROW = {'speaker': '송청서', 'listener': '빙설아', 'level': '하오체', 'note': '형수', 'address': ''}


def test_sentence_families():
    assert sentence_family('그건 걱정하지 마시오.') == 'hao'
    assert sentence_family('내가 도와줄 수도 있어.') == 'low'
    assert sentence_family('삼촌, 무슨 생각을 하세요?') == 'polite'
    assert sentence_family('응.') == ''


def _scene(bad_line, extra=''):
    return {
        1: '"이 길로 가면 되오." 송청서가 앞을 가리키며 말했다.',
        2: '"조금만 더 가면 객잔이 있소." 송청서가 덧붙였다.',
        3: f'"{bad_line}" 송청서가 웃으며 말했다.{extra}',
        4: '"삼촌, 고마워요." 빙설아가 고개를 숙였다.',
    }


def test_a_lone_line_in_another_level_is_found():
    src = {i: '「…」宋青書道。' for i in range(1, 5)}
    assert outliers(src, _scene('내가 도와줄 수도 있어.'), [ROW]) == [(3, dict(ROW, family='hao'))]


def test_scenes_and_lines_left_alone():
    src = {i: '「…」宋青書道。' for i in range(1, 5)}
    assert outliers(src, _scene('그러니 내가 도와줄 수도 있소.'), [ROW]) == []           # already right
    assert outliers(src, _scene('이 멍청한 놈아, 비켜.'), [ROW]) == []                    # insult
    assert outliers({**src, 3: '「滾！」宋青書道。'}, _scene('저리 비켜 있어.'), [ROW]) == []   # heated in the source
    assert outliers(src, _scene('내가 도와줄 수도 있어.'), [dict(ROW, note='어릴 땐 반말')]) == []  # change in the note
    whole = {i: f'"내가 갈게{i}." 송청서가 빙설아에게 말했다.' for i in range(1, 4)}       # the whole scene is 반말
    assert outliers({i: '「…」' for i in whole}, whole, [ROW]) == []
    two = [ROW, dict(ROW, listener='황용')]
    both = {**_scene('내가 도와줄 수도 있어.'), 5: '황용이 웃었다.'}               # two partners in the chunk
    assert outliers({i: '「…」' for i in both}, both, two) == []


def test_keeps_level():
    assert keeps_level('"그건 내가 하겠소." 송청서가 말했다.', '송청서', 'hao')
    assert not keeps_level('"그건 내가 할게." 송청서가 말했다.', '송청서', 'hao')


def test_scene_rows_only_for_a_large_table():
    small = [ROW]
    assert scene_rows(small, {'冰雪兒': '빙설아'}, '甲乙丙') == small
    big = [dict(ROW, listener=f'인물{i}') for i in range(SCENE_ROWS_MIN)] + [ROW,
           {'speaker': '나', 'listener': '엄마', 'level': '반말', 'note': '', 'address': ''}]
    terms = {'宋青書': '송청서', '冰雪兒': '빙설아', **{f'人{i}': f'인물{i}' for i in range(SCENE_ROWS_MIN)}}
    got = scene_rows(big, terms, '宋青書看著冰雪兒。')
    assert ROW in got and {'speaker': '나', 'listener': '엄마', 'level': '반말', 'note': '', 'address': ''} in got
    assert all(r['listener'] in ('빙설아', '엄마') for r in got)
    got2 = scene_rows(big, terms, '宋青書看著她。', prev_korean='빙설아가 웃었다.')   # named just before
    assert ROW in got2


def _book():
    lines = []
    for i in range(400):
        lines.append('　' * 600)
        lines.append(f'「叔叔，你在想什麼？」冰雪兒問道。金國的軍隊來了。{i}')
        lines.append(f'「沒什麼。」宋青書笑道。{i}')
    return '\n'.join(lines)


def test_a_glossary_character_outside_the_roster_is_found_and_a_country_is_not():
    src = _book()
    assert speaks_count(src, '冰雪兒') >= 3 and speaks_count(src, '金國') == 0
    rows = [{'speaker': '송청서', 'listener': '황용', 'level': '반말', 'note': '', 'address': ''}]
    roster = {'宋青書': '송청서', '黃蓉': '황용'}
    glossary = {**roster, '冰雪兒': '빙설아', '冰雪儿': '빙설아', '金國': '금국'}
    got = missing_people(rows, src, roster, glossary=glossary)
    assert got == [('冰雪兒', '빙설아')]


def test_speech_fix_uses_the_new_line_only_when_it_keeps_the_level():
    from types import SimpleNamespace
    from novel_translator.chunking import Chunk, Paragraph
    from novel_translator.ui.worker import TranslationWorker as W
    from test_v2754_final_check import _Sig
    ko = _scene('내가 도와줄 수도 있어.')
    c = Chunk(0, [Paragraph(i, '「…」宋青書道。') for i in ko], 100)
    text = '\n\n'.join(f'<P{k:06d}>\n{v}' for k, v in ko.items())
    w = W.__new__(W)
    w.speech_table = [ROW]; w.profile = SimpleNamespace(source_language='zh'); w.issue = _Sig()
    w._chunk_label = '청크 1'; w._chunk_exclusions = []; w._pending_traces = []; w._para_text = {}
    w._down = {}; w._benched = {}; w.context_chars = 3000
    w._roll_context = lambda prev, text, n: text
    answers = ['"그러니 내가 도와주겠소." 송청서가 웃으며 말했다.']
    w._translate_with_engines = lambda engines, work, ctx: (f'<P{work.paragraphs[0].pid:06d}>\n' + answers[0],)
    out = w._speech_fix(c, text, [], '')
    assert '도와주겠소' in out and '도와줄 수도 있어' not in out and w._speech_override is None
    answers[0] = '"내가 도와줄게." 송청서가 웃으며 말했다.'                      # still the wrong level
    assert w._speech_fix(c, text, [], '') == text


def test_ranking_by_talk_with_the_hero_and_a_country_in_the_roster_is_left_out():
    from novel_translator.speech_levels import fill_asks, hero_source
    lines = []
    for i in range(300):
        lines.append('　' * 700)
        lines.append(f'「叔叔。」冰雪兒問道。宋青書笑道。{i}')          # 빙설아 talks with the hero
        lines.append(f'「走。」路人甲說道。金國大軍。{i}')                 # named as often, never with him
        lines.append(f'「嗯。」路人甲說道。{i}')
    src = '\n'.join(lines)
    rows = [{'speaker': '송청서', 'listener': '황용', 'level': '반말', 'note': '', 'address': ''}]
    roster = {'宋青書': '송청서', '金國': '금국', '路人甲': '행인갑'}
    glossary = {**roster, '冰雪兒': '빙설아'}
    hero = hero_source(rows, glossary, src)
    assert hero == '宋青書'
    got = missing_people(rows, src, roster, glossary=glossary, hero=hero, limit=1)
    assert got[0] == ('冰雪兒', '빙설아') and ('金國', '금국') not in got
    assert fill_asks('가' * 3_000_000) == 5 and fill_asks('가' * 1_000_000) == 4 and fill_asks('가') == 3


def test_a_character_with_no_row_after_the_groups_is_asked_alone_once():
    from novel_translator.ui.main_window import SpeechExtractThread as T
    t = T.__new__(T)
    t._cancel_requested = False
    t.isInterruptionRequested = lambda: False
    calls = []

    def fill(rows, single=False):
        calls.append(single)
        return [('묶음', ('s', 'u'), ('ls', 'lu'))] if not single else [('다시', ('s', 'u'), ('ls', 'lu'))]
    t.fill = fill
    answers = iter([[], [{'speaker': '송청서', 'listener': '빙설아', 'level': '하오체', 'note': '', 'address': ''}]])
    rows = [{'speaker': '송청서', 'listener': '황용', 'level': '반말', 'note': '', 'address': ''}]
    new, n = t._fill_missing(list(rows), lambda *a: next(answers), {})
    assert calls == [False, True] and n == 1 and new[-1]['listener'] == '빙설아'


from test_alpha17 import qt_app, sandbox, _window  # noqa: E402,F401


def test_speech_rows_sort_by_speaker_and_listener(qt_app, sandbox, monkeypatch):
    w = _window(monkeypatch)
    w._set_speech_rows([{'speaker': '하청청', 'listener': '송청서', 'level': '반말', 'note': '', 'address': ''},
                        {'speaker': '가벽', 'listener': '황용', 'level': '해요체', 'note': '메모', 'address': '언니'}])
    w._sort_speech_rows(0)
    rows = w._speech_rows()
    assert [r['speaker'] for r in rows] == ['가벽', '하청청'] and rows[0]['address'] == '언니' and rows[0]['level'] == '해요체'
    w._sort_speech_rows(0)
    assert [r['speaker'] for r in w._speech_rows()] == ['하청청', '가벽']
