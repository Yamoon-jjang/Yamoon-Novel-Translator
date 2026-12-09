"""v2.7.53: drifts and dropped sentences the length rule cannot see.

A real Chinese book (Gemma 4 26B, about 2,100 chunks checked against the source paragraph by
paragraph) showed two faults that v2.7.52 saved as "완료":
- one source paragraph 「대사」+서술 split into two IDs (dialogue, then its narration under the
  next ID): every later line one ID off until lines were merged or dropped at the end;
- the narration after a line of dialogue left out.
The texts here are made up, with the shapes of those cases.
"""
from __future__ import annotations
import random
import re

import pytest

from novel_translator.providers.base import TranslationResponse, ProviderError, ErrorKind
from novel_translator.validation import (
    narration_dropped, structure_issues, structure_shift_suspect, structure_targets, name_shift_run,
    parse_tagged_translation, strip_id_residue, normalize_translation_output, validate_translation,
    fix_heading_number, tidy_saved, stray_latin, leftover_script, leftover_needs_fix, allowed_terms,
    length_shift_suspect)

HANZI = '的一是不了人我在有他这中大来上国个到说们为子和你地出道也时年得就那要下以生会自着去之过家学对可她里后小么心多天而能好都然没日于起还发成事只作当想看文无开手十用主行方又如前所本见经头面公同三已老从动两长知民样现分将外但身些与高意进把法此实回二理美点月明其种声全工己话儿者向情部正名定女'
SYL = [chr(c) for c in range(0xAC00, 0xD7A4, 37)]


def zh(rng, n):
    return ''.join(rng.choice(HANZI) for _ in range(n))


def ko(rng, n):
    words, left = [], n
    while left > 0:
        k = min(left, rng.randint(2, 5)); left -= k
        words.append(''.join(rng.choice(SYL) for _ in range(k)))
    return ' '.join(words)


def tagged(rows, start=1):
    return '\n\n'.join(f'<P{i + start:06d}>\n{x}' for i, x in enumerate(rows))


def scene(seed, n=14):
    """Source paragraphs of a dialogue scene and their aligned Korean: some 「대사」+서술,
    some dialogue only, some narration only."""
    rng = random.Random(seed)
    src, out = [], []
    for i in range(n):
        kind = rng.choice(['both', 'both', 'said', 'narr'])
        line = zh(rng, rng.randint(6, 30)); narr = zh(rng, rng.randint(14, 40))
        if kind == 'both':
            src.append(f'「{line}。」{narr}。')
            out.append(f'"{ko(rng, int(len(line) * 1.4))}." {ko(rng, int(len(narr) * 1.45))}.')
        elif kind == 'said':
            src.append(f'「{line}！」')
            out.append(f'"{ko(rng, int(len(line) * 1.4) + 2)}!"')
        else:
            src.append(f'{narr}。')
            out.append(f'{ko(rng, int(len(narr) * 1.45))}.')
    return src, out


def split_drift(src, out):
    """The model's fault: the first 「대사」+서술 paragraph comes back in two IDs and the last
    line is lost (every ID present, the rest one place down)."""
    i = next(k for k, s in enumerate(src) if s.startswith('「') and not s.endswith('」'))
    said, narr = re.match(r'(".*?"[.!]?)\s*(.*)', out[i]).groups()
    rows = out[:i] + [said, narr] + out[i + 1:]
    return rows[:len(out)], i


# ---------------------------------------------------------------- the checks

def test_dialogue_without_its_narration_is_found():
    assert narration_dropped('「你来了。」她放下手里的茶杯，慢慢站了起来。', '"왔구나."', 'zh')
    assert not narration_dropped('「你来了。」她放下手里的茶杯，慢慢站了起来。', '"왔구나." 그녀는 찻잔을 내려놓고 천천히 일어났다.', 'zh')
    assert not narration_dropped('「你来了。」她说道。', '"왔구나."', 'zh')                  # short tag: not judged
    assert not narration_dropped('她放下手里的茶杯，慢慢站了起来：「你来了。」', '"왔구나."', 'zh')  # narration first
    assert not narration_dropped('「你来了。」她放下手里的茶杯，慢慢站了起来。', '그녀는 찻잔을 내려놓고 일어나며 "왔구나" 했다.', 'zh')
    # a tag moved in front of the dialogue is still narration
    assert not narration_dropped('「你来了。」她放下手里的茶杯，慢慢站了起来。', '그녀가 찻잔을 내려놓고 천천히 일어났다. "왔구나."', 'zh')


