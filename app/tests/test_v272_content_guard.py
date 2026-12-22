"""v2.7.2: a single edited paragraph that changed the book is no longer kept.

Faithful edits (sentences merged, split, reordered, condensed; speech tags moved; pronouns
dropped or named) are never held, and no request is added for them beyond the review of a
few doubtful ones. Damaged edits — an unrelated passage, a neighbour copied in, a sentence
made up, a number changed — are held at once; a sentence left out or a name changed is
reviewed and held when the review finds the meaning changed."""
import re
import pytest
from novel_translator.chunking import split_paragraphs
from novel_translator.providers.base import TranslationResponse
from novel_translator.refinement_content import hold_reason, doubt_reason, numbers
from novel_translator.refinement_links import record_translation
from novel_translator.refinement_runtime import guard_paragraphs, model_reply_to_text, run_refinement
from refine_shift_corpus import PAIRS
from refine_guard_corpus import FAITHFUL, DAMAGED

NAMES = ['수잔나', '에디', '롤랜드', '제이크', '린위', '쑤칭', '자오민', '한둥', '저우윈', '시즈코']


def test_faithful_edits_are_never_held_and_rarely_reviewed():
    pairs = PAIRS + FAITHFUL
    sources = [a for a, _ in pairs]
    reviewed = 0
    for i, (a, b) in enumerate(pairs):
        others = [sources[j] for j in range(max(0, i - 6), min(len(sources), i + 7)) if j != i]
        assert hold_reason(a, b, others) == '', (a, b)
        reviewed += bool(doubt_reason(a, b, NAMES))
    assert reviewed * 100 <= len(pairs) * 6          # measured 4 of 105


def test_damaged_edits_are_held_or_reviewed():
    for original, damaged, kind in DAMAGED:
        held, doubt = hold_reason(original, damaged), doubt_reason(original, damaged, NAMES)
        if kind in ('unrelated', 'add', 'number'):
            assert held, kind
        else:
            assert doubt, kind


def test_numbers_only_counted_numbers():
    assert numbers('세 번 들려왔다') == {3} == numbers('3번')
    assert numbers('다섯 차례나') == {5}
    for text in ('그때 문이 열리더니', '네 개구리', '열두 살', '두어 시간', '세 살배기'):
        assert numbers(text) == set(), text
    assert numbers('1,000원') == {1000}
    assert hold_reason('그는 세 번 웃었다.', '그는 세 차례 웃었다.') == ''
    assert hold_reason('그는 3명을 보았다.', '그는 세 명을 보았다.') == ''


def _two_lines():
    return split_paragraphs('잠긴 문을 등지고 있을 때 이만한 무기도 없으리라.\n'
                            '그녀는 손에 쥐어지는 묵직한 무게감이 마음에 들었다.')


def test_two_lines_mixed_by_the_model_are_held():
    ps = _two_lines()
    a, b = ps[0].text, ps[1].text
    edited_b = '그녀는 손에 느껴지는 묵직한 무게감이 마음에 들었다.'

    def guard(x, y):
        reply = f'<P{ps[0].pid:06d}>\n{x}\n<P{ps[1].pid:06d}>\n{y}'
        return guard_paragraphs(ps, model_reply_to_text(reply, ps), ps)
    assert guard(a, edited_b) == {}                              # each line edited on its own
    assert set(guard(a + ' ' + edited_b, edited_b)) == {ps[0].pid}  # second line also in the first
    assert set(guard(a, a)) == {ps[1].pid}                       # the first line copied into the second


PARAS = [
    '롤랜드는 천천히 고개를 들어 사막 저편을 바라보았다. 바람이 거세게 불어 모래가 얼굴을 때렸다. 그는 총을 허리에 찬 채 다시 걷기 시작했다.',
    '"어디로 가는 거야?" 에디가 물었다.',
    '"서쪽으로. 탑이 있는 곳으로 간다." 롤랜드가 대답했다.',
    '수잔나는 휠체어에 앉아 두 사람을 번갈아 보았다. 그녀의 눈에는 걱정이 가득했다. 하지만 아무 말도 하지 않았다.',
    '그날 밤 그들은 작은 모닥불 곁에서 잠이 들었다. 별이 유난히 밝았고, 멀리서 늑대 울음소리가 세 번 들려왔다.',
    '"내일은 일찍 떠나야 해요." 수잔나가 조용히 말했다.',
    '제이크는 고개를 끄덕이며 배낭을 정리했다. 안에는 빵 두 조각과 물병 하나가 들어 있었다.',
    '아침이 밝자 그들은 다시 길을 나섰다. 길은 끝없이 이어져 있었다.',
]


