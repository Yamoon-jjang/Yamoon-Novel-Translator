"""v2.7.6.1: speech level kept steady between two characters, at translation time.

Two parts, both computed (no model call of their own):

scene_rows   - with a large speech table, the rows of the characters in this chunk (and the
               Korean context right before it) are sent, not all of them: a long table buried
               in every request is followed less well and makes each request longer.
outliers     - after a chunk is translated, the paragraphs where one character speaks to
               another in a different level from the table while the rest of the same scene
               keeps the table's level (반말 here, 하오체 there between the same two people).
               Only clear cases: the speaker named in the narration of that paragraph and the
               only table character there, exactly one table partner of the speaker in the
               chunk, a calm line (no !, no insult), no change of level written in the row's
               note ("어릴 땐 반말", "싸울 땐 …"), and most of the scene already in the table's
               level. Everything else is left as the model wrote it.
"""
from __future__ import annotations

import re

SCENE_ROWS_MIN = 30          # a table this size or smaller is sent whole, as before
OUTLIERS_MAX = 4             # paragraphs asked again in one chunk at most

_FAMILY = {'반말': 'low', '해라체': 'low', '하오체': 'hao', '하게체': 'hao', '해요체': 'polite', '합쇼체': 'polite'}
_CHANGE_NOTE = re.compile(r'때|이후|이전|부터|바뀌|변하|변함|싸울|싸움|화날|화가|어릴|시절|혼인 ?후|결혼 ?후')
_QUOTE = re.compile(r'"([^"]+)"|“([^”]+)”|「([^」]+)」')
_INSULT = re.compile(r'새끼|놈|년아|년이|꺼져|닥쳐|죽여|죽일|개자식|빌어먹|젠장|제기랄|망할|미친')
_SENT = re.compile(r'[^.!?…~]+[.!?…~]*')


def family(level: str) -> str:
    return _FAMILY.get(str(level or '').strip(), '')


def sentence_family(s: str) -> str:
    """'low' (반말 · 해라체), 'hao' (하오체), 'polite' (해요체 · 합쇼체) or '' when unclear."""
    q = re.sub(r'[\s.!?…~,"\'”’]+$', '', (s or '').strip())
    if len(re.findall(r'[가-힣]', q)) < 3 or not re.search(r'[가-힣]$', q):
        return ''
    if re.search(r'(습니다|습니까|십시오|세요|에요|예요|어요|아요|해요|지요|죠|네요|군요|래요|게요|나요|가요|데요|까요|잖아요|거든요)$', q):
        return 'polite'
    if re.search(r'(하오|이오|구려|구료|시오|겠소|었소|았소|했소|없소|있소|않소|되오|이라오|하구려)$', q):
        return 'hao'
    if re.search(r'(요|소|오)$', q):
        return ''          # 보오, 나오, 가요(song) …: not sure enough to act on
    return 'low'


def _names(rows) -> set[str]:
    return {r['speaker'] for r in rows} | {r['listener'] for r in rows}


def scene_rows(rows, terms: dict | None, source_text: str, prev_korean: str = '') -> list[dict]:
    """The rows for characters of this passage; keep a small table whole when the source
    does not establish at least two named participants. A row with a name that cannot be looked for in the source (a role such as
    나 / 엄마, or a name typed into the table that the glossary does not have) is always
    kept: sending a row too many is safe, leaving one out is not."""
    rows = list(rows or [])
    to_src: dict[str, list[str]] = {}
    for src, ko in (terms or {}).items():
        k = str(ko or '').strip()
        if k and src:
            to_src.setdefault(k, []).append(str(src))
    text = source_text or ''
    prev = prev_korean or ''
    present = set()
    current = set()
    for name in _names(rows):
        srcs = to_src.get(name)
        if name in text or any(s in text for s in (srcs or ())):
            current.add(name)
        if not srcs or name in prev or name in current:
            present.add(name)
    if len(rows)<=SCENE_ROWS_MIN and len(current)<2:
        return rows
    # v2.7.8.0: a row with a 호칭 goes whenever its speaker is in the passage: the listener is
    # often called only 嫂子 / 姐 there, and without the row the model wrote 새언니 for 형수.
    def relevant(r):
        if r['speaker'] not in present: return False
        if r['listener'] in present: return True
        if not r.get('address'): return False
        note=str(r.get('note') or '')
        if note.startswith('원문호칭:'):
            from .address_evidence import source_calls
            calls=source_calls(note,r['address'])
            if calls: return any(o in text for o,_ in calls)
            call=note.split(' · ',1)[0].split(':',1)[1].strip()
            return bool(call and call in text)
        return True  # untagged manual address: preserve old fallback
    kept=[r for r in rows if relevant(r)]
    return kept


