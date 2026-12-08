"""v2.7.52: a shift the quotation-mark check cannot see is found by length.

A real book (zh, Gemma 4 26B) had a 13-paragraph request that lost four paragraphs and a
10-paragraph one that repeated a line, both saved as "완료". Each translation sat under the
wrong source line, so its length was far off its source, or a line repeated its neighbour.
The texts here are made up (random syllables), with the shapes of those cases.
"""
from __future__ import annotations
import random

import pytest

from novel_translator.providers.base import TranslationResponse, ProviderError, ErrorKind
from novel_translator.orchestrator import TranslationOrchestrator, KeyState
from novel_translator.validation import length_shift, length_shift_suspect

HANZI = '的一是不了人我在有他这中大来上国个到说们为子和你地出道也时年得就那要下以生会自着去之过家学对可她里后小么心多天而能好都然没日于起还发成事只作当想看文无开手十用主行方又如前所本见经头面公同三已老从动两长知民样现分将外但身些与高意进把法此实回二理美点月明其种声全工己话儿者向情部正名定女问力机给等几很业最间新什打便位因重被走电四第门相次东政海口使教西再平真听世气信北少关并内加化由却代军产入先山五太水万市眼体别处总才场师书社尔'
SYL = [chr(c) for c in range(0xAC00, 0xD7A4, 37)]


def zh(rng, n):
    return ''.join(rng.choice(HANZI) for _ in range(n)) + '。'


def ko(rng, n):
    words, left = [], n
    while left > 0:
        k = min(left, rng.randint(2, 5)); left -= k
        words.append(''.join(rng.choice(SYL) for _ in range(k)))
    return ' '.join(words) + '.'


def tagged(rows):
    return '\n\n'.join(f'<P{i + 1:06d}>\n{x}' for i, x in enumerate(rows))


def book(seed, n=14, lo=14, hi=90, ratio=1.45, noise=0.35):
    rng = random.Random(seed)
    src = [zh(rng, rng.randint(lo, hi)) for _ in range(n)]
    out = [ko(rng, max(4, int(len(s) * ratio * rng.uniform(1 - noise, 1 + noise)))) for s in src]
    return src, out


# ---------------------------------------------------------------- the check itself

@pytest.mark.parametrize('seed', range(60))
def test_aligned_chunks_with_natural_length_spread_are_not_flagged(seed):
    src, out = book(seed)
    assert length_shift_suspect(tagged(src), tagged(out), 'zh') == ''


@pytest.mark.parametrize('seed', range(30))
def test_a_dropped_paragraph_and_the_shift_after_it_are_found(seed):
    src, out = book(seed + 100)
    # paragraph 5 skipped: every later ID holds its neighbour's translation, the last repeats
    shifted = out[:4] + out[5:] + [out[-1]]
    assert length_shift_suspect(tagged(src), tagged(shifted), 'zh') != ''


def test_two_lines_merged_then_a_repeated_line_is_found():
    """The 55th-chapter shape: two source lines in one translation, the rest one line early,
    the last translated twice."""
    src, out = book(7)
    merged = out[:3] + [out[3] + ' ' + out[4]] + out[5:] + [out[-1]]
    assert length_shift_suspect(tagged(src), tagged(merged), 'zh').startswith('같은 번역이 두 번 나옴')


def test_a_one_character_source_line_that_came_back_as_a_sentence_counts():
    rng = random.Random(3)
    src, out = book(11)
    src.insert(6, '道。'); out.insert(6, ko(rng, 40))        # holds the next line's translation
    out[7] = ko(rng, 8)                                       # and that line got a scrap
    assert length_shift(tagged(src), tagged(out), 'zh')[0] >= 2


def test_a_line_repeated_by_the_source_is_not_a_duplicate():
    src, out = book(5)
    src[6] = src[5]; out[6] = out[5]                          # the book itself says it twice
    assert length_shift_suspect(tagged(src), tagged(out), 'zh') == ''


def test_short_lines_and_tiny_chunks_are_not_judged():
    rng = random.Random(9)
    src = ['“嗯。”', '“好。”', '“走吧。”', '“是。”'] * 3
    out = [ko(rng, rng.choice([2, 30])) for _ in src]      # wildly different lengths, all short sources
    assert length_shift(tagged(src), tagged(out), 'zh')[0] == 0
    s, o = book(2, n=2)
    assert length_shift(tagged(s), tagged(o[::-1]), 'zh') == (0, 0)


def test_one_odd_paragraph_alone_is_not_a_shift():
    src, out = book(21)
    out[5] = ko(random.Random(1), 4)                         # one line translated very briefly
    assert length_shift_suspect(tagged(src), tagged(out), 'zh') == ''


