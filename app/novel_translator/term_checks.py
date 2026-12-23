"""Checks on the names/terms an extraction returned, before they go into the 확정 용어집 (v2.7.9.6).

Two general rules, both local (no request) and fast:

1. 조각 (fragment): a Chinese/Japanese candidate that in this book is only ever a piece of a
   longer word - 龍號 always inside 天龍號 / 巨龍號, 萬大軍 always after a numeral
   (二十萬大軍), 陳東說 = the name 陳東 + "said". Fixing such a piece would force one
   rendering into every longer word, so it is left out and the translation decides.
2. 한자음 그대로 (raw reading): the Korean keeps the plain Sino-Korean reading of a word the
   built-in language pack translates by meaning - 喪屍領主 → 상시령주 while the pack says
   喪屍 = 좀비. Left out, so the pack hint (좀비) applies in the translation instead of a
   wrong fixed rendering. Only words whose pack meaning does not allow that reading count.

Nothing is changed in the translation request; only extraction results are filtered.
"""
from __future__ import annotations

import json
import re
from collections import Counter


_HAN = re.compile(r'[一-鿿]')
_NUMERALS = set('一二三四五六七八九十百千萬万兩两數数幾几零')
_MEASURES = set('支個个名位隻只頭头條条艘輛辆架座群批件張张塊块')
# Characters that follow a name in a sentence (陳東說, 陳東這, 陳東沒) or precede one (向林凡):
# a candidate ending with one is "name + word"; a name merely preceded by one is still a name.
_FUNCTION = set('這这那沒没的了說说在是和也就都把被給给又還还卻却便才再對对向從从跟與与而著着過过叫讓让')

_READINGS: dict[str, str] | None = None


def _readings() -> dict[str, str]:
    global _READINGS
    if _READINGS is None:
        try:
            from .config import CONFIG_DIR
            d = json.loads((CONFIG_DIR / 'hanja_readings.json').read_text(encoding='utf-8'))
            _READINGS = dict(zip(d.get('chars', ''), d.get('readings', '')))
        except Exception:
            _READINGS = {}
    return _READINGS


def _split(s):
    c = ord(s) - 0xAC00
    return c // 588, (c % 588) // 28, c % 28


def _join(a, b, c):
    return chr(0xAC00 + a * 588 + b * 28 + c)


def _variants(syl: str) -> set[str]:
    """두음 법칙 forms of a reading's first syllable (령 → 영 · 녕, 녀 → 여)."""
    if not ('가' <= syl <= '힣'):
        return {syl}
    a, b, c = _split(syl)
    out = {syl}
    if a == 5:
        out |= {_join(2, b, c), _join(11, b, c)}
    if a == 2:
        out.add(_join(11, b, c))
    return out


def _has(word: str, text: str) -> bool:
    if not word:
        return False
    if any(v + word[1:] in text for v in _variants(word[0])):
        return True
    a, b, c = _split(word[0]) if '가' <= word[0] <= '힣' else (None, 0, 0)
    return a in (2, 11) and _join(5, b, c) + word[1:] in text     # 영주 written 령주 inside 설수령주


def _alternatives(gloss: str) -> list[str]:
    g = re.sub(r'\([^)]*\)', '', gloss)
    out = []
    for part in re.split(r'\s*/\s*|·|;|,', g):
        out += [w.replace(' ', '') for w in re.findall(r'[가-힣]+(?:\s[가-힣]+)?', part)]
    return [w for w in out if w]


def _reading(word: str) -> str | None:
    r = _readings()
    out = ''
    for ch in word:
        x = r.get(ch)
        if not x:
            return None
        out += x
    return out


