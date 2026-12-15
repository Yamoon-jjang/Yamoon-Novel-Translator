"""반복되는 회차 제목 줄 알아보기 (v2.7.9.8).

야문 클린리더 v2.6.1 src/chapter_series.h 와 같은 규칙 (구현만 Python):

"【古代修真】01", "01｜雪落他肩頭", "［番外］3", "-1-", "第一卷天下大亂" 처럼 단위 낱말(章·話 등)이
없거나 붙여 쓴 회차 줄은 줄 하나만 보고는 본문과 가리기 어렵다. 그래서 글 전체를 한 번 훑어

    같은 모양(같은 괄호 · 같은 안쪽 글 · 같은 구분 부호) + 번호

인 줄이 여러 번 나오고, 그 번호가 1, 2, 3 … 처럼 차례로 늘어나며, 줄과 줄 사이가 떨어져 있을 때(목록이
아님)만 그 모양을 회차 제목으로 본다. 시스템 안내 줄(【當前道心碎裂度：0%】) · 번호 목록 · 짧은 대사 ·
쪽 번호 · 회차마다 1, 2, 3 으로 다시 세는 소제목은 이 조건에 걸리지 않는다.

번역 요청 · 청크 · 지시문과는 관계없다. 원문을 열 때 글 전체를 한 번만 훑고(줄 수에 비례, LLM 없음)
결과(회차로 본 모양 목록)로 줄마다 빠르게 확인한다.
"""
from __future__ import annotations

_INVISIBLE = set('​‌‍﻿⁠­᠎‎‏') | {chr(c) for c in range(0x202A, 0x202F)} \
    | {chr(c) for c in range(0x2061, 0x2065)} | {chr(c) for c in range(0x2066, 0x206A)} | {chr(c) for c in range(0xFE00, 0xFE10)}
_SPACE = set(' \t　 \r')
_HAN_DIGIT = {c: k for k, c in enumerate('零一二三四五六七八九')}
_HAN_DIGIT.update({'〇': 0, '两': 2, '兩': 2})
_HAN_DIGIT.update(dict(zip('壹贰貳叁參肆伍陆陸柒捌玖', (1, 2, 2, 3, 3, 4, 5, 6, 6, 7, 8, 9))))
_HAN_UNIT = {'十': 10, '拾': 10, '百': 100, '佰': 100, '千': 1000, '仟': 1000}
_CLOSE = {'【': '】', '［': '］', '[': ']', '(': ')', '（': '）', '{': '}', '｛': '｝', '《': '》', '〈': '〉', '<': '>',
          '＜': '＞', '「': '」', '『': '』', '〔': '〕', '〖': '〗', '⟦': '⟧', '〘': '〙'}
# 같은 글자로 앞뒤를 감싸는 꾸밈: -古代- ~01~ ★01★ #01#
_SYM_WRAP = set('-–—―~～=＝*＊#＃◆◇■□★☆●○◎※·•・_')
# 번호 뒤 구분 부호 (뒤에 제목이 옴)
_SEP = set('｜|:：.．、-–—―·・/／~～_')
# 단위 글자 (第N卷 꼴: 第 뒤에 번호와 이 글자)
_UNIT = set('章話话回卷巻节節集幕部篇季')
_PAGE_WRAP = set('-–—―[(<=~～_*')
_END_TRAIL = set(')）]］】>＞〉》」』〕-–—―~～=＝*＊')


def _digit(c: str) -> bool:
    return '0' <= c <= '9' or '０' <= c <= '９'


def _ascii_letter(c: str) -> bool:
    return 'A' <= c <= 'Z' or 'a' <= c <= 'z'


def read_number(v: str, i: int):
    """(번호, 끝 자리) — 아라비아·전각 숫자 6자리까지, 또는 한자 숫자 8자까지(第一百零三 → 103). 없으면 (-1, i)."""
    n, k, num = len(v), i, 0
    while k < n and _digit(v[k]) and k - i < 6:
        num = num * 10 + (ord(v[k]) - (48 if v[k] <= '9' else 0xFF10)); k += 1
    if k > i:
        if k < n and _digit(v[k]):
            return -1, i
        return num, k
    total = sec = cur = 0
    anyd = False
    while k < n and k - i < 8:
        c = v[k]
        d = _HAN_DIGIT.get(c)
        if d is not None:
            cur = cur * 10 + d; anyd = True; k += 1; continue      # 一二三 / 二〇 (자릿수 나열)
        mul = _HAN_UNIT.get(c)
        if mul:
            sec += (cur or 1) * mul; cur = 0; anyd = True; k += 1; continue
        if c in '万萬':
            total += (sec + cur) * 10000; sec = cur = 0; anyd = True; k += 1; continue
        break
    if not anyd:
        return -1, i
    return total + sec + cur, k


