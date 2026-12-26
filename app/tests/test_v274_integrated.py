"""v2.7.4 통합 보완:
2. 간체·번체만 다른 같은 이름은 '한글 이름 겹침'이 아니고, 번체 문단도 간체 용어집 항목을 받는다.
5. 긴 이름이 짧은 이름보다 먼저 전달되고, 확정된 긴 이름 안에서만 나오는 공용 용어는 끌려오지 않는다.
7·3·4. 작품 개요(결말 제외)·인물 성별·말투표 호칭 칸·여러 표본 다수결·중일 후보 예문.
6. 중국에만 있는 고유명사는 중국식 이름(한글)으로.
1. 작품 제목은 한글(원문), 작가는 원문 — 결과에만, 재정비는 그대로 둔다.
"""
from __future__ import annotations
import json
from pathlib import Path

import pytest

from novel_translator.chunking import Paragraph as P


# ---------------------------------------------------------------- 2. 간체·번체
def test_simplified_and_traditional_spellings_are_not_a_collision():
    from novel_translator.term_extraction import korean_collisions
    terms = {'陆沉星': '육침성', '陸沉星': '육침성', '苏见雪': '소견설', '蘇見雪': '소견설'}
    assert korean_collisions(terms) == []
    # a real collision is still found
    assert korean_collisions({'Susan': '스잔', 'Suzanne': '스잔', '陆沉星': '육침성', '陸沉星': '육침성'}) == [('스잔', ['Susan', 'Suzanne'])]


def test_a_traditional_paragraph_gets_the_simplified_glossary_entry():
    from novel_translator.prompting import relevant_terms
    terms = {f'人物{i}号': f'인물{i}' for i in range(90)}
    terms.update({'苏见雪': '소견설', '陆沉星': '육침성'})
    got = relevant_terms(terms, '蘇見雪看著他。')
    assert got.get('苏见雪') == '소견설' and '陆沉星' not in got


def test_conversion_is_for_comparing_only():
    from novel_translator.zh_variants import to_simplified, has_traditional
    assert to_simplified('陸沉星 蘇見雪') == '陆沉星 苏见雪'
    assert has_traditional('蘇') and not has_traditional('苏') and not has_traditional('육침성')


# ---------------------------------------------------------------- 5. 짧은/긴 이름 순서
def test_longer_names_are_listed_before_the_shorter_names_inside_them():
    from novel_translator.prompting import relevant_terms, build_user_prompt
    terms = {'林雨': '린위', '赵敏': '조민', '林雨晴': '임우청'}
    got = relevant_terms(terms, '林雨晴和林雨')
    assert list(got)[0] == '林雨晴' and list(got).index('林雨晴') < list(got).index('林雨')
    prompt = build_user_prompt('<P000001>\n林雨晴', got)
    assert prompt.index('林雨晴 => 임우청') < prompt.index('林雨 => 린위')
    # no name inside another: the user's order is kept exactly
    plain = {'赵敏': '조민', '林雨': '린위'}
    assert list(relevant_terms(plain, 'x')) == ['赵敏', '林雨']


def test_a_shared_entry_found_only_inside_a_confirmed_longer_name_is_not_pulled_in():
    from novel_translator.term_extraction import prepare_candidates
    src = ('林雨晴说道。' * 10) + ('小葵笑了。' * 8)
    _c, earlier, _o = prepare_candidates(src, 'zh', {'雨晴': '우청', '小葵': '샤오쿠이'}, {'林雨晴': '임우청'})
    assert '雨晴' not in earlier and earlier.get('小葵') == '샤오쿠이'
    # without the longer name confirmed, nothing changes
    _c, earlier, _o = prepare_candidates(src, 'zh', {'雨晴': '우청'}, {})
    assert '雨晴' in earlier


# ---------------------------------------------------------------- 3. 호칭
NAMES = {'陆沉星': '육침성', '苏见雪': '소견설'}


def test_the_table_reads_the_address_column():
    from novel_translator.speech_levels import parse_table
    rows = parse_table('{"pairs":[{"speaker":"육침성","listener":"소견설","level":"반말","relation":"남매","address":"누나"}]}', NAMES)
    assert rows == [{'speaker': '육침성', 'listener': '소견설', 'level': '반말', 'note': '남매', 'address': '누나'}]
    rows = parse_table('육침성\t소견설\t반말\t남매\t누나', NAMES)
    assert rows[0]['address'] == '누나'
    # an old four-column answer still works, without an address
    assert parse_table('육침성\t소견설\t반말\t남매', NAMES)[0]['address'] == ''
    # "none" or the listener's own name is not an address
    assert parse_table('육침성\t소견설\t반말\t남매\t없음', NAMES)[0]['address'] == ''
    assert parse_table('육침성\t소견설\t반말\t남매\t소견설', NAMES)[0]['address'] == ''


def test_the_address_follows_the_speakers_gender_but_titles_stay():
    from novel_translator.speech_levels import address_for_gender, apply_genders
    assert address_for_gender('언니', 'male') == '누나' and address_for_gender('단단 언니', 'male') == '단단 누나'
    assert address_for_gender('누나', 'female') == '언니' and address_for_gender('형', 'female') == '오빠'
    assert address_for_gender('사형', 'female') == '사형' and address_for_gender('사형님', 'female') == '사형님'
    rows = [{'speaker': '육침성', 'listener': '소견설', 'level': '반말', 'note': '', 'address': '언니'}]
    assert apply_genders(rows, {'육침성': 'male'})[0]['address'] == '누나'
    assert apply_genders(rows, {})[0]['address'] == '언니'


def test_the_instruction_fixes_the_address_for_the_whole_book():
    from novel_translator.speech_levels import render_instruction
    rows = [{'speaker': '육침성', 'listener': '소견설', 'level': '반말', 'note': '남매', 'address': '언니'}]
    text = render_instruction(rows, {'육침성': 'male'}, mode='fixed')
    assert '육침성 → 소견설: 반말, 호칭 누나, 남매' in text
    assert 'matching source meaning' in text and 'Keep it consistent' in text
    model = render_instruction(rows, {'육침성': 'male'}, mode='model')
    assert '육침성 → 소견설: 호칭 누나' in model and '반말' not in model and '남매' not in model
    old = render_instruction([{'speaker': '육침성', 'listener': '소견설', 'level': '반말', 'note': '남매'}], mode='fixed')
    assert '호칭' not in old and '- 육침성 → 소견설: 반말, 남매' in old


