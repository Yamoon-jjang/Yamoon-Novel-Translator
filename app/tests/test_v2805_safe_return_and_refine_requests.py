"""v2.8.0.5: 12문단 안전 모드에서 돌아오는 길(번역 결과의 문단 자리는 그대로), 그리고 재정비가
버려질 요청을 보내지 않는지. 네트워크 없음."""
import re

from novel_translator.dynamic_requests import DynamicRecoveryGate
from novel_translator.providers.base import ErrorKind, ProviderError, TranslationResponse
from novel_translator.refinement_runtime import run_refinement, settled_issue
from novel_translator.validation import LOCAL_SAFE_PARAGRAPHS
import novel_translator.ui.worker as worker_mod
from test_local_paragraph_cap import MISFIT, QuoteLocal, _sized, assert_aligned, dialogue_novel
from test_v20_review_fixes import Gemini, build

T = worker_mod.TranslationWorker


def stepped(tmp_path):
    w, chunks, events = build(tmp_path, dialogue_novel(60), Gemini(), QuoteLocal())
    for _ in range(3):
        w._note_wide_request(_sized(chunks, 19), MISFIT)
    assert w._wide_stepped_down and w._local_cap() == LOCAL_SAFE_PARAGRAPHS
    return w, chunks, events


def clean(w, chunks, size, n):
    for _ in range(n):
        w._note_wide_request(_sized(chunks, size))


def test_clean_requests_bring_the_cap_back_from_twelve_to_thirty(tmp_path):
    w, chunks, events = stepped(tmp_path)
    clean(w, chunks, 8, 9); assert w._local_cap() == 12
    clean(w, chunks, 8, 1); assert w._local_cap() == 20 and w._wide_stepped_down      # a trial
    clean(w, chunks, 16, 10); assert w._local_cap() == 20 and not w._wide_stepped_down
    clean(w, chunks, 16, 10); assert w._local_cap() == 30
    assert sum('되돌려 봄 (문단' in e for e in events) == 1 and any('제한 해제' in e for e in events)


def test_one_misplaced_trial_request_goes_back_and_waits_longer(tmp_path):
    w, chunks, events = stepped(tmp_path)
    for wait in (10, 20, 40, 40):
        clean(w, chunks, 8, wait - 1); assert w._local_cap() == 12
        clean(w, chunks, 8, 1); assert w._local_cap() == 20
        w._note_wide_request(_sized(chunks, 15), MISFIT); assert w._local_cap() == 12


def test_small_or_failed_requests_are_no_evidence(tmp_path):
    w, chunks, events = stepped(tmp_path)
    clean(w, chunks, 1, 50); assert w._local_cap() == 12                # one paragraph asked again
    clean(w, chunks, 8, 9)
    w._note_wide_request(_sized(chunks, 8), ProviderError(ErrorKind.TRANSIENT, 'timeout'))
    clean(w, chunks, 8, 9); assert w._local_cap() == 12
    clean(w, chunks, 8, 1); assert w._local_cap() == 20
    clean(w, chunks, 8, 50); assert w._wide_stepped_down                # small ones do not finish the trial


def test_lookahead_waits_for_the_cap_instead_of_ending(tmp_path):
    w, chunks, events = stepped(tmp_path)
    w._chunk_label = '청크 1/9'
    gate = w._dynamic_gate = DynamicRecoveryGate(T.LOCAL_ADAPT_RAISE_AFTER, LOCAL_SAFE_PARAGRAPHS)
    gate.begin_chunk(); gate.note(19, False, 'misfit'); w._suspend_dynamic()
    assert gate.state == 'waiting'
    gate.begin_chunk(); gate.note(19, False, 'other'); w._suspend_dynamic()
    assert gate.state == 'blocked'                                      # a hard failure still ends it


class EarlyShift(QuoteLocal):
    """Misplaces requests above 12 only at the start of the book."""
    def translate(self, request, api_key):
        self.shift_above = LOCAL_SAFE_PARAGRAPHS if len(self.sizes) < 24 else None
        return super().translate(request, api_key)