class Model:
    """Edits every paragraph faithfully except paragraph `bad` (1-based), damaged by `damage`;
    answers the continuity review with `review`."""
    name = 'local'

    def __init__(self, damage=None, bad=4, review='SAME'):
        self.damage, self.bad, self.review = damage, bad, review
        self.edits = self.reviews = 0

    def translate(self, req, key):
        if '수정문:' in req.user_prompt:
            self.reviews += 1
            return TranslationResponse(self.review)
        hits = list(re.finditer(r'(?m)^<P(\d{6})>\n([^\n]*)', req.user_prompt))
        if not hits:
            return TranslationResponse('')
        self.edits += 1
        out = []
        for m in hits:
            pid, text = int(m.group(1)), m.group(2).replace('바라보았다', '내다보았다')
            if pid == self.bad and self.damage:
                text = self.damage(text)
            out.append(f'<P{pid:06d}>\n{text}')
        return TranslationResponse('\n\n'.join(out))


def _run(tmp_path, model, names=False, log=False):
    src = tmp_path / 'book.ko.txt'
    text = '\n\n'.join(PARAS)
    src.write_text(text, encoding='utf-8')
    links = tmp_path / 'links'
    if names:
        record_translation(src, text, [], {'a': '수잔나', 'b': '에디', 'c': '롤랜드', 'd': '제이크'}, root=links)
    out = tmp_path / 'book.ko.refined.txt'
    result = run_refinement(src, out, model, 'm', 'local', checkpoint_dir=tmp_path / 'cache',
                            links_root=links, punct=True, log_path=(tmp_path / 'run.log') if log else None)
    return result, out.read_text(encoding='utf-8-sig').split('\n\n')


def test_faithful_run_adds_no_request_and_keeps_every_edit(tmp_path):
    m = Model()
    result, out = _run(tmp_path, m)
    assert result['issues'] == 0 and m.reviews == 0 and m.edits == 1
    assert '사막 저편을 내다보았다' in out[0]


def test_unrelated_neighbour_added_number_held_without_a_request(tmp_path):
    damages = {
        'unrelated': lambda t: '거대한 용이 하늘을 날아 성으로 향했다. 왕은 군대를 모아 전쟁을 준비했다. 백성들은 두려움에 떨었다.',
        'neighbour': lambda t: PARAS[4],
        'added': lambda t: t + ' 그녀는 문득 어린 시절의 고향 집을 떠올렸다.',
    }
    for kind, damage in damages.items():
        d = tmp_path / kind; d.mkdir()
        m = Model(damage)
        result, out = _run(d, m)
        assert out[3] == PARAS[3], kind
        assert result['issues'] == 1 and m.reviews == 0, kind
        assert '사막 저편을 내다보았다' in out[0]        # the other edits are kept
    d = tmp_path / 'number'; d.mkdir()
    m = Model(lambda t: t.replace('세 번', '다섯 번'), bad=5)
    result, out = _run(d, m)
    assert out[4] == PARAS[4] and result['issues'] == 1 and m.reviews == 0


def test_dropped_sentence_and_changed_name_follow_the_review(tmp_path):
    drop = lambda t: t.replace(' 하지만 아무 말도 하지 않았다.', '')
    swap = lambda t: t.replace('수잔나', '에디')
    for kind, damage, names in (('drop', drop, False), ('name', swap, True)):
        for review, kept in (('CHANGED', False), ('SAME', True)):
            d = tmp_path / f'{kind}-{review}'; d.mkdir()
            m = Model(damage, review=review)
            result, out = _run(d, m, names)
            assert m.reviews == 1 and m.edits == 1, (kind, review)       # one short review, no re-ask
            assert (out[3] != PARAS[3]) == kept, (kind, review)
            assert result['issues'] == (0 if kept else 1)
            assert '사막 저편을 내다보았다' in out[0]


def test_review_failure_keeps_the_original(tmp_path):
    from novel_translator.providers.base import ProviderError, ErrorKind

    class Down(Model):
        def translate(self, req, key):
            if '수정문:' in req.user_prompt:
                raise ProviderError(ErrorKind.TRANSIENT, 'server busy')
            return super().translate(req, key)
    m = Down(lambda t: t.replace(' 하지만 아무 말도 하지 않았다.', ''))
    result, out = _run(tmp_path, m)
    assert out[3] == PARAS[3] and result['issues'] == 1


