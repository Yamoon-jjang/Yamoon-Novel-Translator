"""v2.7.54: a dialogue line dropped with only narration left, a paragraph shrunk to a word,
and the final check of all saved chunks before the job is reported finished.

The shapes come from a real Chinese book (Gemma 4 26B): 「我換好了。」… came back as narration
only, the next paragraph as "음.", and one paragraph was lost; a speech + narration paragraph
split over its neighbours. The texts are made up.
"""
from __future__ import annotations
import random
from types import SimpleNamespace

from novel_translator.chunking import Chunk, Paragraph
from novel_translator.validation import (
    mixed_up_run, speech_lost, narration_collapsed, structure_targets, structure_shift_suspect)

HANZI = '的一是不了人我在有他这中大来上国个到说们为子和你地出道也时年得就那要下以生会自着去之过家学对可她里后小么心多天而能好都然没日于起还发成事只作当想看文无开手十用主行方又如前所本见经头面公同'
KO = '그는 천천히 고개를 돌려 그녀를 바라보았다 방 안에는 고요한 정적만이 흘렀다'


def zh(rng, n):
    return ''.join(rng.choice(HANZI) for _ in range(n))


def tag(d):
    return '\n\n'.join(f'<P{k:06d}>\n{v}' for k, v in d.items())


def book(rng, n=10):
    src, out = {}, {}
    for i in range(1, n + 1):
        if i % 2:
            src[i] = f'「{zh(rng, 8)}。」{zh(rng, 25)}。'
            out[i] = f'"{KO[:12]}." {KO}.'
        else:
            src[i] = zh(rng, 40) + '。'
            out[i] = KO + '. ' + KO[:20] + '.'
    return src, out


def test_clean_chunk_is_not_flagged():
    src, out = book(random.Random(1))
    assert mixed_up_run(src, out, list(src), 'zh') == []
    assert structure_shift_suspect(tag(src), tag(out), 'zh') == ''


def test_shrunk_paragraph_and_lost_dialogue_are_caught():
    src, out = book(random.Random(2))
    out[4] = '"음."'                          # 40 source characters came back as one word
    assert narration_collapsed(src[4], out[4], 'zh')
    run = mixed_up_run(src, out, list(src), 'zh')
    assert run == [2, 3, 4, 5, 6]              # two lines on each side go again one by one
    targets, why = structure_targets(tag(src), tag(out), 'zh')
    assert set(run) <= set(targets) and '뒤섞임' in why
    src2, out2 = book(random.Random(3))
    out2[3] = KO + '.'                         # dialogue gone, narration left …
    out2[5] = KO + ' 그리고 ' + KO + '.'       # … and again two lines later
    assert speech_lost(src2[3], out2[3])
    assert mixed_up_run(src2, out2, list(src2), 'zh') == [2, 3, 4, 5, 6]
    assert structure_shift_suspect(tag(src2), tag(out2), 'zh')
    # the same paragraph alone (one sign) is left as it is
    src3, out3 = book(random.Random(4)); out3[3] = KO + '.'
    assert mixed_up_run(src3, out3, list(src3), 'zh') == []


def test_sound_effects_and_continued_speech_are_not_flagged():
    rng = random.Random(5)
    src, out = book(rng)
    src[3] = f'「啪！」{zh(rng, 20)}。'; out[3] = '짝! ' + KO + '.'
    src[5] = f'「砰！」{zh(rng, 20)}。'; out[5] = '쾅! ' + KO + '.'
    assert not speech_lost(src[3], out[3]) and not speech_lost(src[5], out[5])
    src[7] = f'「{zh(rng, 30)}。」'; out[7] = KO + '.'       # a speech going on without marks
    src[9] = f'「{zh(rng, 30)}。」'; out[9] = KO + '.'
    assert mixed_up_run(src, out, list(src), 'zh') == []


class _Sig:
    def __init__(self): self.sent = []
    def emit(self, *a): self.sent.append(a[0] if a else '')


class _DB:
    def __init__(self, done): self.done = dict(done); self.marks = {}; self.saved = {}
    def completed_translations(self, pid): return [{'chunk_index': i, 'translation': t} for i, t in self.done.items()]
    def shift_redone_digests(self, pid): return {i: set(v) for i, v in self.marks.items()}
    def mark_shift_redone(self, pid, idx, digest=''):
        for i in idx: self.marks.setdefault(i, set()).add(digest)
    def set_chunk_status(self, pid, i, status, translation=None, **kw):
        self.done[i] = translation; self.saved[i] = status


def _worker(chunks):
    from novel_translator.ui.worker import TranslationWorker as W
    w = W.__new__(W)
    w.chunks = chunks; w.terms = {}; w.profile = SimpleNamespace(source_language='zh')
    w._stop = False; w.issue = _Sig(); w.api_state = _Sig(); w.calls = []
    w._roll_context = lambda prev, text, n: (text or '')[-n:]

    def fake_fix(chunk, text, engines, prev, force=None, force_why=''):
        w.calls.append((chunk.index, list(force or ())))
        return text.replace('"음."', '"응." 그는 그녀를 오래 바라보았다. ' + KO + '.')
    w._structure_fix = fake_fix
    return w


def test_final_check_fixes_once_and_never_loops():
    src, out = book(random.Random(6))
    out[4] = '"음."'
    c = Chunk(0, [Paragraph(k, v) for k, v in src.items()], 100)
    good_src, good_out = book(random.Random(7))
    c2 = Chunk(1, [Paragraph(k + 20, v) for k, v in good_src.items()], 100)
    db = _DB({0: tag(out), 1: tag({k + 20: v for k, v in good_out.items()})})
    w = _worker([c, c2])
    translations = dict(db.done)
    w._final_check(db, 1, translations, [], 3000)
    assert [i for i, _ in w.calls] == [0] and w.calls[0][1] == [2, 3, 4, 5, 6]
    assert db.saved == {0: 'COMPLETED'} and '"음."' not in translations[0]
    assert any('최종 점검 중' in m for m in w.api_state.sent)
    # Run again (an auto-retry round, a resume): the chunk is not asked again.
    w.calls.clear(); w._final_check(db, 1, translations, [], 3000)
    assert w.calls == []
    # Still odd after the fix (the engine kept the bad line): marked, not asked a third time.
    db2 = _DB({0: tag(out)}); w2 = _worker([c])
    w2._structure_fix = lambda chunk, text, *a, **k: (w2.calls.append(1), text)[1]
    for _ in range(3):
        w2._final_check(db2, 1, {0: tag(out)}, [], 3000)
    assert len(w2.calls) == 2, 'one further repair is allowed after an unsuccessful first final check'
    assert db2.done[0] == tag(out) and db2.saved == {}, 'failed repairs never replace the saved translation'
    assert any(mark.startswith('p:2:') for mark in db2.marks[0])
    assert 0 in w2._phase8_shift_pending


def test_final_check_after_a_whole_redo_goes_paragraph_by_paragraph():
    src, out = book(random.Random(8))
    out[4] = '"음."'
    c = Chunk(0, [Paragraph(k, v) for k, v in src.items()], 100)
    from novel_translator.ui.worker import TranslationWorker as W
    db = _DB({0: tag(out)}); db.marks[0] = {W._shift_digest(tag(out))}   # the resume redo left it odd
    w = _worker([c])
    w._final_check(db, 1, dict(db.done), [], 3000)
    assert w.calls[0][1] == list(src)          # every paragraph, each alone
    assert len(db.marks[0]) == 2               # the cap: never a third time
