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


def is_heading(text: str) -> bool:
    t = (text or '').strip()
    if len(t) > 80 or not _HEADING.match(t):
        return False
    if '。' in t:
        return False
    if _WEAK_UNIT.match(t) and not _STRONG_UNIT.match(t) and not _WEAK_HEADING.match(t):
        return False
    return True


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
    heading_at = next((i for i, p in enumerate(items[:SCAN_MAX]) if is_heading(p.text)), None)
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
    for p in items:
        if p.pid not in out and is_heading(p.text):
            out[p.pid] = 'heading'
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
        if orig and is_heading(orig) and _LETTER.search(orig) and not re.search(r'[가-힣]', orig):
            return True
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
