"""Paragraph content checks of a Korean literary edit (v2.7.2).

The checks before v2.7.2 looked at the shape of an edited paragraph (dialogue count, how
much dialogue and narration is left, 존댓말·반말, headings) and asked for the continuity
review only when a whole group changed in length. A single paragraph whose words had
changed while its shape had not reached the result: a passage unrelated to the original,
the paragraph next to it copied in, a sentence left out or made up, a name or a number
changed.

Two levels, both by general rules (no word lists of the book):
- hold_reason(): edits that cannot be a faithful edit. Held at once (the original is
  kept, recorded as 원문 보존); no request is added.
- doubt_reason(): edits that a faithful edit can also produce (sentences condensed, a
  speaker named differently). They go to the continuity review the run already has,
  in one short request per group and only when the group has one; the edit is kept
  when the review finds the meaning unchanged.

The limits were measured against faithful edits that merge, split, reorder and condense
sentences (tests/refine_shift_corpus.py, tests/refine_guard_corpus.py): none of them is
held, and every damaged edit there is held or reviewed."""
from __future__ import annotations
import re

_HANGUL = re.compile(r'[가-힣]')
_SENTENCE = re.compile(r'[^.!?…]+(?:[.!?…]+["\'”’」』)]*|$)')
_STRIP = re.compile(r'[\s"“”‘’\'「」『』.,!?…·~\-—]+')


def bigrams(text: str) -> set:
    t = _STRIP.sub('', text or '')
    return {t[i:i+2] for i in range(len(t) - 1)}


def likeness(a: set, b: set) -> float:
    return 2 * len(a & b) / (len(a) + len(b)) if a and b else 0.0


def _hangul(text: str) -> int:
    return len(_HANGUL.findall(text or ''))


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE.findall(text or '') if s.strip()]


def _cover(part: str, whole: set) -> float:
    b = bigrams(part)
    return len(b & whole) / len(b) if b else 1.0


# --- held at once ----------------------------------------------------------------------
UNRELATED_MIN_BIGRAMS = 12   # both sides this long before "unrelated" is judged
UNRELATED_MAX = 0.12         # faithful edits measured: 0.19 and up; unrelated text: ~0.02
NEIGHBOUR_MIN_BIGRAMS = 8
NEIGHBOUR_LIKE = 0.6         # the edit is this alike to another paragraph sent with it ...
NEIGHBOUR_MARGIN = 0.3       # ... and this much more alike to it than to its own original
NEIGHBOUR_SAME_SOURCE = 0.5  # unless the two originals are themselves this alike (a refrain)
ADDED_MIN = 10               # Hangul letters of a sentence the edit added
ADDED_COVER = 0.15           # of its letter pairs found in the original (faithful: 0.22 and up)
ADDED_GROWTH = 0.7           # and the paragraph grew by this share of that sentence

# Counted numbers: digits, and native numerals spaced before a counter ("세 번", "다섯 명";
# the counter ends there or takes a particle, so "열리다", "세시", "네 개구리" are not numbers).
# 한/하나 are left out ("한 남자" is "a man"), and Sino-Korean ones ("이 년") are ambiguous.
_NATIVE = {'두': 2, '둘': 2, '세': 3, '셋': 3, '석': 3, '네': 4, '넷': 4, '넉': 4, '다섯': 5,
           '여섯': 6, '일곱': 7, '여덟': 8, '아홉': 9, '열': 10, '스무': 20, '스물': 20,
           '서른': 30, '마흔': 40, '쉰': 50, '예순': 60, '일흔': 70, '여든': 80, '아흔': 90}
_COUNTER = (r'(?:번째|번|명|개|살|시간|시|분|초|일|년|달|주일|주|마리|권|잔|채|장|걸음|차례|사람|배|발|척|벌|켤레|송이|그루|칸|층|리|대)')
_NUMBER = re.compile(r'(?<![0-9])[0-9][0-9,.]*(?![0-9])|(?<![가-힣])(' + '|'.join(sorted(_NATIVE, key=len, reverse=True))
                     + r')[ \t](?=' + _COUNTER + r'(?:[^가-힣]|$|[이가은는을를의에도만씩째쯤나뿐밖과와로으들]))')


def numbers(text: str) -> set:
    out = set()
    for m in _NUMBER.finditer(text or ''):
        if m.group(1):
            out.add(_NATIVE[m.group(1)])
        else:
            v = m.group(0).rstrip(',.').replace(',', '')
            out.add(int(v) if v.isdigit() else v)     # "3명" and "세 명" are the same number
    return out


def hold_reason(original: str, body: str, others=()) -> str:
    """Why this edit is no edit of `original` at all ('' when it may be one). `others` are
    the original paragraphs sent with it (the group and the context before and after)."""
    o_bi, b_bi = bigrams(original), bigrams(body)
    if len(o_bi) >= UNRELATED_MIN_BIGRAMS and len(b_bi) >= UNRELATED_MIN_BIGRAMS \
            and likeness(o_bi, b_bi) < UNRELATED_MAX:
        return '원문과 다른 내용'
    if len(b_bi) >= NEIGHBOUR_MIN_BIGRAMS:
        own = likeness(b_bi, o_bi)
        for other in others:
            x_bi = bigrams(other)
            if len(x_bi) < NEIGHBOUR_MIN_BIGRAMS or likeness(x_bi, o_bi) >= NEIGHBOUR_SAME_SOURCE:
                continue
            near = likeness(b_bi, x_bi)
            if near >= NEIGHBOUR_LIKE and near >= own + NEIGHBOUR_MARGIN:
                return '이웃 문단 내용'
    grown = _hangul(body) - _hangul(original)
    if grown > 0:
        for s in _sentences(body):
            n = _hangul(s)
            if n >= ADDED_MIN and grown >= n * ADDED_GROWTH and _cover(s, o_bi) < ADDED_COVER:
                return '원문에 없는 문장'
    before = numbers(original)
    if before and numbers(body) - before:
        return '숫자 바뀜'
    return ''