def test_a_speech_that_goes_on_in_the_next_paragraph_is_not_narration():
    # the source leaves the quotation open (the speech continues); the Korean closes it
    assert not narration_dropped('「当年我初入江湖，便遇上了一个怪人，他教了我三招剑法，从此我再也没有输过', '"그해 내가 처음 강호에 들어섰을 때, 괴인을 만났지."', 'zh')
    assert not narration_dropped('“当年我初入江湖，便遇上了一个怪人，他教了我三招剑法', '"그해 처음 강호에 들어섰을 때."', 'zh')


def test_other_languages():
    assert narration_dropped('「来たのか」と彼女は手にした茶碗を置いて、ゆっくりと立ち上がった。', '"왔구나."', 'ja')
    assert not narration_dropped('「来たのか」と彼女は言った。', '"왔구나."', 'ja')
    assert narration_dropped('"You came," she said, putting down the cup and slowly rising from her chair by the window.', '"왔구나."', 'en')
    assert not narration_dropped('"You came," she said.', '"왔구나."', 'en')


@pytest.mark.parametrize('seed', range(80))
def test_aligned_scenes_are_not_flagged(seed):
    src, out = scene(seed)
    terms = {}
    assert structure_shift_suspect(tagged(src), tagged(out), 'zh', terms) == ''
    assert structure_targets(tagged(src), tagged(out), 'zh', terms) == ([], '')


@pytest.mark.parametrize('seed', range(40))
def test_a_split_paragraph_and_the_drift_after_it_are_found(seed):
    src, out = scene(seed + 500)
    if not any(s.startswith('「') and not s.endswith('」') for s in src):
        pytest.skip('no dialogue with narration in this scene')
    rows, i = split_drift(src, out)
    why = structure_shift_suspect(tagged(src), tagged(rows), 'zh', {}, include_dropped=False)
    targets, _ = structure_targets(tagged(src), tagged(rows), 'zh', {})
    if i < len(src) - 1 and src[i + 1].startswith('「') and not rows[i + 1].startswith('"'):
        assert why.startswith('대사 뒤 서술이 다음 문단으로 밀림')
        assert i + 1 in targets and i + 2 in targets
    else:
        assert i + 1 in targets                                   # at least the dialogue-only paragraph


def test_dropped_narration_alone_is_fixed_paragraph_by_paragraph_not_a_shift():
    src, out = scene(3)
    i = next(k for k, s in enumerate(src) if s.startswith('「') and not s.endswith('」'))
    out[i] = re.match(r'(".*?"[.!]?)', out[i]).group(1)
    assert structure_shift_suspect(tagged(src), tagged(out), 'zh', {}, include_dropped=False) == ''
    assert structure_shift_suspect(tagged(src), tagged(out), 'zh', {}).startswith('대사 뒤 서술이 빠진 문단')
    assert structure_targets(tagged(src), tagged(out), 'zh', {})[0] == [i + 1]


def test_excluded_paragraphs_and_source_kept_paragraphs_are_not_judged():
    src, out = scene(3)
    i = next(k for k, s in enumerate(src) if s.startswith('「') and not s.endswith('」'))
    out[i] = re.match(r'(".*?"[.!]?)', out[i]).group(1)
    assert structure_targets(tagged(src), tagged(out), 'zh', {}, ignore_pids={i + 1})[0] == []
    out[i] = src[i]                                                # kept as source (refused)
    assert structure_targets(tagged(src), tagged(out), 'zh', {})[0] == []