def test_several_samples_vote_and_keep_every_pair():
    from novel_translator.speech_levels import vote_rows
    a = [{'speaker': 'A', 'listener': 'B', 'level': '반말', 'note': '남매', 'address': '누나'}]
    b = [{'speaker': 'A', 'listener': 'B', 'level': '해요체', 'note': '', 'address': ''},
         {'speaker': 'B', 'listener': 'A', 'level': '반말', 'note': '', 'address': ''}]
    rows, voted = vote_rows([a, b, a])
    assert voted == 1 and rows[0]['level'] == '반말' and rows[0]['address'] == '누나' and len(rows) == 2
    rows, _ = vote_rows([b, a])       # a tie: the earlier part of the book, the address of any sample
    assert rows[0]['level'] == '해요체' and rows[0]['address'] == '누나'


def test_genders_go_into_the_speech_question():
    from novel_translator.speech_levels import build_prompts, add_genders
    s, u = build_prompts('“姐，你来了。”', NAMES, 'zh')
    assert add_genders(u, {}) == u
    g = add_genders(u, {'육침성': 'male', '소견설': 'female'})
    assert '[CHARACTER GENDERS' in g and '- 육침성: male' in g and g.index('[CHARACTER GENDERS') < g.index('[KOREAN SPEECH LEVELS]')
    assert '호칭' in u


# ---------------------------------------------------------------- 7. 작품 개요
def test_the_overview_never_reads_the_last_part_of_the_book():
    from novel_translator.book_overview import sample_text
    lines = [f'第{i}段 普通的叙述。' for i in range(1000)] + ['结局：主角死了。'] * 5
    sample = sample_text('\n'.join(lines), 'zh')
    assert '结局' not in sample and '第0段' in sample and len(sample) <= 5900


def test_the_overview_answer_text_and_genders():
    from novel_translator.book_overview import parse_answer, compose, split, render_instruction
    body = '현대 도시를 배경으로 한 로맨스 소설이다. 육침성과 소견설은 어릴 때부터 함께 자란 사이다. ' * 3
    raw = json.dumps({'overview': body, 'characters': [{'name': '육침성', 'gender': 'male'},
                                                        {'name': '苏见雪', 'gender': '여'}, {'name': '없는사람', 'gender': 'male'}]},
                     ensure_ascii=False)
    res = parse_answer('```json\n' + raw + '\n```', NAMES)
    assert res['genders'] == {'육침성': 'male', '소견설': 'female'} and res['overview'].startswith('현대 도시')
    text = compose(res['overview'], res['genders'])
    assert text.endswith('인물 성별: 육침성(남), 소견설(여)')
    # the gender line may be changed by hand
    assert split(text.replace('소견설(여)', '소견설 남'))[1] == {'육침성': 'male', '소견설': 'male'}
    out = render_instruction(text)
    assert 'BOOK OVERVIEW (reference only' in out and 'CHARACTER GENDERS' in out and '인물 성별' not in out
    assert parse_answer('{"overview": "짧음"}', NAMES) is None and parse_answer('not json', NAMES) is None


def test_the_overview_goes_with_requests_but_never_into_the_job_identity():
    from novel_translator.language_options import prompt_instructions
    from novel_translator.book_overview import OVERVIEW_KEY
    from novel_translator.speech_levels import SPEECH_KEY
    rows = [{'speaker': '육침성', 'listener': '소견설', 'level': '반말', 'note': '', 'address': '언니'}]
    text = '무협 소설이다. ' * 20 + '\n\n인물 성별: 육침성(남)'
    out = '\n'.join(prompt_instructions({OVERVIEW_KEY: text, SPEECH_KEY: rows}))
    assert 'BOOK OVERVIEW' in out and '육침성 → 소견설: 호칭 누나' in out
    assert prompt_instructions({}) == [] and 'BOOK OVERVIEW' not in '\n'.join(prompt_instructions({SPEECH_KEY: rows}))


def test_the_worker_sends_the_overview_without_changing_the_job(tmp_path):
    from novel_translator.ui import worker as wm
    from novel_translator.profiles import ProfileManager
    from novel_translator.chunking import split_paragraphs, mark_translatable, make_chunks
    from novel_translator.book_overview import OVERVIEW_KEY
    prof = ProfileManager().set_active('zh-ko')
    text = '他来了。\n\n她笑了。'
    ps = mark_translatable(split_paragraphs(text), 'zh'); cs = make_chunks(ps, 'zh', 800, 1, 4000)
    src = tmp_path / 'a.txt'; src.write_text(text, encoding='utf-8')
    a = wm.TranslationWorker(src, text.encode(), prof, cs, 'm', [], {}, 'balanced', tmp_path / 'o', all_paragraphs=ps)
    b = wm.TranslationWorker(src, text.encode(), prof, cs, 'm', [], {}, 'balanced', tmp_path / 'o', all_paragraphs=ps,
                             book_overview='무협 소설이다.')
    assert a._fingerprint() == b._fingerprint() and a._settings_key() == b._settings_key()
    assert OVERVIEW_KEY in b._request_language_options() and OVERVIEW_KEY not in a._request_language_options()


def test_overview_store_keeps_text_per_book(tmp_path):
    from novel_translator.book_overview import OverviewStore
    st = OverviewStore(tmp_path)
    st.put('a', '개요 A'); st.put('b', '개요 B')
    assert OverviewStore(tmp_path).get('a') == '개요 A' and st.get('b') == '개요 B'
    st.put('a', ''); assert st.get('a') == ''


# ---------------------------------------------------------------- 4. 중일 후보 예문
def test_cjk_candidates_get_a_short_piece_of_the_book_for_the_local_model():
    from novel_translator.term_extraction import cjk_candidate_contexts, build_prompts
    text = '那天，陆沉星推开门，看见苏见雪坐在窗边。' * 3
    ctx = cjk_candidate_contexts(text, [('陆沉星', 3), ('不存在', 1)])
    assert '陆沉星' in ctx['陆沉星'] and '不存在' not in ctx and len(ctx['陆沉星']) <= 3 + 2 * 16
    _s, plain = build_prompts([('陆沉星', 3)], 'zh')
    _s, local = build_prompts([('陆沉星', 3)], 'zh', contexts=ctx)
    assert 'EXAMPLE USE' not in plain and 'EXAMPLE USE' in local and local.startswith(plain.split('\n\nReturn')[0][:20])