# --- reviewed --------------------------------------------------------------------------
DROPPED_MIN = 10             # Hangul letters of an original sentence that seems left out
DROPPED_COVER = 0.2          # of its letter pairs still found in the edit
DROPPED_LOSS = 0.8           # and the paragraph lost this share of that sentence
DOUBT_LIKENESS = 0.2         # a long edit this unlike its original (faithful: 0.19 and up)


def doubt_reason(original: str, body: str, names=()) -> str:
    """Why this edit needs the continuity review ('' when it does not)."""
    o_bi, b_bi = bigrams(original), bigrams(body)
    lost = _hangul(original) - _hangul(body)
    if lost > 0:
        for s in _sentences(original):
            n = _hangul(s)
            if n >= DROPPED_MIN and lost >= n * DROPPED_LOSS and _cover(s, b_bi) < DROPPED_COVER:
                return '문장 빠짐 의심'
    gone = [n for n in names if len(n) >= 2 and n in original and n not in body]
    new = [n for n in names if len(n) >= 2 and n in body and n not in original]
    if gone and new:
        return '이름 바뀜 의심(' + gone[0] + '→' + new[0] + ')'
    if not numbers(original) and numbers(body):
        return '숫자 생김'
    if len(o_bi) >= UNRELATED_MIN_BIGRAMS and len(b_bi) >= UNRELATED_MIN_BIGRAMS \
            and likeness(o_bi, b_bi) < DOUBT_LIKENESS:
        return '내용 차이 큼'
    return ''


# A deliberately narrow direct replacement check. A missing name alone is NOT an error:
# literary editing may use a pronoun, omit a repeated subject or change a particle.
# Only a single aligned Hangul word occupying the same grammatical slot, with unchanged
# neighbouring words, is considered here. The confirmed speech table provides stronger
# evidence that a glossary value is a person's name rather than a common noun.
_NAME_WORD = re.compile(r'[가-힣]+|[^\s가-힣]+')
_NAME_PARTICLES = ('에게서', '한테서', '에게', '한테', '께서', '께', '이랑',
                   '으로', '은', '는', '이', '가', '을', '를', '의', '과', '와', '도', '만', '로')
# These are ordinary Korean substitutions, not evidence of a renamed character.
_NON_NAME_REPLACEMENTS = frozenset(('그', '그녀', '그들', '자신', '자기', '저', '나', '너',
                                  '당신', '우리', '본인', '그분', '이분', '저분', '누군가'))


def direct_name_change(original: str, body: str, terms, speakers=()) -> tuple[str, bool]:
    """Return (reason, hard) for a high-evidence substitution, not general absence.

    Hard protection requires the original to occur both in the confirmed glossary and
    in the translation's speech table. Other confirmed terms are diagnostic only,
    without imposing a new rejection or model request. Standalone Korean texts/guessed names are never hardened.
    """
    if not terms or original == body:
        return '', False
    from difflib import SequenceMatcher
    from .refinement_analysis import _STOP, _ADDRESS  # existing person-candidate exclusions
    a, b = _NAME_WORD.findall(original or ''), _NAME_WORD.findall(body or '')
    if min(len(a), len(b)) < 3 or max(len(a), len(b)) > 500:
        return '', False
    ops = SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    soft = ''
    for idx, (tag, i, j, k, l) in enumerate(ops):
        if tag != 'replace' or j-i != 1 or l-k != 1:
            continue
        # Anchor on both sides; at a paragraph edge require at least two adjacent
        # unchanged tokens. Do not guess an alignment across a rewritten passage.
        left = ops[idx-1][2]-ops[idx-1][1] if idx and ops[idx-1][0] == 'equal' else 0
        right = ops[idx+1][2]-ops[idx+1][1] if idx+1 < len(ops) and ops[idx+1][0] == 'equal' else 0
        if not ((left and right) or (i == k == 0 and right >= 2) or
                (j == len(a) and l == len(b) and left >= 2)):
            continue
        old, new = a[i], b[k]
        for particle in _NAME_PARTICLES:
            if not old.endswith(particle) or not new.endswith(particle):
                continue
            before, after = old[:-len(particle)], new[:-len(particle)]
            if (before not in terms or not 2 <= len(before) <= 8 or
                    not 2 <= len(after) <= 8 or not _HANGUL.fullmatch(after[0]) or
                    not all(_HANGUL.fullmatch(ch) for ch in after) or
                    before in _STOP or before in _ADDRESS or before in _NON_NAME_REPLACEMENTS or
                    after in _STOP or after in _ADDRESS or after in _NON_NAME_REPLACEMENTS or
                    before in after or after in before):
                continue
            # An unrelated unknown word could be a legitimate title/paraphrase.
            # A known alternate name or a one-syllable substitution is much stronger.
            near = len(before) == len(after) and sum(x != y for x,y in zip(before,after)) == 1
            if not (after in terms or after in speakers or near):
                continue
            why = f'확정 표기 직접 변경 의심({before}→{after})'
            if before in speakers and (after in speakers or near):
                return why, True
            soft = soft or why
    return soft, False