def test_a_whole_book_comes_back_with_every_paragraph_in_place(tmp_path):
    loc = EarlyShift()
    w, chunks, events = build(tmp_path, dialogue_novel(1500), Gemini(block=lambda p, s: True), loc)
    w.run()
    assert any('12문단씩' in e for e in events) and w._local_cap() == 30 and max(loc.sizes[-10:]) > 20
    assert len(assert_aligned(tmp_path)) == 1500


# ---------------------------------------------------------------- 재정비

class Editor:
    name = 'dummy'

    def __init__(self): self.asked = []; self.fail_once = False

    def translate(self, request, key):
        rows = re.findall(r'(?m)^<P(\d{6})>\n([^\n]*)', request.user_prompt)
        if not rows:
            return TranslationResponse('SAME')
        self.asked.append([int(p) for p, _ in rows])
        return TranslationResponse('\n\n'.join(
            f'<P{p}>\n' + b.replace('500명', '600명').replace('어색한', '자연스러운') for p, b in rows))


BOX = ['[작품 소개]', '어색한 줄거리 하나가 길게 이어집니다.', '파일 이름 · n.txt', '[소개 끝]',
       '[간략 요약]', '어색한 요약이 길게 이어집니다.', '[요약 끝]']


def book(tmp_path):
    src = tmp_path / 'n.ko.txt'
    src.write_text('\n'.join(BOX + [('병사 500명이 어색한 걸음으로 성문을 지나갔다.' if i % 10 == 0 else
                                    f'어색한 문장이 이어지는 {i}번째 문단입니다.') for i in range(100)]), encoding='utf-8')
    return src


def test_the_boxes_at_the_top_are_kept_and_never_sent(tmp_path):
    ed = Editor(); out = tmp_path / 'o.txt'
    r = run_refinement(book(tmp_path), out, ed, 'm', 'k', checkpoint_dir=tmp_path / 'c')
    asked = {p for ps in ed.asked for p in ps}
    assert asked == set(range(len(BOX) + 1, len(BOX) + 101))
    lines = out.read_text(encoding='utf-8-sig').splitlines()
    assert lines[:len(BOX)] == BOX and '자연스러운' in lines[len(BOX) + 1] and len(lines) == len(BOX) + 100
    assert r['total'] == len(BOX) + 100 and r['preserved'] == 10


def test_a_resumed_run_does_not_ask_again_for_judged_paragraphs_but_the_retry_does(tmp_path):
    src = book(tmp_path); out = tmp_path / 'o.txt'; ed = Editor()
    kw = dict(checkpoint_dir=tmp_path / 'c', max_items=20)
    r = run_refinement(src, out, ed, 'm', 'k', stop=lambda: len(ed.asked) >= 3, **kw)
    assert r['status'] == 'stopped' and r['issues']
    first = {p for ps in ed.asked for p in ps}; n = len(ed.asked)
    r = run_refinement(src, out, ed, 'm', 'k', **kw)
    again = {p for ps in ed.asked[n:] for p in ps}
    assert r['status'] == 'completed' and r['preserved'] == 10
    done = first - {p for p in first if p in again}
    assert len(again & first) <= 20 and len(done) >= 30      # at most the group cut by the stop
    n = len(ed.asked)
    run_refinement(src, out, ed, 'm', 'k', update_existing=True, **kw)
    assert sum(map(len, ed.asked[n:])) == 10                 # 보존한 문단만 다시 시도: all of them


def test_only_judged_edits_are_settled():
    assert settled_issue('숫자 바뀜 · 원문 보존') and settled_issue('모델 윤문 거부 · 원문 보존')
    for why in ('연속성 검토 실패(분량 변화) · 원문 보존', '모델 응답 이상(x) · 원문 보존',
                '문단 본문 검증 실패 · 원문 보존', 'ValueError: x', ''):
        assert not settled_issue(why)