def _visible(line: str) -> str:
    return ''.join(c for c in (line or '')[:400] if c not in _INVISIBLE)[:120]


def line_shape(line: str):
    """(모양 이름, 번호) — 회차 줄 모양이면, 아니면 None. 같은 모양 이름끼리 번호 차례를 본다."""
    v = _visible(line)
    a, b = 0, len(v)
    while a < b and v[a] in _SPACE:
        a += 1
    while b > a and v[b - 1] in _SPACE:
        b -= 1
    if b <= a or b - a > 50:
        return None
    if any(c in '。；;' for c in v[a:b]):
        return None          # 문장 (제목에는 마침표가 없음. 쉼표는 "紅燭交頸，此生折腰" 같은 제목에도 씀)
    title = [b]

    def rest(j: int, need_sep: bool) -> bool:
        # 번호 뒤: 줄 끝, 또는 띄어쓰기·구분 부호 뒤 제목
        if j >= b:
            title[0] = b; return True
        if _digit(v[j]) or v[j] in '%％':
            return False
        k, gap = j, False
        if need_sep:   # 번호에 붙은 짧은 영문 표시: 05HH · 12H · 3ex
            q = j
            while q < b and _ascii_letter(v[q]) and q - j < 4:
                q += 1
            if q > j and q - j <= 3 and (q >= b or v[q] in _SPACE or v[q] in _SEP or v[q] in _CLOSE or v[q] in '(（'):
                k, gap = q, True
        while k < b and (v[k] in _SPACE or v[k] in _SEP):
            gap = True; k += 1
        if need_sep and not gap:
            return False
        if k < b and (_digit(v[k]) or v[k] == '%'):
            return False     # 12.5 / 3:30 / 1-2 같은 수
        title[0] = k
        return True

    def key_of(x: int, y: int) -> str:
        return ''.join(c for c in v[x:y] if c not in _SPACE)

    c0 = v[a]
    cl = _CLOSE.get(c0, '')
    symmetric = not cl and c0 in _SYM_WRAP
    if cl or symmetric:
        # 1) 괄호로 감싼 앞머리: 【古代修真】01 · 【古代修真】 01 제목 · 【01】 · ［番外］3
        r = a
        while r < b and v[r] == c0:
            r += 1           # 같은 꾸밈이 여러 개: --古代--
        run, k = r - a, r
        if cl:
            while k < b and v[k] != cl and k - r <= 20:
                k += 1
            if k >= b or v[k] != cl:
                return None
        else:
            while k < b and v[k] != c0 and k - r <= 20:
                k += 1
            if k >= b:
                return None
            e = k
            while e < b and v[e] == c0:
                e += 1
            if e - k != run:
                return None
        in_a, in_b = r, k
        after = k + 1 if cl else k + run
        while in_a < in_b and v[in_a] in _SPACE:
            in_a += 1
        while in_b > in_a and v[in_b - 1] in _SPACE:
            in_b -= 1
        if in_b <= in_a:
            return None
        num, j = read_number(v, in_a)
        if num >= 0 and j == in_b:                     # 【01】 제목 / -1-
            if not rest(after, False):
                return None
            key = c0 + '#' + (cl or c0)
        else:                                          # 【古代修真】01
            p = after
            while p < b and v[p] in _SPACE:
                p += 1
            if p >= b:
                return None
            num, j = read_number(v, p)
            if num < 0 or not rest(j, True):
                return None
            key = c0 + key_of(in_a, in_b) + (cl or c0) + '#'
    elif c0 == '第':
        # 2) 第 + 번호 + 단위 + 붙여 쓴 제목: 第一卷天下大亂
        p = a + 1
        while p < b and v[p] in _SPACE and p - a < 3:
            p += 1
        num, j = read_number(v, p)
        if num < 0:
            return None
        while j < b and v[j] in _SPACE and j - p < 10:
            j += 1
        if j >= b or v[j] not in _UNIT:
            return None
        key = '第#' + v[j]
        t = j + 1
        while t < b and (v[t] in _SPACE or v[t] in _SEP):
            t += 1
        title[0] = t
    else:
        # 3) 번호로 시작: 01｜雪落他肩頭 · 12 · 一 · 3. 제목
        num, j = read_number(v, a)
        if num < 0:
            return None
        if j < b and v[j] not in _SPACE and v[j] not in _SEP:
            return None      # 3화 · 3人 · 1st 등은 아님
        if j < b and v[j] in '.．' and j + 1 < b and v[j + 1] not in _SPACE:
            return None      # 3.Hello 같은 줄
        if not rest(j, False):
            return None
        q = j
        while q < b and v[q] in _SPACE:
            q += 1
        key = '#' + ('$' if q >= b else v[q] if v[q] in _SEP else ' ')
    # 쪽 번호와 같은 꼴은 회차로 보지 않음: "12", "- 12 -", "[12]", "(12)", "<12>", "=12="
    if title[0] >= b and (key == '#$' or (len(key) == 3 and key[1] == '#' and key[0] in _PAGE_WRAP)):
        return None
    return key, num