def raw_reading(source: str, korean: str, pack: dict[str, str]) -> tuple[str, str, str] | None:
    """(pack word, its reading, pack meaning) when `korean` spells a pack word by its plain
    reading although the pack translates it by meaning; None otherwise."""
    if not source or not korean or not pack or not _HAN.search(source):
        return None
    ko = korean.replace(' ', '')
    found = []
    for key, gloss in pack.items():
        if len(key) < 2 or key not in source or not re.fullmatch(r'[一-鿿]+', key):
            continue
        gloss = str(gloss or '')
        alts = _alternatives(gloss)
        if not alts or any(_has(a, ko) for a in alts):
            continue
        rd = _reading(key)
        if not rd or rd in alts or rd in gloss.replace(' ', ''):
            continue                       # the pack itself allows that reading (異能 = 이능)
        if len(key) >= 4 and len(gloss.split()) >= 2:
            continue                       # an idiom explained in words: its reading is fine
        if not _has(rd, ko):
            continue
        found.append((key, rd, alts[0]))
    if not found:
        return None
    # A longer pack word that the Korean renders correctly covers the shorter one inside it.
    found.sort(key=lambda f: -len(f[0]))
    return found[0]


def fragment(term: str, text: str, names=()) -> str:
    """Why a Chinese/Japanese candidate is only a piece of a longer word in this book, or ''."""
    if not re.fullmatch(r'[一-鿿]{2,}', term or ''):
        return ''
    occ = [m.start() for m in re.finditer(re.escape(term), text)]
    c = len(occ)
    if c == 0:
        return ''
    if term[-1] in _FUNCTION:
        base = term[:-1]
        if len(base) >= 2 and base in names and text.count(base) >= 5 * c:
            return f'{base} + {term[-1]}'
    if c < 3:
        return ''
    prev = [text[i - 1] if i > 0 else '' for i in occ]
    han = [p for p in prev if p and _HAN.match(p)]
    if len(han) < 0.9 * c:
        return ''
    if sum(p in _NUMERALS or (p in _MEASURES and term[0] in _MEASURES) for p in han) >= 0.9 * c:
        return '수사 + ' + term
    top = Counter(han).most_common(3)
    if (len(set(han)) <= 3 and sum(n for _, n in top) >= 0.9 * c and all(n >= 2 for _, n in top)
            and not all(ch in _FUNCTION for ch, _ in top)):
        return '/'.join(ch + term for ch, _ in top)
    return ''


# Titles, jobs and places after a surname (蘇經理, 郭老師, 汝陽王府): the bare word is used for
# anyone with that title or names a place, so it is never one person's given name.
TITLE_END = re.compile(
    r'(?:老師|老师|經理|经理|將軍|将军|校醫|校医|醫生|医生|大夫|先生|小姐|太太|夫人|姑娘|公子|少爺|少爷|'
    r'總裁|总裁|總監|总监|老闆|老板|主任|校長|校长|院長|院长|教授|博士|同學|同学|學長|学长|學姐|学姐|'
    r'律師|律师|護士|护士|秘書|秘书|助理|隊長|队长|部長|部长|局長|局长|班長|班长|社長|社长|組長|组长|'
    r'仙尊|真人|宗主|長老|长老|師尊|师尊|尊者|聖女|圣女|聖子|圣子|'
    r'警官|師父|师父|師兄|师兄|師姐|师姐|掌門|掌门|大人|殿下|陛下|王爺|王爷|公主|皇子|太子|老爺|老爷|'
    r'[府宗門门派城峰殿宮宫樓楼閣阁山谷國国族])$')
_SPEECH_AFTER = '說|说|道|問|问|答|笑|喊|叫|嘆|叹|哼|點頭|点头|搖頭|摇头|開口|开口'
_BOUNDARY = r'(?:^|(?<=[」”"』。！？!?，,；;：:…\s]))'
GIVEN_MIN_CALLS = 3