# --- remaining time of 한국어 소설 재정비 (v2.7.2) ----------------------------------------
def test_run_reports_work_done_up_to_the_total(tmp_path):
    seen = []
    src = tmp_path / 'b.ko.txt'
    src.write_text('\n\n'.join(PARAS * 6), encoding='utf-8')
    run_refinement(src, tmp_path / 'o.txt', Model(), 'm', 'local', checkpoint_dir=tmp_path / 'c',
                   links_root=tmp_path / 'l', max_items=8, on_stats=lambda d: seen.append(dict(d)))
    done = [d['work_done'] for d in seen]
    assert done == sorted(done) and done[-1] == seen[-1]['work_total'] > 0


def test_time_left_follows_the_work_not_the_paragraph_count(monkeypatch):
    from types import SimpleNamespace
    from novel_translator.ui import refinement_run_dialog as dlg
    now = [1000.0]
    monkeypatch.setattr(dlg.time, 'monotonic', lambda: now[0])
    # 25 minutes in: a third of the paragraphs (short dialogue) but a tenth of the work done.
    me = SimpleNamespace(_counts=(3000, 9000, 0), _base=(now[0] - 1500, 0, 0.0, 0),
                         _stats={'work_total': 100000.0, 'work_done': 10000.0, 'run_done': 3000})
    per_min, left = dlg.RefinementRunDialog._pace(me)
    assert per_min == 120 and abs(left - 1500 * 9) < 1            # 225 minutes, not 50
    me._stats = {}; me._base = (now[0] - 1500, 0)                  # a worker without work counts
    assert abs(dlg.RefinementRunDialog._pace(me)[1] - 3000) < 1


def test_resumed_run_counts_only_its_own_work(tmp_path, monkeypatch):
    """A stopped run is resumed: most paragraphs were finished, a few held (원문 보존) inside
    finished groups are asked again. The paragraphs finished before the stop are reported before
    the first request and never counted as this run's work (the estimate said 14 minutes for a
    book of hours: 2026-12-01)."""
    from novel_translator.ui import refinement_run_dialog as dlg
    from types import SimpleNamespace
    src = tmp_path / 'b.ko.txt'
    paras = PARAS * 10                                     # 80 paragraphs, 10 groups of 8
    src.write_text('\n\n'.join(paras), encoding='utf-8')
    held = {4, 13, 22, 31, 40}                             # one held paragraph in each of the first 5 groups

    stop = [False]
    unrelated = '거대한 용이 하늘을 날아 성으로 향했다. 왕은 군대를 모아 전쟁을 준비했다. 백성들은 두려움에 떨었다.'
    m = Model()
    plain = m.translate

    def first_translate(req, key):
        text = plain(req, key).text
        for pid in held:                                   # those paragraphs come back unrelated: held
            text = re.sub(rf'(<P{pid:06d}>\n)[^\n]*', lambda mm: mm.group(1) + unrelated, text)
        if m.edits >= 6:                                   # stop once six groups are done
            stop[0] = True
        return TranslationResponse(text)
    m.translate = first_translate
    kw = dict(checkpoint_dir=tmp_path / 'c', links_root=tmp_path / 'l', max_items=8)
    r1 = run_refinement(src, tmp_path / 'o.txt', m, 'm', 'local', stop=lambda: stop[0], **kw)
    assert r1['status'] == 'stopped' and r1['issues'] == len(held)
    done_before = r1['done']
    assert 30 <= done_before < 80 - len(held)

    events, stats, progress = [], [], []
    m2 = Model()
    run_refinement(src, tmp_path / 'o.txt', m2, 'm', 'local',
                   on_stats=lambda d: (stats.append(dict(d)), events.append(('stats', dict(d)))),
                   event=lambda msg: events.append(('event', msg)),
                   progress=lambda a, b, c: events.append(('progress', a)), **kw)
    first = next(i for i, e in enumerate(events) if e[0] == 'event' and str(e[1]).startswith('윤문 요청'))
    before = [e for e in events[:first]]
    assert ('progress', done_before) in before                     # earlier work shown up front
    last_stats = [e[1] for e in before if e[0] == 'stats'][-1]
    assert last_stats['work_done'] == 0 and last_stats['run_paragraphs'] == 80 - done_before - len(held)   # judged ones wait for the retry (v2.8.0.5)
    final = stats[-1]
    assert final['run_done'] == 80 - done_before - len(held) and final['work_done'] == final['work_total']
    # The window's estimate, a quarter of the way into this run's own work: what is left of
    # this run, not of the paragraphs finished before.
    quarter = next(d for d in stats if d['work_done'] >= final['work_total'] / 4)
    now = [5000.0]
    monkeypatch.setattr(dlg.time, 'monotonic', lambda: now[0])
    me = SimpleNamespace(_counts=(done_before + quarter['run_done'], 80, 0),
                         _base=(now[0] - 600, done_before, 0.0, 0), _stats=quarter)
    left = dlg.RefinementRunDialog._pace(me)[1]
    assert abs(left - 600 / quarter['work_done'] * (quarter['work_total'] - quarter['work_done'])) < 1
    assert left > 600                                              # about three times the time spent, not minutes