def end_marker(line: str) -> bool:
    """권 끝 표시 줄: "（第一卷【古代修真】・完）", "——【第二卷《權臣折腰》・完】——" (회차 제목이 아님)."""
    v = ''.join(c for c in (line or '')[:200] if c not in _INVISIBLE and c not in _SPACE)
    b = len(v)
    while b > 0 and v[b - 1] in _END_TRAIL:
        b -= 1
    return b >= 3 and v[b - 1] == '完' and v[b - 2] in '・·•'


_QUICK = set('0123456789０１２３４５６７８９') | set(_HAN_DIGIT) | set(_HAN_UNIT) | set(_CLOSE) | _SYM_WRAP | {'第'}


class Series:
    """글 전체에서 회차로 본 모양 목록."""
    __slots__ = ('keys',)

    def __init__(self, keys=()):
        self.keys = frozenset(keys)

    def __bool__(self):
        return bool(self.keys)

    def match(self, line: str) -> bool:
        if not self.keys:
            return False
        s = line_shape(line)
        return bool(s and s[0] in self.keys and not end_marker(line))


def detect(lines) -> Series:
    """`lines`: 글의 줄(빈 줄 포함, 순서대로). 같은 모양 + 번호가 차례로 되풀이되는 모양만 고른다."""
    hits: dict[str, list] = {}
    for idx, ln in enumerate(lines):
        if not ln or len(ln) > 160:
            continue
        k = 0
        while k < len(ln) and (ln[k] in _SPACE or ln[k] in _INVISIBLE):
            k += 1
        if k >= len(ln) or ln[k] not in _QUICK:      # 빠른 거르기
            continue
        s = line_shape(ln)
        if s and not end_marker(ln):
            hits.setdefault(s[0], []).append((s[1], idx))
    keys = []
    for key, rows in hits.items():
        cnt = len(rows)
        if cnt < 3:
            continue
        plus = reset = 0
        gaps = []
        for (p, pl), (c, cl) in zip(rows, rows[1:]):
            if c == p + 1:
                plus += 1
            elif c <= 1 and p >= 2:
                reset += 1   # 편마다 번호를 1부터 다시 셈 (글 앞 목차 뒤 본문 포함)
            gaps.append(cl - pl)
        gaps.sort()
        steps = cnt - 1
        # 다시 1부터 세는 곳은 드물어야 함(편이 바뀔 때만): 회차마다 1, 2, 3으로 다시 세는 소제목 번호는 회차가 아님
        order = plus * 10 >= steps * 6 and (plus + reset) * 20 >= steps * 17 and (reset * 10 <= cnt or cnt >= 15 * (reset + 1))
        apart = gaps[len(gaps) // 2] >= 4             # 줄마다 이어진 번호 목록이 아님
        if order and apart:
            keys.append(key)
    return Series(keys)