def given_name_owners(names) -> dict[str, str]:
    """{given name: full name} for 3-character Chinese person names (surname + 2-character
    given name) whose given name belongs to exactly one name and is not a title, job,
    place or form of address. Nothing is read from a book; only the names themselves."""
    from .term_extraction import is_address_term, is_doubtful_term
    names = {str(k): str(v or '') for k, v in dict(names or {}).items()}
    claims: dict[str, set] = {}
    for full, ko in names.items():
        if not re.fullmatch(r'[一-鿿]{3}', full) or not re.fullmatch(r'[가-힣]{3}', ko):
            continue          # a transliterated name (普斐德 = 푸페이드) does not split
        given = full[1:]
        if TITLE_END.search(full) or is_address_term(given) or is_doubtful_term(given):
            continue
        r = _reading(full[0])
        if r and ko[0] not in _variants(r):
            continue          # the Korean does not start with the surname's reading
        claims.setdefault(given, set()).add(full)
    out = {}
    for given, fulls in claims.items():
        if len(fulls) != 1:
            continue          # two people share the given name: never guess
        full = next(iter(fulls))
        if any(given in k and k not in (given, full) for k in names):
            continue          # also part of another entry
        out[given] = full
    return out


def name_calls(given: str, text: str) -> int:
    """How often `given` stands where a name stands: called in a quote (「知曉，…」 「…，知曉。」)
    or as the speaker of a quote (知曉說：「…」 · 「…」知曉笑道). An ordinary word that happens
    to be a given name (明白 · 自然 · 長安) almost never does."""
    g = re.escape(given)
    verb = r'(?:' + _SPEECH_AFTER + r')'
    pat = re.compile(r'[「“"『]' + g + r'[，,、！!？?…~～]'
                     r'|[，,、]\s*' + g + r'[。！？!?…~～]*[」”"』]'
                     r'|' + _BOUNDARY + g + verb + r'[道著着]?[：:，,]\s*[「“"『]'
                     r'|[」”"』]\s*' + g + verb, re.M)
    return len(pat.findall(text or ''))


def given_name_entries(terms: dict[str, str], text: str, lang: str, known=None) -> dict[str, str]:
    """v2.8.0.0: {given name: Korean} to add next to a Chinese full name when this book mostly
    calls the person by the given name (薛知曉 = 설지효 -> 知曉 = 지효). The Korean is the full
    name's Korean without the surname, so both forms read the same. Entries the glossary
    already has are never changed."""
    if lang != 'zh' or not text:
        return {}
    known = dict(known or {})
    allnames = {**known, **dict(terms or {})}
    out = {}
    for given, full in given_name_owners(allnames).items():
        if given in allnames or name_calls(given, text) < GIVEN_MIN_CALLS:
            continue
        out[given] = allnames[full][1:]
    return out


def same_person_names(names) -> dict[str, str]:
    """For the speech table only: a given-name entry that the glossary already has (知曉 next
    to 薛知曉, 硯白 next to 蘇硯白) is read as the full name's person, so a scene that only
    says 知曉 still shows 설지효. The glossary itself is not changed."""
    names = dict(names or {})
    out = dict(names)
    for given, full in given_name_owners(names).items():
        if given in names:
            out[given] = names[full]
    return out


# Words around a name in a sentence, Traditional and Simplified: 跟沙央 · 看著沙央 (before),
# 沙央點頭 · 沙央低聲 (after; a cut-off 沙央點 too).
_BEFORE_NAME = set('對对為为跟和與与同向從从著着給给把被讓让叫比替將将在於于')
_AFTER_NAME = ('點頭', '点头', '搖頭', '摇头', '低頭', '低头', '回頭', '回头', '抬頭', '抬头', '轉頭', '转头', '扭頭', '扭头',
               '伸手', '揮手', '挥手', '擺手', '摆手', '招手', '轉身', '转身', '起身', '低聲', '低声', '大聲', '大声',
               '皺眉', '皱眉', '冷冷', '淡淡', '輕輕', '轻轻', '忍不住', '看著', '看着', '看向', '走進', '走进')
_AFTER_NAME_HEAD = _FUNCTION | set('問问答喊罵骂嘆叹笑哭看想走')


