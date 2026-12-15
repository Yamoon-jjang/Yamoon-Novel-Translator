"""작품 제목 · 작가 원문 병기 (v2.7.4).

A novel TXT usually starts with the book's title and its author before the first chapter:

    陆沉星传            ->  육침성전(陆沉星传)
    作者：陆沉          ->  작가: 陆沉
    第一章 ……           ->  제1장 …… (unchanged)

Only the result (the file and the live view) shows this. The stored translation is not
changed, the translation instructions are not changed, and the line is never taken for
an untranslated paragraph (the stored translation has no Chinese characters in it); the
refinement (재정비) keeps such a line exactly as it is.

v2.7.7.0: chapter headings show their original too, all through the book:

    第一章 归来          ->  제1장 귀환(第一章 归来)

The table of contents lines that are not headings and every other line stay Korean only.
"""
from __future__ import annotations
import re

SCAN_MAX = 40          # translatable paragraphs looked at before the first chapter heading
TITLE_MAX = {'cjk': 40, 'latin': 100}

_NUM = r'[0-9０-９零〇一二三四五六七八九十百千万萬两兩壹贰貳叁參肆伍陆陸柒捌玖拾佰仟]+'
_HEADING = re.compile(
    r'^\s*(?:第\s*' + _NUM + r'\s*[章回节節卷集话話幕部篇]|序章|序幕|楔子|引子|序言|前言|番外|尾声|終章|终章|'
    r'プロローグ|エピローグ|[0-9０-９]{1,4}\s*$|'
    r'(?:prologue|epilogue)\b|(?:chapter|part|book|volume)\s+(?:[0-9]+|[ivxlc]+|one|two|three|four|five|six|seven|eight|nine|ten)\b)',
    re.I)
_AUTHOR = re.compile(
    r'^\s*(?:(?:作\s*者|著\s*者|原\s*著|作者名|文)\s*[:：/／]\s*(?P<a>\S.{0,40}?)'
    r'|(?:by|written by|author\s*[:：])\s+(?P<b>\S.{0,60}?)'
    r'|(?P<c>\S.{0,30}?)\s+著)\s*$', re.I)
_SENTENCE = re.compile(r'[。！？!?；;…]|[.](?=\s|$)')
_QUOTE = re.compile(r'[“”"「」『』]')
_CJK = re.compile(r'[぀-ヿ㐀-鿿豈-﫿]')
_LETTER = re.compile(r'[A-Za-z぀-ヿ㐀-鿿豈-﫿]')
_BRACKETS = '《》〈〉『』「」【】<>"“”'


# v2.7.9.7: 卷 · 部 · 集 · 節 · 篇 · 幕 are also ordinary words in a sentence (第二節下課…
# "second period", 第一部電影 "the first film", 第一卷今天發完了 an author's note), so a line
# that starts with one is a heading only when a space, a separator or the end of the line
# follows. 章 · 回 · 話 are kept as before. A line with 。 is a sentence, never a heading.
_WEAK_UNIT = re.compile(r'^\s*第\s*' + _NUM + r'\s*[卷部集节節篇幕]')
_WEAK_HEADING = re.compile(r'^\s*第\s*' + _NUM + r'\s*[卷部集节節篇幕](?=\s|[｜|:：·・、\-—–]|$)')
_STRONG_UNIT = re.compile(r'^\s*第\s*' + _NUM + r'\s*[章回话話]')
# v2.7.9.8: "Part 2 of the plan failed." · "Book I bought …" are sentences: after Part / Book /
# Volume and its number a heading has no lowercase word (Part Two: The Return, Book 3 stay).
_EN_SENTENCE = re.compile(r'^\s*(?:part|book|volume)\s+(?:[0-9]+|[ivxlc]+|one|two|three|four|five|six|seven|eight|nine|ten)\s+[a-z]', re.I)
_LOWER_AFTER = re.compile(r'^\s*\S+\s+\S+\s+[a-z]')