# --- a refinement no longer stops on one model error (v2.7.2, 2026-12-01) -----------------
def test_server_repeat_abort_is_a_loop_retried_with_less_repetition(monkeypatch):
    """Ollama's "prediction aborted, token repeat limit reached" stopped a refinement at 50%:
    it was taken for a server fault. It is the model looping: asked once more with repetition
    held back, then reported as a loop."""
    import json as _json
    from novel_translator.providers import local_llm as ll
    from novel_translator.providers.base import TranslationRequest, ProviderError, is_loop_error
    sent = []

    class S:
        status_code = 200
        def __init__(self, lines): self.lines = lines
        def iter_lines(self):
            for x in self.lines: yield _json.dumps(x).encode()
        def close(self): pass
    abort = [{'message': {'content': '<P000001>\n그는'}, 'done': False},
             {'error': 'prediction aborted, token repeat limit reached'}]
    good = [{'message': {'content': '<P000001>\n린위가 웃었다.'}, 'done': False},
            {'message': {'content': ''}, 'done': True, 'done_reason': 'stop'}]
    answers = [abort, good]

    def post(url, headers=None, json=None, timeout=None, stream=False):
        sent.append(json); return S(answers[len(sent) - 1])
    monkeypatch.setattr(ll.requests, 'post', post)
    p = ll.LocalLLMProvider()
    req = TranslationRequest('m', 's', '[SOURCE - q]\n<P000001>\n林雨笑了。')
    assert p.translate(req, 'local').text == '<P000001>\n린위가 웃었다.' and len(sent) == 2
    assert sent[1]['options']['repeat_penalty'] > 1.1
    sent.clear(); answers[:] = [abort, abort]
    with pytest.raises(ProviderError) as e:
        p.translate(req, 'local')
    assert is_loop_error(e.value) and len(sent) == 2


def test_refinement_splits_a_looping_group_and_waits_out_a_busy_server(tmp_path, monkeypatch):
    from novel_translator import refinement_runtime as rr
    from novel_translator.providers.base import ProviderError, ErrorKind, LOOP_MARK
    monkeypatch.setattr(rr, 'TRANSIENT_WAITS', (0.01, 0.01, 0.01))

    class Flaky(Model):
        def __init__(self):
            super().__init__(); self.calls = 0
        def translate(self, req, key):
            if '<P000004>' in req.user_prompt and '<P000005>' in req.user_prompt and '수정문:' not in req.user_prompt:
                raise ProviderError(ErrorKind.FORMAT, f'로컬 LLM {LOOP_MARK} · 서버가 반복을 감지해 중단함')
            self.calls += 1
            if self.calls in (2, 3):                       # the server is busy twice
                raise ProviderError(ErrorKind.TRANSIENT, '로컬 LLM 일시 오류: server busy')
            return super().translate(req, key)
    m = Flaky()
    lines = []
    monkeypatch.setattr(rr, 'append_run_log', lambda path, line: lines.append(line))
    result, out = _run(tmp_path, m, log=True)
    assert result['status'] == 'completed' and result['issues'] == 0    # every paragraph edited, none lost
    assert '사막 저편을 내다보았다' in out[0]
    text = '\n'.join(lines)
    assert '모델 응답 이상' in text and '일시 오류' in text


def test_refinement_still_stops_when_the_server_stays_down(tmp_path, monkeypatch):
    from novel_translator import refinement_runtime as rr
    from novel_translator.providers.base import ProviderError, ErrorKind
    monkeypatch.setattr(rr, 'TRANSIENT_WAITS', (0.01, 0.01, 0.01))

    class Down(Model):
        def translate(self, req, key):
            self.edits += 1
            raise ProviderError(ErrorKind.TRANSIENT, '로컬 LLM 서버에 연결할 수 없습니다')
    m = Down()
    with pytest.raises(ProviderError):
        _run(tmp_path, m)
    assert m.edits == 4                                            # first try and three waits