def glued_to_name(term: str, korean: str, names: dict[str, str], text: str) -> str:
    """A confirmed name with a word of the sentence glued before / after it (跟沙央, 沙央點頭) or
    the start of one behind such a word (對沙|彩), given that very name's Korean: why, or ''.
    A person whose own name begins with such a character (向南天 향남천 beside 南天 남천) has
    another Korean name and is never touched."""
    for name, ko in names.items():
        if name == term or ko != korean or len(name) < 2:
            continue
        i = term.find(name)
        if i >= 0:
            before, after = term[:i], term[i + len(name):]
            glued = (before[-1] in _BEFORE_NAME if before else
                     after[0] in _AFTER_NAME_HEAD or any(w.startswith(after) or after.startswith(w) for w in _AFTER_NAME))
        else:
            glued = any(term[k - 1] in _BEFORE_NAME and name.startswith(term[k:]) for k in range(1, len(term)))
        if glued and text.count(name) >= 3 * max(1, text.count(term)):
            return f'{name} + 앞뒤 말'
    return ''


# --- ordinary Chinese words and sentence pieces ---------------------------------------------
# A small local model answers nearly every candidate as if it were a term (關係 관계, 差點 하마터면,
# 臉紅紅 얼굴이 발그레한). config/zh_ordinary_words.txt is a general dictionary (people, places
# and organizations left out), so no word is singled out by hand. A word that IS a person here
# (明月, 小雪, 影子) shows in the text: it speaks, is called, or is the given name of a full name.
_WORDS_FILE = 'zh_ordinary_words.txt'
_words: frozenset | None = None
RARE = 30          # mentions below which one sign of a person is enough
_PHRASE_KO = re.compile(r'~|[가-힣](?:을|를|이|가|에) (?:[가-힣 ]* )?[가-힣]*(?:다|고|며|면서|게|한|은|는|인|된|던|진|운)$')


def ordinary_words() -> frozenset:
    global _words
    if _words is None:
        try:
            from .config import CONFIG_DIR
            _words = frozenset((CONFIG_DIR / _WORDS_FILE).read_text(encoding='utf-8').split())
        except Exception:
            _words = frozenset()          # without the file nothing is left out, as before
    return _words


def acts_as_person(word: str, text: str) -> bool:
    """The word stands in this book where only a person stands. One kind of evidence is not enough:
    開口說：「…」 looks like a speaker and 「當初，…」 like a call, but nobody talks TO 開口 and
    當初 never speaks."""
    g = re.escape(word)
    titled = len(re.findall(g + r'(?:姐(?!姐|妹|夫)|哥(?!哥)|叔(?!叔)|姨(?!姨)|先生|小姐|姑娘|老師|老师|同學|同学)', text))
    if titled >= max(2, 0.1 * text.count(word)):      # 單單姐: the name with a form of address
        return True
    spoken_to = len(re.findall(r'[對对跟和與与向同]' + g + r'(?:說|说|道|笑|問|问|喊|點|点|招|揮|挥|一起)', text))
    speaks = len(re.findall(_BOUNDARY + g + r'(?:' + _SPEECH_AFTER + r')[道著着]?[：:，,]\s*[「“"『]'
                            r'|[」”"』][ \t]*' + g + r'(?:' + _SPEECH_AFTER + r')', text, re.M))
    called = len(re.findall(r'[「“"『]' + g + r'[，,、！!？?…~～]|[，,、]\s*' + g + r'[。！，!？?…~～]*[」”"』]', text))
    acts = len(re.findall(_BOUNDARY + g + r'(?:也|卻|却)?(?:一愣|愣|沒有說話|没有说话|沒說話|没说话|走|站|坐|轉身|转身|點頭|点头|搖頭|摇头'
                          r'|低頭|低头|抬頭|抬头|皺眉|皱眉|看著|看着|跟著|跟着|嘆|叹|哭)', text, re.M))
    met = len(re.findall(r'(?:抱住|抱著|抱着|看見|看见|看著|看着|望著|望着|想起|拉著|拉着|拉住|扶著|扶着|扶住|遇見|遇见|遇到|告訴|告诉|叫住|喊來|喊来)'
                         + g, text))
    kinds = {k for k, v in (('to', spoken_to), ('speaks', speaks), ('called', called), ('acts', acts), ('met', met)) if v}
    # 「乖乖，…」 + 乖乖坐下, 隨時走: an adverb gives this pair too, and 看見大門 alone is a thing.
    total = spoken_to + speaks + called + acts + met
    if text.count(word) < RARE and kinds - {'called'}:
        return True                        # seldom seen: any sign of a person keeps it (light red in the list)
    if len(kinds) < 2 or kinds in ({'called', 'acts'}, {'speaks', 'acts'}, {'speaks', 'called'} if called + speaks < 4 else set()):
        return False
    return total >= max(2, 0.03 * text.count(word))