# v2.7.9.8: more heading forms, from 야문 클린리더's [목차] rule (main.cpp IsChapterLineMore):
# 尾聲 · 後記 · あとがき · 幕間 · 間章, 1話 はじまり · 3章 再会 (no 第), a decorated or bracketed heading
# (【第三章】 · ◆第3章 夜 · # Chapter 1 · ［番外］…), Ch. 12 · Episode 3 · Chapter Twenty-One ·
# Interlude · Afterword · Side Story. A word or unit counts only when the line ends, or a space or a
# mark follows it (TocEdge), so 後記得… · 尾聲音… · 3章節… · Part 2 of the plan stay sentences.
_INVIS = re.compile('[\u200b\u200c\u200d\ufeff\u2060\u00ad\u180e\u200e\u200f\u202a-\u202e\u2061-\u2064\u2066-\u2069\ufe00-\ufe0f]')
_TSPACE = ' \t\u3000\u00a0'
_TEDGE = set(_TSPACE) | set('.:：．。、,，-–—―~～·・!！?？)）]］】>＞〉》」』〕"“”\'‘’|/_*＊')
_LEAD = set('[［【<＜〈《「『(（〔◆◇■□●○◎★☆※▶▷►◀◁▣◈♠♣♥♦♡♤♧•·・*＊=＝-–—―~～_')
_HANNUM = set('零〇○一二两兩三四五六七八九十百千万萬壹贰貳叁參肆伍陆陸柒捌玖拾佰仟廿卅')
_WORDS = ('序章', '序幕', '序言', '楔子', '引子', '尾声', '尾聲', '后记', '後記', '番外', '终章', '終章',
          '间章', '間章', '幕间', '幕間', 'プロローグ', 'エピローグ', 'あとがき', '番外編')
_EN_WORDS = ('prologue', 'epilogue', 'interlude', 'afterword', 'side story')
_EN_KEYS = ('chapter', 'chap.', 'ch.', 'part', 'episode', 'ep.', 'ep', 'volume', 'vol.', 'book')
_NUM_WORDS = ('seventeen', 'thirteen', 'fourteen', 'eighteen', 'nineteen', 'fifteen', 'sixteen', 'hundred',
              'eleven', 'twelve', 'twenty', 'thirty', 'seventy', 'forty', 'fifty', 'sixty', 'eighty', 'ninety',
              'three', 'seven', 'eight', 'four', 'five', 'nine', 'one', 'two', 'six', 'ten')


def _dig(c: str) -> bool:
    return '0' <= c <= '9' or '０' <= c <= '９'


def _edge(t: str, j: int) -> bool:
    return j >= len(t) or t[j] in _TEDGE or _dig(t[j])


def _number_word(t: str, j: int) -> int:
    """End of an English number word (One, Twenty-One) at j, or -1."""
    found = -1
    while True:
        low = t[j:j + 12].lower()
        for w in _NUM_WORDS:
            if low.startswith(w) and not (j + len(w) < len(t) and t[j + len(w)].isascii() and t[j + len(w)].isalpha()):
                j += len(w); found = j; break
        else:
            return found
        if j + 1 < len(t) and t[j] == '-' and t[j + 1].isascii() and t[j + 1].isalpha():
            j += 1; continue
        return found


def _more_heading(text: str) -> bool:
    t = _INVIS.sub('', text or '').strip(_TSPACE + '\r')
    n = len(t)
    if not n or n > 80:
        return False
    i = k = 0
    hashed = False
    while i < n and k < 6:
        c = t[i]
        if c in _TSPACE:
            i += 1; continue
        if c in '#＃':
            hashed = True
        elif c not in _LEAD:
            break
        i += 1; k += 1
    while i < n and t[i] in _TSPACE:
        i += 1
    if i >= n:
        return False
    # 1) 머리말·맺음말 낱말
    if n <= 40:
        for w in _WORDS:
            if t.startswith(w, i) and _edge(t, i + len(w)):
                return True
        low = t[i:i + 12].lower()
        for w in _EN_WORDS:
            if low.startswith(w) and _edge(t, i + len(w)):
                return True
    # 2) Chapter / Part / Episode / Volume … + 숫자·로마 숫자·영어 숫자 낱말
    low = t[i:i + 8].lower()
    for kk, w in enumerate(_EN_KEYS):
        if not low.startswith(w):
            continue
        j = i + len(w)
        if not w.endswith('.') and j < n and t[j] not in _TSPACE and not _dig(t[j]) and t[j] not in '.#':
            continue         # party, chapters, epic
        while j < n and (t[j] in _TSPACE or t[j] in '.#'):
            j += 1
        if j >= n:
            continue
        d = j
        while j < n and _dig(t[j]):
            j += 1
        word = False
        if j == d:
            while j < n and t[j] in 'IVXLCDM':
                j += 1
            if not (j > d and j - d <= 8):
                j = _number_word(t, d)
                if j < 0:
                    continue
            word = True
        if not _edge(t, j):
            continue
        # Chapter·Ch.: a title may follow after a space. Part·Book·Vol.·Episode, Roman numerals and
        # number words: only the end of the line or a mark (Part 2 of the plan…, Book I bought…).
        if (kk > 2 or word) and j < n and t[j] in _TSPACE:
            m = j
            while m < n and t[m] in _TSPACE:
                m += 1
            if m < n and t[m] not in ':：-–—―.．|/)）]】':
                continue
        return n <= 60
    # 3) 第 + 숫자(아라비아·한자) + 단위, or a number + 話/回/章 with no 第 (3章 再会 · 12話)
    je = t[i] == '第'
    j = i + (1 if je else 0)
    while j < n and t[j] in _TSPACE:
        j += 1
    d = j
    while j < n and _dig(t[j]):
        j += 1
    if j == d and je:
        while j < n and t[j] in _HANNUM:
            j += 1
    if j == d:
        return False
    if hashed and not je and _edge(t, j) and (j >= n or not _dig(t[j])):
        return n <= 40     # #12
    while j < n and t[j] in _TSPACE:
        j += 1
    if j >= n:
        return False
    u = t[j]
    edge = _edge(t, j + 1)
    if n > 40:
        q = j + 1
        while q < n and t[q] in ')）]］】>＞〉》」』〕':
            q += 1
        if q < n and t[q] not in _TSPACE and t[q] not in ':：-–—―~～|':
            return False
        edge = True
    if not je:
        return u in '話回章话' and edge and n <= 60
    if u in '章話话':
        return True
    if u in '卷巻幕回节節集部篇季':
        return edge
    return False