# ---------------------------------------------------------------- 6. 중국 고유명사
def test_china_only_names_stay_chinese_without_changing_the_job():
    from novel_translator.profiles import ProfileManager
    from novel_translator.lexical_guidance import relevant_guidance
    from novel_translator.language_options import prompt_instructions, CHINA_NAMES_KEY
    prof = ProfileManager().set_active('zh-ko')
    g = relevant_guidance(prof, '他在百度上搜了火锅店，又刷了抖音，发了红包。')
    assert g.get('百度') == '바이두' and g.get('火锅') == '훠궈' and g.get('抖音', '').startswith('더우인')
    assert g.get('红包', '').startswith('홍바오') and '축의금 봉투(문맥)' not in g.get('红包', '')
    rule = '\n'.join(prompt_instructions({CHINA_NAMES_KEY: True}))
    assert '抖音 → 더우인' in rule and 'Never replace them with a Korean counterpart' in rule
    # the built-in profile is untouched: books in progress keep their job (test_v252 pins the hashes)
    assert '抖音' in prof.lexical_guidance and prof.lexical_guidance['抖音'] == '틱톡(더우인)'


def test_the_rule_goes_only_with_chinese_books(tmp_path):
    from novel_translator.ui import worker as wm
    from novel_translator.profiles import ProfileManager
    from novel_translator.chunking import split_paragraphs, mark_translatable, make_chunks
    from novel_translator.language_options import CHINA_NAMES_KEY
    for pid, lang, text, want in (('zh-ko', 'zh', '他来了。', True), ('ja-ko', 'ja', '彼は来た。', False), ('en-ko', 'en', 'He came.', False)):
        prof = ProfileManager().set_active(pid)
        ps = mark_translatable(split_paragraphs(text), lang); cs = make_chunks(ps, lang, 800, 1, 4000)
        w = wm.TranslationWorker(tmp_path / 'a.txt', text.encode(), prof, cs, 'm', [], {}, 'balanced', tmp_path / 'o', all_paragraphs=ps)
        assert (CHINA_NAMES_KEY in w._request_language_options()) is want and CHINA_NAMES_KEY not in w.language_options


# ---------------------------------------------------------------- 1. 제목·작가
def test_title_and_author_lines_show_the_original():
    from novel_translator.front_matter import front_labels, apply, is_marked_line
    ps = [P(1, '《陆沉星传》'), P(2, '作者：陆沉'), P(3, '内容简介：这是一个故事。'), P(4, '第一章 开始'), P(5, '第二天，他走了。')]
    labels = front_labels(ps)
    assert labels == {1: 'title', 2: 'author', 4: 'heading'}   # v2.7.7.0: chapter headings too
    assert apply('title', '《陆沉星传》', '육침성전') == '육침성전(陆沉星传)'
    assert apply('author', '作者：陆沉', '작가: 육침') == '작가: 陆沉'
    assert apply('author', 'By Stephen King', '스티븐 킹 지음') == '작가: Stephen King'
    assert is_marked_line('육침성전(陆沉星传)', 1) and is_marked_line('작가: 陆沉', 2)
    assert not is_marked_line('육침성전(陆沉星传)', 500)


def test_no_title_is_invented():
    from novel_translator.front_matter import front_labels, is_heading
    assert front_labels([P(1, '三年后'), P(2, '他回来了。' * 40)]) == {}              # a story's first line
    assert front_labels([P(1, '第101章 再会'), P(2, '正文。')]) == {1: 'heading'}      # a later file: its heading only (v2.7.7.0)
    assert front_labels([P(1, '他推开门，走了进去。'), P(2, '第一章')]) == {2: 'heading'}  # a sentence is no title
    assert not is_heading('Part of me wanted to run.') and not is_heading('第二天早上') and is_heading('Chapter 12')


def test_the_result_file_shows_the_original_title_only_for_novels(tmp_path):
    from novel_translator.rendering import render_snapshot
    from novel_translator.chunking import split_paragraphs
    from novel_translator.front_matter import front_labels
    text = '《陆沉星传》\n\n作者：陆沉\n\n第一章 开始\n\n他来了。'
    ps = split_paragraphs(text)
    tr = '\n'.join(f'<P{p.pid:06d}>\n{k}' for p, k in zip(ps, ['《육침성전》', '작가: 육침', '제1장 시작', '그가 왔다.']))
    rows = [{'chunk_index': 0, 'status': 'COMPLETED', 'translation': tr, 'source_text': '\n'.join(f'<P{p.pid:06d}>' for p in ps),
             'error_type': None, 'error_message': None}]
    src = tmp_path / 'b.txt'; src.write_text(text, encoding='utf-8')
    out, *_ = render_snapshot([], rows, src, tmp_path / 'o1', tmp_path / 'x', ps, front=front_labels(ps), owners_root=tmp_path)
    got = Path(out).read_text(encoding='utf-8-sig')
    assert '《육침성전》(陆沉星传)' in got and '작가: 陆沉' in got and '제1장 시작' in got and '그가 왔다.' in got
    out2, *_ = render_snapshot([], rows, tmp_path / 'c.txt', tmp_path / 'o2', tmp_path / 'x', ps, owners_root=tmp_path)
    plain = Path(out2).read_text(encoding='utf-8-sig')
    assert '陆沉' not in plain and '《육침성전》' in plain


def test_the_refinement_keeps_the_marked_lines():
    from novel_translator.refinement_runtime import paragraph_guard, refinement_prompt, _residue_paragraphs
    assert paragraph_guard('육침성전(陆沉星传)', '육침성전', 1) == '원문 병기 제목'
    assert paragraph_guard('그는 웃었다.', '그가 웃었다.', 1) in ('', '소제목·짧은 줄')
    ps = [P(1, '육침성전(陆沉星传)'), P(2, '작가: 陆沉'), P(3, '그는 李를 보았다.')]
    _s, user = refinement_prompt(ps)
    assert '陆沉星传' not in user.split('교정 대상:')[0] and '李' in user.split('교정 대상:')[0]
    assert _residue_paragraphs(ps) == 1


# ---------------------------------------------------------------- the window
from novel_translator.providers.base import TranslationResponse  # noqa: E402
from novel_translator.ui import main_window as ui  # noqa: E402
from test_alpha17 import _window, _wait, qt_app, sandbox  # noqa: F401,E402

BOOK_NAMES = {'陆沉星': '육침성', '苏见雪': '소견설'}
_LINES = []
for i in range(150):
    _LINES += ['陆沉星看着苏见雪，慢慢地说道。', '“姐，我们明天一起去城里看看吧，好不好？”', '苏见雪笑了笑。']