def test_names_pointing_to_the_neighbouring_source_are_a_shift():
    terms = {'林雨': '임우', '苏晴': '소청', '白颖': '백영', '岑筱薇': '잠소미', '郝江化': '학강화'}
    src = ['林雨走进房间。', '苏晴笑了笑，没有说话。', '白颖站在窗边。', '岑筱薇低下头。', '郝江化推门而入。', '林雨转过身去。']
    good = ['임우가 방으로 들어왔다.', '소청은 웃기만 하고 말이 없었다.', '백영은 창가에 서 있었다.',
            '잠소미가 고개를 숙였다.', '학강화가 문을 밀고 들어왔다.', '임우가 돌아섰다.']
    s = {i + 1: x for i, x in enumerate(src)}
    assert name_shift_run(s, {i + 1: x for i, x in enumerate(good)}, list(s), terms) == []
    shifted = good[1:] + ['임우가 돌아섰다.']                       # every line one ID early
    assert len(name_shift_run(s, {i + 1: x for i, x in enumerate(shifted)}, list(s), terms)) >= 3
    assert structure_shift_suspect(tagged(src), tagged(shifted), 'zh', terms, include_dropped=False).startswith('인물 이름')
    # pronouns instead of names, one odd line: not a stretch
    odd = list(good); odd[2] = '그녀는 창가에 서 있었다.'
    assert name_shift_run(s, {i + 1: x for i, x in enumerate(odd)}, list(s), terms) == []
    assert name_shift_run(s, {i + 1: x for i, x in enumerate(shifted)}, list(s), {}) == []


def test_length_far_paragraphs_become_targets_when_the_chunk_fails_the_length_rule():
    from test_v2752_length_shift import book
    src, out = book(100)
    shifted = out[:4] + out[5:] + [out[-1]]
    assert length_shift_suspect(tagged(src), tagged(shifted), 'zh')
    targets, why = structure_targets(tagged(src), tagged(shifted), 'zh', {})
    assert targets and '길이 어긋남' in why
    assert structure_targets(tagged(src), tagged(out), 'zh', {}) == ([], '')


# ---------------------------------------------------------------- orchestrator: first requests

class OneShot:
    last_usage = None

    def __init__(self, text, name='local'):
        self.text = text; self.calls = 0; self.name = name

    def translate(self, request, api_key):
        self.calls += 1
        return TranslationResponse(self.text, 'stop', {})


def _profile():
    from novel_translator.profiles import ProfileManager
    return ProfileManager().set_active('zh-ko')


def _orch(provider, provider_id='local'):
    from novel_translator.orchestrator import TranslationOrchestrator, KeyState
    return TranslationOrchestrator(provider, [KeyState('K', 'k', 'k', True)], 'm', retries=1,
                                   sleep_fn=lambda s: None, target_rpm=1e9, min_rpm=1e9, max_rpm=1e9,
                                   provider_id=provider_id)


def _drift_case():
    for seed in range(600, 700):
        src, out = scene(seed, n=10)
        if not any(s.startswith('「') and not s.endswith('」') for s in src):
            continue
        rows, i = split_drift(src, out)
        if structure_shift_suspect(tagged(src), tagged(rows), 'zh', {}, include_dropped=False) \
                and not length_shift_suspect(tagged(src), tagged(rows), 'zh'):
            return src, out, rows
    raise AssertionError('no case')


def test_a_drifted_answer_is_sent_back_and_a_dropped_tag_alone_is_not():
    src, out, rows = _drift_case()
    prov = OneShot(tagged(rows)); orch = _orch(prov)
    with pytest.raises(ProviderError) as e:
        orch.translate_chunk(_profile(), tagged(src), {})
    assert e.value.kind == ErrorKind.FORMAT and e.value.message.startswith('문단 밀림 의심 · 대사 뒤 서술')
    assert _orch(OneShot(tagged(out))).translate_chunk(_profile(), tagged(src), {})[0]
    i = next(k for k, s in enumerate(src) if s.startswith('「') and not s.endswith('」'))
    one = list(out); one[i] = re.match(r'(".*?"[.!]?)', one[i]).group(1)
    assert _orch(OneShot(tagged(one))).translate_chunk(_profile(), tagged(src), {})[0]   # fixed later, one paragraph