def test_excluded_paragraphs_are_not_judged():
    src, out = book(31)
    out[4] = src[4]; out[5] = src[5]                         # ⟦NT_SKIP⟧: the source is kept
    assert length_shift_suspect(tagged(src), tagged(out), 'zh', ignore_pids={5, 6}) == ''


@pytest.mark.parametrize('lang', ['ja', 'en'])
def test_other_languages_use_their_own_units(lang):
    rng = random.Random(4)
    if lang == 'en':
        words = 'the a he she went said looked back at door window rain night long quiet road'.split()
        src = [' '.join(rng.choice(words) for _ in range(rng.randint(12, 40))) + '.' for _ in range(14)]
        out = [ko(rng, max(4, int(sum(c.isalpha() for c in s) * 0.33 * rng.uniform(0.7, 1.3)))) for s in src]
    else:
        kana = 'あいうえおかきくけこさしすせそたちつてとなにぬねのはひふへほまみむめもやゆよらりるれろわをん'
        src = [''.join(rng.choice(kana + HANZI[:40]) for _ in range(rng.randint(16, 80))) + '。' for _ in range(14)]
        out = [ko(rng, max(4, int(len(s) * 0.8 * rng.uniform(0.7, 1.3)))) for s in src]
    assert length_shift_suspect(tagged(src), tagged(out), lang) == ''
    shifted = out[:4] + out[5:] + [out[-1]]
    assert length_shift_suspect(tagged(src), tagged(shifted), lang) != ''


# ---------------------------------------------------------------- orchestrator: every engine, first requests only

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
    return TranslationOrchestrator(provider, [KeyState('K', 'k', 'k', True)], 'm', retries=1,
                                   sleep_fn=lambda s: None, target_rpm=1e9, min_rpm=1e9, max_rpm=1e9,
                                   provider_id=provider_id)


def _pair(seed=100, n=10):
    src, out = book(seed, n=n)
    return tagged(src), tagged(out[:2] + out[3:] + [out[-1]]), tagged(out)


@pytest.mark.parametrize('n', [5, 10, 13])
def test_a_local_request_of_any_size_is_sent_back_at_once(n):
    source, shifted, _ = _pair(n=n)
    prov = OneShot(shifted); orch = _orch(prov)
    with pytest.raises(ProviderError) as e:
        orch.translate_chunk(_profile(), source, {})
    assert e.value.kind == ErrorKind.FORMAT and e.value.message.startswith('문단 밀림 의심')
    assert prov.calls == 1


def test_cloud_engines_are_checked_too_and_ask_again():
    source, shifted, _ = _pair()
    prov = OneShot(shifted, 'gemini'); orch = _orch(prov, 'gemini')
    with pytest.raises(ProviderError) as e:
        orch.translate_chunk(_profile(), source, {})
    assert e.value.message.startswith('문단 밀림 의심') and prov.calls == 2     # retried once, then handed back


def test_aligned_answers_pass_and_small_recovery_pieces_are_not_judged():
    source, shifted, good = _pair()
    assert _orch(OneShot(good)).translate_chunk(_profile(), source, {})[0]
    # a recovery piece of 9+ paragraphs is still judged (the worker halves it again) ...
    with pytest.raises(ProviderError):
        _orch(OneShot(shifted)).translate_chunk(_profile(), source, {}, recovery_mode=True)
    # ... one of 8 or fewer is not: halving always ends, nothing is left untranslated
    source8, shifted8, _ = _pair(n=8)
    assert _orch(OneShot(shifted8)).translate_chunk(_profile(), source8, {}, recovery_mode=True)[0]


# ---------------------------------------------------------------- worker: a shifted saved chunk is translated again

def test_saved_shifted_chunks_are_found_on_resume():
    from types import SimpleNamespace
    import novel_translator.ui.worker as worker_mod
    src_a, out_a = book(201); src_b, out_b = book(202)
    def chunk(i, src):
        paras = [SimpleNamespace(pid=i * 100 + k + 1, text=t) for k, t in enumerate(src)]
        return SimpleNamespace(index=i, paragraphs=paras,
                               source_text='\n\n'.join(f'<P{p.pid:06d}>\n{p.text}' for p in paras))
    a, b = chunk(0, src_a), chunk(1, src_b)
    good = '\n\n'.join(f'<P{p.pid:06d}>\n{t}' for p, t in zip(a.paragraphs, out_a))
    bad_rows = out_b[:4] + out_b[5:] + [out_b[-1]]
    bad = '\n\n'.join(f'<P{p.pid:06d}>\n{t}' for p, t in zip(b.paragraphs, bad_rows))
    w = SimpleNamespace(profile=SimpleNamespace(source_language='zh'))
    found = worker_mod.TranslationWorker._shifted_chunks(w, {0: a, 1: b}, {0: good, 1: bad}, set())
    assert set(found) == {1}
    assert worker_mod.TranslationWorker._shifted_chunks(w, {0: a, 1: b}, {0: good, 1: bad}, {1}) == {}