def is_heading(text: str) -> bool:
    t = (text or '').strip()
    if len(t) > 80:
        return False
    if not _HEADING.match(t) and not _more_heading(t):
        return False
    if '。' in t:
        return False
    if _EN_SENTENCE.match(t) and _LOWER_AFTER.match(t):
        return False
    if _WEAK_UNIT.match(t) and not _STRONG_UNIT.match(t) and not _WEAK_HEADING.match(t):
        return False
    from .chapter_series import end_marker
    if end_marker(t):
        return False       # （第一卷【古代修真】・完）: the end of a volume, not a heading (v2.7.9.8)
    return True


def heading_set(texts) -> set[int]:
    """Indices of the chapter headings among `texts` (the lines or paragraphs of one book, in
    order): is_heading, and the repeated numbered shapes of the book (【古代修真】01 · 01｜제목 ·
    ［番外］3), found with one pass over the whole text (chapter_series, v2.7.9.8)."""
    from .chapter_series import detect
    texts = [str(x or '') for x in (texts or [])]
    series = detect(texts)
    return {i for i, x in enumerate(texts) if is_heading(x) or (series and '。' not in x and series.match(x))}


def author_name(text: str) -> str:
    m = _AUTHOR.match((text or '').strip())
    if not m:
        return ''
    name = (m.group('a') or m.group('b') or m.group('c') or '').strip().strip(_BRACKETS).strip()
    return name if _LETTER.search(name) else ''


def _title_like(text: str) -> bool:
    t = (text or '').strip()
    if not t or not _LETTER.search(t) or _QUOTE.search(t) or is_heading(t) or author_name(t):
        return False
    inner = t.strip(_BRACKETS)
    if _SENTENCE.search(inner):
        return False
    limit = TITLE_MAX['cjk'] if _CJK.search(t) else TITLE_MAX['latin']
    return len(inner) <= limit


def front_labels(paragraphs) -> dict[int, str]:
    """{pid: 'title' | 'author'} for the book's title and author lines before the first
    chapter heading. The title is the first translatable paragraph, and only when a
    chapter heading or an author line follows soon, so a short first line of a story
    (三年后) is never taken for a title."""
    items = [p for p in (paragraphs or []) if getattr(p, 'translatable', True) and (p.text or '').strip()]
    out: dict[int, str] = {}
    if not items:
        return out
    heads = heading_set([p.text for p in items])
    heading_at = next((i for i in range(min(SCAN_MAX, len(items))) if i in heads), None)
    front = items[:heading_at] if heading_at is not None else items[:4]
    authors = [i for i, p in enumerate(front[:6]) if author_name(p.text)]
    for i in authors[:1]:
        out[front[i].pid] = 'author'
    first = front[0] if front else None
    if first is not None and first.pid not in out and _title_like(first.text):
        marked = (first.text.strip()[:1] in '《「『【') or bool(authors and authors[0] <= 3) \
            or (heading_at is not None and heading_at <= 15)
        if marked:
            out[first.pid] = 'title'
    # v2.7.7.0: every chapter heading of the book (第一章 归来, Chapter 3, プロローグ).
    for i, p in enumerate(items):
        if p.pid not in out and i in heads:
            out[p.pid] = 'heading'
    return out