def _subject(narration: str, names) -> list[str]:
    found = []
    for n in names:
        if re.search(re.escape(n) + r'(?:이|가|은|는|께서)(?![가-힣])', narration) or \
           re.search(re.escape(n) + r'(?:이|가|은|는|께서)\s', narration):
            found.append(n)
    return found


def outliers(source: dict, korean: dict, rows, skip=(), tally: dict | None = None, strict: bool = False) -> list[tuple[int, dict]]:
    """(pid, row) for the paragraphs to ask again, at most OUTLIERS_MAX. skip: pairs not to
    correct. tally (v2.7.6.2), when given, receives {(speaker, listener): (kept, strayed)} for
    every pair whose clear lines were counted in this passage. strict (고정 mode): stray lines are
    corrected even when the scene has more of them than of kept ones."""
    table = {}
    for r in rows or []:
        fam = family(r.get('level'))
        if fam and not _CHANGE_NOTE.search(str(r.get('note') or '')):
            table[(r['speaker'], r['listener'])] = dict(r, family=fam)
    if not table:
        return []
    names = {sp for sp, _ in table} | {li for _, li in table}
    whole = '\n'.join(str(v or '') for v in korean.values())
    in_chunk = {n for n in names if n in whole}
    lines: dict[tuple[str, str], list[tuple[int, bool]]] = {}
    for pid, ko in korean.items():
        ko = str(ko or '')
        quotes = [next(g for g in m.groups() if g is not None) for m in _QUOTE.finditer(ko)]
        if not quotes:
            continue
        narration = _QUOTE.sub(' ', ko)
        mentioned = [n for n in names if n in narration]
        if len(mentioned) != 1:
            continue
        speaker = mentioned[0]
        if not _subject(narration, [speaker]):
            continue
        partners = [li for (sp, li) in table if sp == speaker and li in in_chunk]
        if len(partners) != 1:
            continue
        row = table[(speaker, partners[0])]
        src = str(source.get(pid) or '')
        if '!' in ''.join(quotes) or '！' in src or '!' in src or _INSULT.search(''.join(quotes)):
            continue      # a heated line keeps the level the scene gives it
        fams = {f for q in quotes for s in _SENT.findall(q) for f in [sentence_family(s)] if f}
        if not fams:
            continue
        lines.setdefault((speaker, partners[0]), []).append((pid, fams == {row['family']}))
    out = []
    for key, items in lines.items():
        ok = sum(1 for _, good in items if good)
        bad = [pid for pid, good in items if not good]
        if tally is not None:
            tally[key] = (ok, len(bad))
        if key in skip:
            continue
        if bad and (strict or ok > len(bad)):   # the scene keeps the table's level (고정: always); these lines do not
            out += [(pid, table[key]) for pid in bad]
    out.sort(key=lambda x: x[0])
    return out[:OUTLIERS_MAX]


def keeps_level(korean: str, speaker: str, level_family: str) -> bool:
    """The new paragraph's dialogue is in the expected level (all clear sentences)."""
    quotes = [next(g for g in m.groups() if g is not None) for m in _QUOTE.finditer(korean or '')]
    fams = {f for q in quotes for s in _SENT.findall(q) for f in [sentence_family(s)] if f}
    return bool(fams) and fams == {level_family}