# ---------------------------------------------------------------- worker end to end: the book comes out aligned

def test_a_model_that_drops_a_line_in_larger_requests_still_gives_an_aligned_book(tmp_path):
    import re
    from test_refusal_recovery import _source, TAG_BLOCK
    from test_v20_review_fixes import Gemini, build, _output

    class LengthLocal:
        """Korean as long as the source (×1.45), naming its paragraph; requests of more than
        six paragraphs come back with the third one skipped and the last repeated."""
        name = 'local'; last_usage = None

        def __init__(self):
            self.sizes = []

        def translate(self, request, api_key):
            rows = TAG_BLOCK.findall(_source(request.user_prompt)); self.sizes.append(len(rows))
            rng = random.Random(len(rows))
            bodies = [f'번역{p} ' + ko(rng, int(len(b) * 1.45)) for p, b in rows]
            if len(rows) > 6:
                bodies = bodies[:2] + bodies[3:] + [bodies[-1]]
            return TranslationResponse('\n\n'.join(f'<P{p}>\n{b}' for (p, _), b in zip(rows, bodies)), 'stop', {})

    rng = random.Random(77)
    lines = [zh(rng, rng.randint(14, 70)) for _ in range(60)]
    loc = LengthLocal()
    w, chunks, events = build(tmp_path, lines, Gemini(block=lambda p, s: True), loc)
    w.run()
    out = _output(tmp_path)
    nums = [int(m) for m in re.findall(r'번역(\d{6})', out)]
    assert nums == sorted(nums) and len(nums) == len(set(nums)) == 60, 'a translation sits under the wrong paragraph'
    assert any('문단 밀림 의심' in e for e in events)
    assert max(loc.sizes) > 6 and min(loc.sizes) <= 6         # sent back in smaller pieces


def test_a_line_repeated_far_apart_in_one_chunk_is_found():
    src, out = book(41)
    out[9] = out[2]                                          # paragraph 10 holds paragraph 3's translation
    assert length_shift_suspect(tagged(src), tagged(out), 'zh').startswith('같은 번역이 두 번 나옴')


def test_a_line_repeated_across_a_chunk_boundary_is_found_on_resume():
    from types import SimpleNamespace
    import novel_translator.ui.worker as worker_mod
    from novel_translator.validation import repeated_across
    src_a, out_a = book(301); src_b, out_b = book(302)
    out_b[0] = out_a[-1]                                     # the next chunk starts with the last line again
    def chunk(i, src):
        paras = [SimpleNamespace(pid=i * 100 + k + 1, text=t) for k, t in enumerate(src)]
        return SimpleNamespace(index=i, paragraphs=paras,
                               source_text='\n\n'.join(f'<P{p.pid:06d}>\n{p.text}' for p in paras))
    a, b = chunk(0, src_a), chunk(1, src_b)
    ta = '\n\n'.join(f'<P{p.pid:06d}>\n{t}' for p, t in zip(a.paragraphs, out_a))
    tb = '\n\n'.join(f'<P{p.pid:06d}>\n{t}' for p, t in zip(b.paragraphs, out_b))
    assert repeated_across(a.source_text, ta, b.source_text, tb)
    w = SimpleNamespace(profile=SimpleNamespace(source_language='zh'))
    assert set(worker_mod.TranslationWorker._shifted_chunks(w, {0: a, 1: b}, {0: ta, 1: tb}, set())) == {1}
    src_b[0] = src_a[-1]                                     # the book itself repeats the line: not a fault
    b = chunk(1, src_b)
    assert not repeated_across(a.source_text, ta, b.source_text, tb)


def test_system_lines_that_differ_only_in_numbers_are_not_repeats():
    from novel_translator.validation import _same_line
    a = '띵 시스템 알림 축하합니다 숙주님 경험치 100점을 획득하셨습니다'.replace(' ', '')
    b = a.replace('100', '500')
    assert not _same_line(a, b) and _same_line(a, a + '네')


def test_a_chunk_is_sent_again_for_a_shift_only_once_per_job(tmp_path):
    from novel_translator.storage import Database
    db = Database(tmp_path / 't.db')
    pid = db.create_project('a.txt', 'zh', 'zh-ko', 'sha', '')
    assert db.shift_redone(pid) == set()
    db.mark_shift_redone(pid, [3, 7])
    assert db.shift_redone(pid) == {3, 7}
    other = db.create_project('b.txt', 'zh', 'zh-ko', 'sha2', '')
    assert db.shift_redone(other) == set()
    db.remove_projects([pid])
    assert db.shift_redone(pid) == set()