def ordinary_terms(terms: dict[str, str], text: str, lang: str, names=(), pack=None) -> dict[str, str]:
    """{term: Korean} of the entries that are ordinary words or sentence pieces, not names or
    terms of this book. Only for a book in Traditional characters. A word the language pack lists as a genre term
    (系統, 魔獸, 飛劍) stays."""
    if lang != 'zh' or not terms or not text:
        return {}
    from .zh_variants import is_traditional_book, to_simplified
    if not is_traditional_book(text):
        return {}                          # a Simplified book: as before
    words = ordinary_words()
    full = set(terms) | set(names or ())
    genre = {w for w in map(to_simplified, pack or {}) if len(w) >= 2}
    out = {}
    for src, ko in terms.items():
        phrase = bool(_PHRASE_KO.search(ko or ''))
        plain = to_simplified(src).replace('著', '着')
        if not phrase and (plain not in words or any(g in plain for g in genre)):
            continue
        if any(len(n) == len(src) + 1 and n.endswith(src) for n in full if to_simplified(n).replace('著', '着') not in words):
            continue                       # the given name of a full name (薛知曉 · 知曉)
        if acts_as_person(src, text):
            continue
        out[src] = ko
    return out


def looks_ordinary(source: str, names=()) -> bool:
    """A kept entry written in Traditional characters that is also an ordinary word: worth a look."""
    from .zh_variants import to_simplified
    plain = to_simplified(source).replace('著', '着')
    return (plain != source and plain in ordinary_words()
            and not any(len(n) == len(source) + 1 and n.endswith(source) for n in names))


def filter_terms(terms: dict[str, str], text: str, lang: str, pack: dict[str, str],
                 known=()) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """(kept, fragments {term: why}, raw readings {term: why}). Only Chinese/Japanese
    sources are checked; English and anything else passes unchanged."""
    if lang not in ('zh', 'ja') or not terms:
        return dict(terms or {}), {}, {}
    names = set(terms) | set(known or ())
    given = known if isinstance(known, dict) else dict.fromkeys(known or (), '')   # the user's / earlier entries: never removed
    bases = {**terms, **{a: b for a, b in given.items() if b}}
    kept, frag, raw = {}, {}, {}
    try:
        plain = ordinary_terms({a: b for a, b in terms.items() if a not in given}, text, lang, names, pack)
    except Exception:
        plain = {}
    for a, b in terms.items():
        try:
            why = fragment(a, text, names) if text else ''
            if not why and text and lang == 'zh' and a not in given:
                why = glued_to_name(a, b, bases, text)
            if not why and a in plain:
                why = '일반 낱말·문장 토막'
            if why:
                frag[a] = why
                continue
            hit = raw_reading(a, b, pack)
            if hit:
                raw[a] = f'{b}: {hit[0]}={hit[2]}'
                continue
        except Exception:
            pass
        kept[a] = b
    return kept, frag, raw