def chapter_gaps(paragraphs, labels) -> dict[int, str]:
    """{pid: the gap written after that paragraph} that sets every chapter heading apart in
    the result (v2.7.9.9): two blank lines before the heading, one blank line after it,
    whatever gaps the source had. A heading made of two lines in a row (【古代修真】01 /
    01｜제목) keeps its own gap between them. Layout only: the text is not touched."""
    heads = {pid for pid, label in (labels or {}).items() if label == 'heading'}
    items = list(paragraphs or [])
    out: dict[int, str] = {}
    if not heads:
        return out
    for i, p in enumerate(items):
        if p.pid not in heads:
            continue
        if i > 0 and items[i - 1].pid not in heads:
            out[items[i - 1].pid] = '\n\n\n'
        if i + 1 < len(items) and items[i + 1].pid not in heads:
            out[p.pid] = '\n\n'
    return out


def _plain(text: str) -> str:
    # Invisible marks are already put back into the Korean (hidden_marks): the original shown
    # after it must not carry them a second time (v2.7.7.0).
    from .hidden_marks import strip as strip_marks
    return re.sub(r'\s+', ' ', strip_marks(text or '').strip())


def apply(label: str, source: str, korean: str) -> str:
    """The result line for a title or author line ('' never: the Korean is kept when the
    line cannot be built)."""
    ko = (korean or '').strip()
    src = _plain(source)
    if not ko or not src:
        return korean
    if label == 'title':
        inner = src.strip(_BRACKETS).strip() or src
        if inner in ko or not re.search(r'[가-힣]', ko):
            return korean            # already shows the original, or not translated
        if re.search(r'[()（）]', inner + ko):
            # The title has brackets of its own (偷香高手(夫人們的香裙)): "(…)(…(…))" read as one
            # mess, so the original goes in square brackets (v2.7.53).
            return f'{ko} [{inner}]'
        return f'{ko}({inner})'
    if label == 'heading':
        if src in ko or ko == src or not re.search(r'[가-힣]', ko) or len(ko) > 80 or '\n' in ko:
            return korean            # a bare number (12), already shown, untranslated or not a heading
        if re.search(r'[()（）\[\]]', src + ko):
            return korean            # brackets of its own: left as it was, never a mess of brackets
        return f'{ko}({src})'
    if label == 'author':
        name = author_name(src)
        if not name:
            return korean
        head = re.split(r'[:：]', ko, maxsplit=1)
        label_ko = head[0].strip() if len(head) == 2 and re.fullmatch(r'[가-힣 ]{1,6}', head[0].strip()) else '작가'
        return f'{label_ko}: {name}'
    return korean


# A line the result shows with its original (for the refinement: kept as it is).
_MARKED_TITLE = re.compile(r'^[^()\n]*[가-힣][^()\n]*\((?P<o>[^()\n]+)\)\s*$'
                           r'|^[^\[\]\n]*[가-힣][^\[\]\n]* \[(?P<o2>[^\[\]\n]+)\]\s*$')
_MARKED_AUTHOR = re.compile(r'^\s*[가-힣 ]{1,6}\s*:\s*(?P<o>\S.{0,60})$')


def is_marked_line(text: str, pid: int) -> bool:
    """A title / author line written by apply() near the top of a result file, or a chapter
    heading anywhere in it (v2.7.7.0)."""
    t0 = (text or '').strip()
    if len(t0) <= 140:
        m = _MARKED_TITLE.match(t0)
        orig = m.group('o') if m else None
        if orig and _LETTER.search(orig) and not re.search(r'[가-힣]', orig):
            from .chapter_series import line_shape
            if is_heading(orig) or line_shape(orig):
                return True   # v2.7.9.8: 【고대수진】01(【古代修真】01) · 01｜…(01｜雪落他肩頭) too
    if pid > SCAN_MAX + 5:
        return False
    t = (text or '').strip()
    if len(t) > 140:
        return False
    m = _MARKED_TITLE.match(t)
    orig = (m.group('o') or m.group('o2')) if m else None
    if orig is None:
        m = _MARKED_AUTHOR.match(t)
        orig = m.group('o') if m else None
    return bool(orig and _LETTER.search(orig) and not re.search(r'[가-힣]', orig))