# ---------------------------------------------------------------- worker end to end

def _book_lines(seed=9, n=60):
    rng = random.Random(seed); lines = []
    for k in range(n):
        line = zh(rng, rng.randint(6, 24)); narr = zh(rng, rng.randint(16, 36))
        lines.append(f'「{line}。」{narr}。' if k % 3 != 2 else f'{narr}。')
    return lines


class Drifting:
    """Korean naming each source sentence (말NNNNNN / 서술NNNNNN). In a request of more than one
    paragraph the first 「대사」+서술 paragraph is split in two IDs and the last line is lost;
    a single paragraph always comes back whole."""
    name = 'local'; last_usage = None

    def __init__(self, faulty=True):
        self.sizes = []; self.faulty = faulty

    def translate(self, request, api_key):
        from test_refusal_recovery import _source, TAG_BLOCK
        rows = TAG_BLOCK.findall(_source(request.user_prompt)); self.sizes.append(len(rows))
        bodies = []
        for p, b in rows:
            rng = random.Random(int(p))
            m = re.match(r'\s*「(.*?)」(.*)', b.strip(), re.S)
            if m:
                said = f'"말{p} {ko(rng, int(len(m.group(1)) * 1.4))}."'
                rest = m.group(2).strip()
                bodies.append((said, f'서술{p} {ko(rng, int(len(rest) * 1.45))}.' if rest else ''))
            else:
                bodies.append(('', f'서술{p} {ko(rng, int(len(b.strip()) * 1.45))}.'))
        out = [' '.join(x for x in pair if x) for pair in bodies]
        if self.faulty and len(rows) > 1:
            i = next((k for k, (s, n) in enumerate(bodies) if s and n), None)
            if i is not None:
                out = (out[:i] + [bodies[i][0], bodies[i][1]] + out[i + 1:])[:len(rows)]
        return TranslationResponse('\n\n'.join(f'<P{p}>\n{b}' for (p, _), b in zip(rows, out)), 'stop', {})


def _sentences(out_text):
    return re.findall(r'(말|서술)(\d{6})', out_text)


def test_a_model_that_splits_paragraphs_still_gives_a_whole_book(tmp_path):
    from test_v20_review_fixes import Gemini, build, _output
    lines = _book_lines()
    loc = Drifting()
    w, chunks, events = build(tmp_path, lines, Gemini(block=lambda p, s: True), loc)
    w.run()
    got = _sentences(_output(tmp_path))
    want = []
    for k, line in enumerate(lines, start=1):
        if line.startswith('「'):
            want.append(('말', f'{k:06d}'))
        want.append(('서술', f'{k:06d}'))
    assert got == want, 'a sentence is missing, repeated or out of place'
    assert any('문단 확인' in e for e in events)


def test_a_clean_model_costs_no_extra_request(tmp_path):
    from test_v20_review_fixes import Gemini, build, _output
    loc = Drifting(faulty=False)
    w, chunks, events = build(tmp_path, _book_lines(), Gemini(block=lambda p, s: True), loc)
    w.run()
    assert len(loc.sizes) == len(chunks)                     # one request per chunk, nothing more
    assert not any('문단 확인' in e or '문단 밀림' in e for e in events)


def test_saved_chunks_with_a_split_paragraph_are_found_on_resume():
    from types import SimpleNamespace
    import novel_translator.ui.worker as worker_mod
    src, out, rows = _drift_case()
    paras = [SimpleNamespace(pid=k + 1, text=t) for k, t in enumerate(src)]
    c = SimpleNamespace(index=0, paragraphs=paras, source_text=tagged(src))
    w = SimpleNamespace(profile=SimpleNamespace(source_language='zh'), terms={})
    assert set(worker_mod.TranslationWorker._shifted_chunks(w, {0: c}, {0: tagged(rows)}, set())) == {0}
    assert worker_mod.TranslationWorker._shifted_chunks(w, {0: c}, {0: tagged(out)}, set()) == {}