BOOK = '《陆沉星传》\n\n作者：陆沉\n\n第一章 开始\n\n' + '\n\n'.join(_LINES)
OVERVIEW = json.dumps({'overview': '현대 도시를 배경으로 한 가족 소설이다. 육침성은 누나 소견설과 함께 산다. ' * 4,
                       'characters': [{'name': '육침성', 'gender': 'male'}, {'name': '소견설', 'gender': 'female'}]},
                      ensure_ascii=False)
TABLE = '육침성\t소견설\t반말\t남매\t언니\n소견설\t육침성\t반말\t남매\t'


def _fake_worker(started):
    from PySide6.QtCore import QThread, Signal

    class FakeWorker(QThread):
        progress = Signal(int, int, str); failed = Signal(str); paused = Signal(str, bool); finished_ok = Signal(str)
        result_ready = Signal(str, str, int); key_disabled = Signal(str, str, str); issue = Signal(str); api_state = Signal(str)

        def __init__(self, source_path, raw, profile, chunks, model, keys, terms, mode, out_dir, *a, **k):
            super().__init__(k.get('parent')); self.source_path = source_path; self.out_dir = Path(out_dir)
            self.final_context = ''; self.pause_kind = ''; self.terms = dict(terms); self.usage_totals = {}
            self.restart_existing = bool(k.get('restart_existing')); self.kw = k; started.append(self)

        def _cost(self, row, failed_only=False): return 0.1
        def stop(self): pass

        def run(self):
            self.out_dir.mkdir(parents=True, exist_ok=True)
            out = self.out_dir / (self.source_path.stem + '.ko.txt'); out.write_text('번역', encoding='utf-8')
            self.result_ready.emit('completed', str(out), 0); self.finished_ok.emit(str(out))
    return FakeWorker


@pytest.mark.overview
def test_the_overview_is_made_with_the_speech_table_and_used(qt_app, sandbox, monkeypatch):
    root, cfg = sandbox
    app_cfg = json.loads((cfg / 'app.json').read_text(encoding='utf-8'))
    app_cfg['auto_extract_terms'] = False; app_cfg['auto_speech_table'] = True
    (cfg / 'app.json').write_text(json.dumps(app_cfg, ensure_ascii=False), encoding='utf-8')
    started = []
    monkeypatch.setattr(ui, 'TranslationWorker', _fake_worker(started))
    w = _window(monkeypatch)
    monkeypatch.setattr(ui.QMessageBox, 'warning', lambda *a, **k: None)
    calls = []

    class Prov:
        def __init__(self, pid): self.pid = pid

        def translate(self, req, secret):
            calls.append((req.system_prompt, req.user_prompt))
            if 'Korean introduction' in req.system_prompt:
                return TranslationResponse(OVERVIEW, 'STOP', {})
            return TranslationResponse(TABLE, 'STOP', {})
    monkeypatch.setattr(ui, '_make_provider', lambda pid, *a, **k: Prov(pid))
    monkeypatch.setattr(w, '_extraction_engines', lambda purpose='speech': [('gemini', 'k', 'm', '', None)])
    p = root / 'book.txt'; p.write_text(BOOK, encoding='utf-8')
    w._open_txt_path(str(p)); w._apply_profile('zh-ko')
    from PySide6.QtWidgets import QTableWidgetItem
    for a, b in BOOK_NAMES.items():
        r = w.term_table.rowCount(); w.term_table.insertRow(r)
        w.term_table.setItem(r, 0, QTableWidgetItem(a)); w.term_table.setItem(r, 1, QTableWidgetItem(b))
    try:
        w.start_translation()
        assert _wait(qt_app, lambda: bool(started) and not w._extracting(), 15)
        assert 'Korean introduction' in calls[0][0]                     # the overview first
        speech = [u for s, u in calls if 'Korean introduction' not in s]
        assert speech and all('- 육침성: male' in u for u in speech)  # its genders go into the table question
        rows = w._speech_rows()
        first = next(r for r in rows if r['speaker'] == '육침성')
        assert first['address'] == '누나'                              # corrected in the table by the overview's gender …
        overview = w.overview_box.toPlainText()
        assert '가족 소설' in overview and overview.endswith('인물 성별: 육침성(남), 소견설(여)')
        sent = started[0].kw.get('book_overview', '')
        assert '가족 소설' in sent
        from novel_translator.language_options import prompt_instructions
        from novel_translator.book_overview import OVERVIEW_KEY
        from novel_translator.speech_levels import SPEECH_KEY
        text = '\n'.join(prompt_instructions({OVERVIEW_KEY: sent, SPEECH_KEY: rows}))
        assert '육침성 → 소견설: 호칭 누나' in text                 # default model mode keeps the supported address
        assert '육침성 → 소견설: 반말' not in text
        assert '작품 개요 · 만듦' in w.error_view.toPlainText()
        # a second start does not ask for the overview again
        n = len(calls)
        _wait(qt_app, lambda: not (w.worker and w.worker.isRunning()), 5)
        w.start_translation()
        assert _wait(qt_app, lambda: len(started) == 2, 10)
        assert not any('Korean introduction' in s for s, _u in calls[n:])
    finally:
        _wait(qt_app, lambda: not (w.worker and w.worker.isRunning()), 15)   # closing during a job asks a question nobody answers here
        w.close()


# ---------------------------------------------------------------- folder runs with the overview
from test_v258_folder_terms_speech import world, book, _new_window, _open_folder, _run, _jobs, _no_double_translation  # noqa: F401,E402


def _overview_world(world):
    """The scripted AI answers the 작품 개요 question with the book's own names."""
    orig = world.analysis
    world.overview_calls = []
    world.sent_overviews = []
    orig_translate = world.translate

    def translate(request, api_key):
        import re as _re
        m = _re.search(r'BOOK OVERVIEW[^\n]*\n(\S+) 의 이야기다', request.user_prompt)
        with world.lock:
            world.sent_overviews.append((world.current, m.group(1) if m else ''))
        return orig_translate(request, api_key)
    world.translate = translate

    def analysis(req):
        if 'reader tags' in req.system_prompt:      # 태그 (v2.9.0.2): not a speech table request
            return TranslationResponse('#현대 #일상 #가족', 'STOP', {})
        if 'Korean introduction' in req.system_prompt:
            with world.lock:
                world.overview_calls.append(world.current)
            names = [ko for ko in dict.fromkeys(world.render.values()) if f'= {ko}' in req.user_prompt]
            body = f'{world.current} 의 이야기다. ' + '현대 도시를 배경으로 한 소설이다. ' * 6
            return TranslationResponse(json.dumps({'overview': body, 'characters': [{'name': n, 'gender': 'male'} for n in names]},
                                                  ensure_ascii=False), 'STOP', {})
        return orig(req)
    world.analysis = analysis


@pytest.mark.overview
def test_independent_books_each_get_their_own_overview(qt_app, world, monkeypatch):
    _overview_world(world)
    books = world.root / 'books'; books.mkdir()
    (books / '1_A.txt').write_text(book(['林雨', '苏晴', '李明'], 'A'), encoding='utf-8')
    (books / '2_B.txt').write_text(book(['赵敏', '陈屿'], 'B'), encoding='utf-8')
    w = _new_window(world, monkeypatch)
    try:
        _open_folder(w, books)
        assert _run(qt_app, w) == 'done'
        assert world.overview_calls == ['1_A.txt', '2_B.txt']
        assert world.speech_calls == ['1_A.txt', '2_B.txt']           # the table is still made once per book
        assert not world.asked, world.asked
        _no_double_translation(world)
        stored = [v['text'] for v in w.overview_store._load().values()]
        for name, other in (('1_A.txt', '2_B.txt'), ('2_B.txt', '1_A.txt')):
            mine = [t for t in stored if name in t]
            assert len(mine) == 1 and other not in mine[0], 'each book keeps its own overview'
        assert any('작품 개요' in line for line in w.error_view.toPlainText().splitlines())
        # every translation request of a book carries that book's overview, never the other's
        assert world.sent_overviews and all(f == o for f, o in world.sent_overviews), world.sent_overviews[:5]
    finally:
        w.close()


@pytest.mark.overview
def test_continuous_files_make_one_overview(qt_app, world, monkeypatch):
    _overview_world(world)
    books = world.root / 'books'; books.mkdir()
    (books / '1.txt').write_text(book(['林雨', '苏晴'], 'X'), encoding='utf-8')
    (books / '2.txt').write_text(book(['林雨', '苏晴', '王强'], 'Y'), encoding='utf-8')
    w = _new_window(world, monkeypatch)
    try:
        _open_folder(w, books, 'continuous')
        assert _run(qt_app, w) == 'done'
        assert world.overview_calls == ['1.txt'], 'a later file of the same book uses the first overview'
        assert {o for _f, o in world.sent_overviews} == {'1.txt'} and {f for f, _o in world.sent_overviews} == {'1.txt', '2.txt'}
        assert not world.asked, world.asked
        _no_double_translation(world)
    finally:
        w.close()


@pytest.mark.overview
def test_the_overview_can_be_switched_off_in_the_advanced_settings(qt_app, sandbox, monkeypatch):
    root, cfg = sandbox
    app_cfg = json.loads((cfg / 'app.json').read_text(encoding='utf-8'))
    assert app_cfg.get('book_overview', True) is True                 # on by default
    app_cfg.update(auto_extract_terms=False, auto_speech_table=True, book_overview=False)
    (cfg / 'app.json').write_text(json.dumps(app_cfg, ensure_ascii=False), encoding='utf-8')
    started = []
    monkeypatch.setattr(ui, 'TranslationWorker', _fake_worker(started))
    w = _window(monkeypatch)
    monkeypatch.setattr(ui.QMessageBox, 'warning', lambda *a, **k: None)
    calls = []

    class Prov:
        def __init__(self, pid): pass
        def translate(self, req, secret):
            calls.append(req.system_prompt)
            return TranslationResponse(TABLE, 'STOP', {})
    monkeypatch.setattr(ui, '_make_provider', lambda pid, *a, **k: Prov(pid))
    monkeypatch.setattr(w, '_extraction_engines', lambda purpose='speech': [('gemini', 'k', 'm', '', None)])
    p = root / 'book.txt'; p.write_text(BOOK, encoding='utf-8')
    w._open_txt_path(str(p)); w._apply_profile('zh-ko')
    from PySide6.QtWidgets import QTableWidgetItem
    for a, b in BOOK_NAMES.items():
        r = w.term_table.rowCount(); w.term_table.insertRow(r)
        w.term_table.setItem(r, 0, QTableWidgetItem(a)); w.term_table.setItem(r, 1, QTableWidgetItem(b))
    for _ in range(5): qt_app.processEvents()
    w.overview_store.put(w._overview_key(), '이미 만든 개요다. ' * 20)
    try:
        w._sync_overview_option()
        assert not w.overview_generate.isVisibleTo(w) and '꺼짐' in w._overview_title.text()
        w.start_translation()
        assert _wait(qt_app, lambda: bool(started) and not w._extracting(), 15)
        assert calls and not any('Korean introduction' in s for s in calls)     # not made
        assert started[0].kw.get('book_overview', '') == ''                     # not sent
        assert w.overview_store.get(w._overview_key())                          # nor deleted
    finally:
        w.close()


def test_the_advanced_settings_keep_the_overview_switch(qt_app, sandbox, monkeypatch):
    from novel_translator.ui import advanced_dialog as ad
    root, cfg = sandbox
    w = _window(monkeypatch)
    try:
        dlg = ad.AdvancedSettingsDialog(w)
        assert dlg.book_overview.isChecked()
        dlg.book_overview.setChecked(False); dlg._save()
        assert json.loads(Path(dlg.path).read_text(encoding='utf-8'))['book_overview'] is False
        assert ad.AdvancedSettingsDialog(w).book_overview.isChecked() is False
    finally:
        w.close()