# ---------------------------------------------------------------- paragraph IDs written as JSON keys

def test_json_keys_left_in_saved_paragraphs_are_cleaned_on_save():
    narr = '宋青书所用明明是木剑，但枪剑相交，却传出了阵阵金铁相击的声音。'
    said = '「我干嘛要他喜欢我？」任盈盈一愣。'
    talk = '「我……」任盈盈刚一开口。'
    assert strip_id_residue('"P014334": "송청서가 든 것은 목검이었으나 쇳소리가 났다."', 14334, narr) == '송청서가 든 것은 목검이었으나 쇳소리가 났다.'
    assert strip_id_residue('"P014339": "내가 왜 그이의 사랑을 받아야 하지?" 임영영이 멍해졌다."', 14339, said) == '"내가 왜 그이의 사랑을 받아야 하지?" 임영영이 멍해졌다.'
    assert strip_id_residue('"P014344": "나는..." 임영영이 입을 뗐다.', 14344, talk) == '"나는..." 임영영이 입을 뗐다.'
    assert strip_id_residue('검기가 피부를 찔러왔다.","P014333":', 14332, narr) == '검기가 피부를 찔러왔다.'
    # far IDs and ordinary dialogue are left alone
    assert strip_id_residue('"P099999": "말"', 14334, narr) == '"P099999": "말"'
    assert strip_id_residue('"좋아." 그가 말했다.', 14334, said) == '"좋아." 그가 말했다.'


def test_answers_written_as_json_become_tagged_text():
    src = '<P000001>\n宋青书所用明明是木剑。\n\n<P000002>\n「我干嘛要他喜欢我？」任盈盈一愣。\n\n<P000003>\n「我……」任盈盈刚一开口。'
    want = {1: '송청서가 든 것은 목검이었다.', 2: '"내가 왜?" 임영영이 멍해졌다.', 3: '"나는..." 임영영이 입을 뗐다.'}
    answers = [
        '```json\n{"P000001": "송청서가 든 것은 목검이었다.", "P000002": "\\"내가 왜?\\" 임영영이 멍해졌다.", "P000003": "\\"나는...\\" 임영영이 입을 뗐다."}\n```',
        '{\n"P000001": "송청서가 든 것은 목검이었다.",\n"P000002": "내가 왜?" 임영영이 멍해졌다.",\n"P000003": "나는..." 임영영이 입을 뗐다."\n}',
        '{"P000001": "송청서가 든 것은 목검이었다.", "P000002": ""내가 왜?" 임영영이 멍해졌다.", "P000003": ""나는..." 임영영이 입을 뗐다."}',
    ]
    for a in answers:
        norm = normalize_translation_output(a, src)
        validate_translation(src, norm, source_language='zh')
        assert {k: v.strip() for k, v in parse_tagged_translation(norm).items()} == want, a
    plain = '<P000001>\n"P000001"은 코드명이다.\n\n<P000002>\n"좋아." 그가 말했다.'
    assert normalize_translation_output(plain, '<P000001>\n「P000001」是代号。\n\n<P000002>\n「好。」他说。') .count('P000001') >= 2


# ---------------------------------------------------------------- chapter numbers, Latin letters, glossary, titles

def test_a_changed_chapter_number_is_put_back_from_the_source():
    assert fix_heading_number('제40장 천하제삼', '第0041章 天下第三') == '제41장 천하제삼'
    assert fix_heading_number('제041화 결전', '第41话 决战') == '제041화 결전'
    assert fix_heading_number('Chapter 7 Home', 'Chapter 8 Home') == 'Chapter 8 Home'
    assert fix_heading_number('제41장 천하제삼', '第0041章 天下第三') == '제41장 천하제삼'
    assert fix_heading_number('제사십일장 천하제삼', '第0041章 天下第三') == '제사십일장 천하제삼'   # no digits: left alone
    assert fix_heading_number('그는 40걸음을 걸었다', '他走了四十步') == '그는 40걸음을 걸었다'         # not a heading
    assert fix_heading_number('제40장 3인의 대결', '第0041章 3人对决') == '제40장 3인의 대결'          # two numbers: left alone
    assert tidy_saved('"P000041": "제40장 천하제삼"', 41, '第0041章 天下第三') == '제41장 천하제삼'