def test_the_result_starts_with_a_short_summary_when_the_overview_is_on(tmp_path):
    from novel_translator.rendering import render_snapshot, _same_book
    from novel_translator.chunking import split_paragraphs
    from novel_translator.book_overview import strip_summary, summary_block
    text = '第一章 开始\n\n他来了。'
    ps = split_paragraphs(text)
    tr = '\n'.join(f'<P{p.pid:06d}>\n{k}' for p, k in zip(ps, ['제1장 시작', '그가 왔다.']))
    rows = [{'chunk_index': 0, 'status': 'COMPLETED', 'translation': tr, 'source_text': '\n'.join(f'<P{p.pid:06d}>' for p in ps),
             'error_type': None, 'error_message': None}]
    src = tmp_path / 'b.txt'; src.write_text(text, encoding='utf-8')
    overview = '무협 소설이다. 육침성이 강호에 나간다.\n\n인물 성별: 육침성(남)'
    out, *_ = render_snapshot([], rows, src, tmp_path / 'o', tmp_path / 'x', ps, owners_root=tmp_path, summary=overview)
    got = Path(out).read_text(encoding='utf-8-sig').replace('\r\n', '\n')
    assert got.startswith('[작품 소개]\n무협 소설이다.\n육침성이 강호에 나간다.\n\n파일 이름 · b.txt\n번역 결과 · 파일 크기 ')   # [작품 소개] and the file name line (v2.7.9.7); no source line given; one sentence a line (v2.7.51)
    assert '\n[소개 끝]\n\n제1장 시작' in got
    assert '인물 성별' not in got
    assert strip_summary(got).startswith('제1장 시작') and strip_summary('제1장 시작') == '제1장 시작'
    # the same book with an edited, new or removed summary is still the same book (no .bak)
    assert _same_book(Path(out), summary_block('다른 요약이다.') + '\n\n' + strip_summary(got))
    assert _same_book(Path(out), strip_summary(got))
    assert not _same_book(Path(out), '전혀 다른 책이다.')
    # off (no overview): exactly as before
    out2, *_ = render_snapshot([], rows, tmp_path / 'c.txt', tmp_path / 'o2', tmp_path / 'x', ps, owners_root=tmp_path)
    assert Path(out2).read_text(encoding='utf-8-sig').replace('\r\n', '\n').startswith('제1장 시작')
    assert summary_block('') == '' and summary_block('인물 성별: 육침성(남)') == ''


def test_the_refinement_keeps_the_summary_markers():
    from novel_translator.refinement_runtime import paragraph_guard
    assert paragraph_guard('[간략 요약]', '[간략한 요약]') == '소제목·짧은 줄'
    assert paragraph_guard('[요약 끝]', '요약 끝') == '소제목·짧은 줄'


# ---------------------------------------------------------------- v2.7.4 시험판 보완
def test_a_real_looping_answer_still_gives_its_overview():
    """Gemma 4 26B wrote a good overview, then repeated one name in the gender list until
    the answer was cut off: the overview must not be thrown away (user report)."""
    from novel_translator.book_overview import parse_answer
    raw = (Path(__file__).parent / 'data' / 'overview_loop_answer.txt').read_text(encoding='utf-8')
    names = {'蘇可艾': '소가애', '寒臨淵': '한림연', '韓瀚': '한한', '小艾': '소애'}
    res = parse_answer(raw, names)
    assert res and res['overview'].startswith('이 소설은 현대 도시를 배경으로')
    assert '\n\n' in res['overview']                                 # split into short paragraphs
    assert res['genders'] == {'소애': 'female', '한림연': 'male', '한한': 'male'}


def test_broken_answers_keep_the_overview():
    from novel_translator.book_overview import parse_answer
    body = '현대 도시를 배경으로 한 로맨스 소설입니다. 두 주인공이 계약 결혼으로 만납니다. ' * 4
    names = {'A': '가나'}
    # a raw line break inside the text
    assert parse_answer('{"overview": "' + body + '\n둘째 문단입니다.", "characters": []}', names)['overview']
    # cut off inside the overview: kept up to its last full sentence
    cut = parse_answer('{"overview": "' + body + '그리고 이야기는 계', names)['overview']
    assert cut.endswith('만납니다.') and '계' not in cut[-3:]
    # prose without JSON
    assert parse_answer(body, names)['overview'].startswith('현대 도시')
    # a table answer is not an overview
    assert parse_answer('{"pairs": [{"speaker": "a"}]}', names) is None


def test_only_main_people_are_asked_about():
    from novel_translator.book_overview import people_for_genders
    names = {'我': '나', '蘇可艾': '소가애', '權家': '권씨 집안', '寒家': '한가', '海城': '해성', '寒氏集團': '한씨 그룹',
             '寒臨淵': '한림연'}
    names.update({f'人{i}': f'인물{i}' for i in range(30)})
    got = people_for_genders(names, roles=('我',))
    assert '我' not in got and '權家' not in got and '寒家' not in got and '海城' not in got and '寒氏集團' not in got
    assert list(got)[:2] == ['蘇可艾', '寒臨淵'] and len(got) == 15


def test_family_role_speakers_and_relation_notes_fix_the_address_without_an_overview():
    from novel_translator.speech_levels import apply_genders, speaker_gender
    rows = [{'speaker': '남동생', 'listener': '소애', 'level': '해요체', 'note': '', 'address': '언니'},
            {'speaker': '소가형', 'listener': '소가애', 'level': '해요체', 'note': '자매', 'address': '누나'},
            {'speaker': '갑', 'listener': '을', 'level': '반말', 'note': '남동생-누나', 'address': '언니'},
            {'speaker': '경묵', 'listener': '소가애', 'level': '해요체', 'note': '오빠', 'address': '언니'}]
    got = [r['address'] for r in apply_genders(rows, {})]
    assert got == ['누나', '언니', '누나', '']           # 경묵: gender unknown and 관계 "오빠" ≠ 호칭 "언니" → left to the context
    assert apply_genders(rows[3:], {'경묵': 'male'})[0]['address'] == '누나'
    assert speaker_gender('할머니') == 'female' and speaker_gender('X', '형제') == 'male' and speaker_gender('X', '남매') == ''


def test_variant_forms_and_invisible_marks_are_one_name():
    from novel_translator.term_extraction import korean_collisions
    from novel_translator.zh_variants import name_key
    assert name_key('錢枙') == name_key('錢梔') == name_key('钱栀')           # 이체자 (user's book)
    assert name_key('銭梔') == name_key('錢梔')                                # Japanese shinjitai
    assert name_key('陸​沉星') == name_key('陆沉星')                       # an invisible mark
    assert name_key('寒家') != name_key('韓家') and name_key('權家') != name_key('權嘉')
    got = korean_collisions({'寒家': '한가', '韓家': '한가', '權家': '권가', '權嘉': '권가', '錢枙': '전치', '錢梔': '전치'})
    assert got == [('한가', ['寒家', '韓家']), ('권가', ['權家', '權嘉'])]


def test_the_collision_window_suggests_the_korean_form_of_family_and_title_words():
    from novel_translator.term_extraction import collision_suggestions, form_suggestion
    got = collision_suggestions([('한가', ['寒家', '韓家']), ('권가', ['權家', '權嘉'])],
                                {'寒家': 879, '韓家': 228, '權家': 872, '權嘉': 325})
    assert got == {'寒家': '한씨 집안', '韓家': '한(韓)씨 집안', '權家': '권씨 집안'}
    cases = {('寒總', '한총'): '한 대표', ('蘇小姐', '소소저'): '소 아가씨', ('寒四少', '한사소'): '한씨 집안 넷째 도련님',
             ('寒老爺子', '한노야자'): '한 어르신', ('蘇府', '소부'): '소씨 저택', ('寒氏集團', '한씨집단'): '한씨 그룹',
             ('權教授', '권교수'): '권 교수', ('蘇大小姐', '소대소저'): '소씨 집안 큰아가씨'}
    for (src, ko), want in cases.items():
        assert form_suggestion(src, ko) == want, (src, form_suggestion(src, ko))
    for src, ko in (('林雨晴', '임우청'), ('權星', '권성'), ('王府', '왕부'), ('唐門', '당문'), ('小姐', '소저')):
        assert form_suggestion(src, ko) == ''


def test_the_collision_window_shows_the_suggestions(qt_app, sandbox, monkeypatch):
    from novel_translator.ui import name_collision_dialog as nd
    seen = {}
    real = nd.NameCollisionDialog.__init__

    def spy(self, groups, counts=None, speech_names=(), timeout=0, parent=None, suggestions=None):
        seen['s'] = dict(suggestions or {})
        real(self, groups, counts, speech_names, timeout, parent, suggestions)
    monkeypatch.setattr(nd.NameCollisionDialog, '__init__', spy)
    monkeypatch.setattr(nd.NameCollisionDialog, 'exec', lambda self: 0)
    w = _window(monkeypatch)
    try:
        p = sandbox[0] / 'k.txt'; p.write_text('權家的人來了。權嘉笑了。' * 20, encoding='utf-8')
        w._open_txt_path(str(p)); w._apply_profile('zh-ko')
        from PySide6.QtWidgets import QTableWidgetItem
        for a, b in {'權家': '권가', '權嘉': '권가'}.items():
            r = w.term_table.rowCount(); w.term_table.insertRow(r)
            w.term_table.setItem(r, 0, QTableWidgetItem(a)); w.term_table.setItem(r, 1, QTableWidgetItem(b))
        note, _rebuild = w._review_name_collisions(['權家', '權嘉'], False)
        assert seen['s'] == {'權家': '권씨 집안'} and '그대로 둠' in note
    finally:
        w.close()


def test_the_busy_bar_glides_slowly_back_and_forth(qt_app):
    from novel_translator.ui.busy_bar import BusyBar
    b = BusyBar()
    t0 = b._t0
    pos = [b.position(t0 + x * b.PERIOD / 8) for x in range(9)]
    assert pos[0] == pytest.approx(0) and pos[4] == pytest.approx(1) and pos[8] == pytest.approx(0, abs=1e-9)
    assert all(abs(pos[i + 1] - pos[i]) <= 0.36 for i in range(8))   # no jumps
    assert b.PERIOD >= 3.5                                            # slow
    b.start(); assert b.running(); b.stop(); assert not b.running()


@pytest.mark.overview
def test_a_failed_overview_is_said_plainly_and_the_table_still_comes(qt_app, sandbox, monkeypatch):
    root, cfg = sandbox
    app_cfg = json.loads((cfg / 'app.json').read_text(encoding='utf-8'))
    app_cfg.update(auto_extract_terms=False, auto_speech_table=True)
    (cfg / 'app.json').write_text(json.dumps(app_cfg, ensure_ascii=False), encoding='utf-8')
    started = []
    monkeypatch.setattr(ui, 'TranslationWorker', _fake_worker(started))
    w = _window(monkeypatch)
    monkeypatch.setattr(ui.QMessageBox, 'warning', lambda *a, **k: None)
    stages = []

    class Prov:
        def __init__(self, pid): pass
        def translate(self, req, secret):
            if 'Korean introduction' in req.system_prompt:
                return TranslationResponse('{"characters": []}', 'STOP', {})          # no overview at all
            return TranslationResponse(TABLE, 'STOP', {})
    monkeypatch.setattr(ui, '_make_provider', lambda pid, *a, **k: Prov(pid))
    monkeypatch.setattr(w, '_extraction_engines', lambda purpose='speech': [('local', '', 'm', '', None)])
    p = root / 'book.txt'; p.write_text(BOOK, encoding='utf-8')
    w._open_txt_path(str(p)); w._apply_profile('zh-ko')
    from PySide6.QtWidgets import QTableWidgetItem
    for a, b in BOOK_NAMES.items():
        r = w.term_table.rowCount(); w.term_table.insertRow(r)
        w.term_table.setItem(r, 0, QTableWidgetItem(a)); w.term_table.setItem(r, 1, QTableWidgetItem(b))
    try:
        w.start_translation()
        assert _wait(qt_app, lambda: w._extracting(), 5)
        assert not w.progress.isVisible() or w.busy_bar.running()
        assert _wait(qt_app, lambda: bool(started) and not w._extracting(), 15)
        log = w.error_view.toPlainText()
        assert '작품 개요(요약) 사용 중' in log and '작품 개요를 만들지 못함' in log
        assert '만들지 못함' in w._overview_title.text()
        assert w._speech_rows() and not w.busy_bar.running()
    finally:
        w.close()


def test_unsure_addresses_are_left_to_the_context():
    """From the real answers of the v2.7.4 test build: a name is not an address, and a
    호칭 that contradicts a one-word relation for a speaker of unknown gender is dropped."""
    from novel_translator.speech_levels import parse_table, apply_genders
    names = {'寒臨淵': '한림연', '蘇可艾': '소가애', '權嘉': '권가', '小艾': '소애', '京墨': '경묵'}
    rows = parse_table('{"pairs":[{"speaker":"한림연","listener":"권가","level":"반말","relation":"지인","address":"소애"}]}', names)
    assert rows[0]['address'] == ''
    r = [{'speaker': '경묵', 'listener': '소가애', 'level': '해요체', 'note': '오빠', 'address': '언니'},
         {'speaker': '경묵', 'listener': '소가애', 'level': '해요체', 'note': '동생', 'address': '언니'}]
    assert [x['address'] for x in apply_genders(r, {})] == ['', '언니']
    assert apply_genders(r[:1], {'경묵': 'male'})[0]['address'] == '누나'