def test_one_latin_letter_inside_a_korean_word_is_found():
    assert stray_latin('九千刃的对手', '육장객은 구천인n의 상대가 되지 못했다', 'zh') == ['n']
    assert stray_latin('连我这个女子都心动了', '여자f인 나조차 설렜다', 'zh') == ['f']
    for body in ('그녀가 S 성향과 M 성향을 갖췄다', 'A조 승자 VS B조 승자', '시속 45km로 달렸다', '(x, y, z) 좌표'):
        assert stray_latin('她', body, 'zh') == [], body
    assert stray_latin('a', '여자a인', 'en') == []                                  # English books are never checked


def test_glossary_renderings_in_han_are_allowed_as_whole_words_only():
    terms = {'六如和尚': '六如和尚', '林雨': '임우'}
    allowed = allowed_terms(terms)
    assert leftover_script('저자 六如和尚의 말', allowed) == []
    assert leftover_script('총舵주가 웃었다', allowed) == ['舵']
    assert leftover_needs_fix('대사帥께서', allowed)
    assert leftover_script('如来가 웃었다', allowed) == ['如', '来']               # 如 alone is no longer hidden
    assert not leftover_needs_fix('林씨가 웃었다.', allowed='林')                    # a single rendering still works


def test_a_surname_with_an_ordinal_address_is_not_a_name():
    from novel_translator.term_extraction import split_address, is_address_only
    for k, v in (('宋大哥', '송대형'), ('宋大哥', '송 형님'), ('林二姐', '임이저'), ('王小妹', '왕소매')):
        assert split_address(k, v) is None and is_address_only(k, v), (k, v)
    assert split_address('丹丹姐', '단단 언니') == ('丹丹', '단단')
    assert split_address('阿强哥', '아강 형') == ('阿强', '아강')


def test_a_title_with_its_own_brackets_is_not_bracketed_twice():
    from novel_translator.front_matter import apply, is_marked_line
    line = apply('title', '偷香高手(夫人們的香裙)', '향기를 훔치는 고수(부인들의 향기로운 치마)')
    assert line == '향기를 훔치는 고수(부인들의 향기로운 치마) [偷香高手(夫人們的香裙)]'
    assert is_marked_line(line, 1)
    assert apply('title', '陆沉星传', '육침성전') == '육침성전(陆沉星传)' and is_marked_line('육침성전(陆沉星传)', 1)


def test_a_shift_redo_counts_only_once_the_new_translation_is_saved(tmp_path):
    """Marked at scan time, a chunk the run never reached (stopped first) was skipped on every
    later resume. Now the mark carries the digest of the saved redo; old marks count as not done."""
    from novel_translator.storage import Database
    from novel_translator.ui.worker import TranslationWorker as W
    db = Database(tmp_path / 't.db')
    pid = db.create_project('a.txt', 'zh', 'zh-ko', 'sha', '')
    db.mark_shift_redone(pid, [3])                                  # an old mark (v2.7.52 · scan time)
    assert db.shift_redone_digests(pid) == {}
    db.mark_shift_redone(pid, [7], W._shift_digest('<P000001>\n새 번역'))
    d = db.shift_redone_digests(pid)
    assert W._shift_digest('<P000001>\n새 번역') in d[7] and W._shift_digest('<P000001>\n옛 번역') not in d[7]
    assert db.shift_redone(pid) == {3, 7}
    db.mark_shift_redone(pid, [7], W._shift_digest('<P000001>\n또 다른 번역'))
    assert len(db.shift_redone_digests(pid)[7]) == 2              # the scan's cap: never a third time