def test_overview_asks_for_mood_and_style_but_dialogue_only_when_unusual():
    """v2.7.4 (re-release): the overview ends with a concrete mood / narration paragraph;
    how characters talk is described only for books where it is clearly unusual."""
    from novel_translator.book_overview import build_prompts, render_instruction
    _, user = build_prompts('「你好」他说。', {'林凡': '임범'}, 'zh')
    assert 'LAST paragraph' in user and 'mood' in user and 'narration' in user
    assert 'ONLY when it is clearly unusual' in user and 'say nothing about it' in user
    assert '호쾌하면서도' in user and '결말' not in user and 'Do NOT tell the ending' in user
    out = render_instruction('무협 소설이다.\n\n호쾌한 코믹함이 깔려 있다.')
    assert "matches the book's mood" in out and 'never let it change what the SOURCE says' in out


def test_model_catalog_new_models_keep_defaults():
    """New Gemini / OpenAI models are selectable; the defaults (and so running jobs) do not change."""
    import json
    from novel_translator.config import CONFIG_DIR
    from novel_translator.ui.api_dialog import gemini_model_rows, openai_model_rows
    models = json.loads((CONFIG_DIR / 'models.json').read_text(encoding='utf-8'))['models']
    ids = [m['id'] for m in models]
    assert len(ids) == len(set(ids))
    for mid in ('gemini-3.5-flash-lite', 'gemini-3.8-flash', 'gemini-3.6-flash', 'gemini-3.5-flash',
                'gpt-6.1-terra', 'gpt-6.2-sol', 'gpt-6.2-astra', 'gpt-6-luna', 'gpt-6.1-sol', 'gpt-6-astra'):
        assert mid in ids
    assert gemini_model_rows()[0]['id'] == 'gemini-3.1-flash-lite'
    providers = json.loads((CONFIG_DIR / 'providers.json').read_text(encoding='utf-8'))
    text = json.dumps(providers)
    assert '"default_model": "gemini-3.1-flash-lite"' in text and '"default_model": "gpt-6.1-sol"' in text
    for m in models:
        if m['id'] != 'gemini-flash-latest':
            assert m['price_input_per_m'] > 0 and m['price_output_per_m'] > 0
        for lv in m.get('thinking_levels', []):
            assert lv in {'minimal', 'low', 'medium', 'high'}
    assert {r['id'] for r in openai_model_rows()} >= {'gpt-6.2-sol', 'gpt-6.1-terra'}


def test_a_finished_result_shows_its_own_size_and_length_under_the_summary(tmp_path):
    """Re-release: 파일 크기 (of the result file itself) · 총 글자 수 · 단어 under the 간략 요약,
    only once the whole book is translated."""
    import re
    from novel_translator.rendering import render_snapshot
    from novel_translator.chunking import split_paragraphs
    from novel_translator.book_overview import result_info, _size_label, count_words, RESULT_PENDING, source_info
    assert source_info(514141, ['第一章 开始', '他来了。']) == '원문 정보 · 파일 크기 502.09KB · 총 10자(공백 제외 9자) · 문단 2개'
    text = '第一章 开始\n\n他来了。\n\n她走了。'
    ps = split_paragraphs(text)
    ko = ['제1장 시작', '그가 왔다.', '그녀가 갔다.']
    def rows(n_done):
        tr = '\n'.join(f'<P{p.pid:06d}>\n{k}' for p, k in list(zip(ps, ko))[:n_done])
        return [{'chunk_index': 0, 'status': 'COMPLETED' if n_done == len(ps) else 'FAILED', 'translation': tr,
                 'source_text': '\n'.join(f'<P{p.pid:06d}>' for p in ps), 'error_type': None, 'error_message': None}]
    src = tmp_path / 'b.txt'; src.write_text(text, encoding='utf-8')
    from novel_translator.book_overview import source_info, RESULT_PENDING
    sinfo = source_info(src.stat().st_size, [p.text for p in ps])
    assert sinfo.startswith('원문 정보 · 파일 크기 ') and '단어' not in sinfo and '문단 3개' in sinfo
    out, failed, *_ = render_snapshot([], rows(3), src, tmp_path / 'o', tmp_path / 'x', ps, owners_root=tmp_path,
                                      summary='무협 소설이다.', source_info=sinfo)
    assert not failed
    got = Path(out).read_text(encoding='utf-8-sig').replace('\r\n', '\n')
    line = [ln for ln in got.split('\n') if ln.startswith('번역 결과 · ')][0]
    assert f'파일 크기 {_size_label(Path(out).stat().st_size)}' in line      # the real size of this file
    body = got.split('[소개 끝]\n\n', 1)[1]
    solid = len(''.join(body.split()))
    assert f'공백 제외 {solid:,}자' in line and '단어 6개' in line
    assert RESULT_PENDING not in got
    # with the source's line: 원문 정보 stays, the result line comes under it
    out3, *_ = render_snapshot([], rows(3), tmp_path / 'd.txt', tmp_path / 'o3', tmp_path / 'x', ps, owners_root=tmp_path,
                               summary='무협 소설이다.', source_info='원문 정보 · 파일 크기 20B · 총 10자(공백 제외 9자) · 문단 3개')
    got3 = Path(out3).read_text(encoding='utf-8-sig').replace('\r\n', '\n')
    assert '\n\n파일 이름 · d.txt\n원문 정보 · 파일 크기 20B' in got3 and '문단 3개\n번역 결과 · 파일 크기 ' in got3
    # not finished: the source's line and the note, no result line
    out2, failed2, *_ = render_snapshot([], rows(1), tmp_path / 'c.txt', tmp_path / 'o2', tmp_path / 'x', ps,
                                        owners_root=tmp_path, summary='무협 소설이다.', source_info='원문 정보 · 파일 크기 20B')
    got2 = Path(out2).read_text(encoding='utf-8-sig').replace('\r\n', '\n')
    assert failed2 and '번역 결과 · ' not in got2 and '원문 정보 · 파일 크기 20B\n' + RESULT_PENDING + '\n[소개 끝]' in got2
    from novel_translator.refinement_runtime import paragraph_guard
    assert paragraph_guard('번역 결과 · 파일 크기 1.23MB · 총 3자(공백 제외 3자)', '번역 결과는 1.23MB') != ''
    assert paragraph_guard(RESULT_PENDING, '번역이 끝나면 표시됩니다.') != ''
    assert _size_label(514141) == '502.09KB' and _size_label(3 * 1024 * 1024) == '3.00MB'
    assert count_words('第一章 开始 他来了') is None and count_words('그가 왔다. 정말로') == 3
    assert result_info(0, '') == ''
