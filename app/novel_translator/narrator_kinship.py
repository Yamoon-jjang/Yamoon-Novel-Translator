"""Conservative Chinese novel narration-only correction of a male narrator's older sister.

Do not translate, infer a new relationship, or change stored translations. Only the
display/output path calls this helper. Source and Korean sentence/quotation boundaries
must agree; uncertainty means keep the model's text.
"""
from __future__ import annotations

import re

from .speech_levels import narrator_gender

# A confirmed narrator/sister family row is stronger than a gender guess alone.
_SISTER = re.compile(r'^(?:친)?(?:누나|누님)$')
_FAMILY = re.compile(r'(?:친)?남매|친누나|친누님')
_OVERRIDE = re.compile(r'姐|姊')
_QUOTE = re.compile(r'“[^“”]*”|‘[^‘’]*’|「[^「」]*」|『[^『』]*』|"[^"]*"|\'[^\']*\'')
_QUOTE_CHAR = re.compile(r'["\'“”‘’「」『』«»《》〈〉`]')
# Match only the whole Korean kinship word, never 새언니, 큰언니, 언니들, etc.
_WRONG = re.compile(r'(?<![\w])언니(?=$|[\s,.!?;:…~]|(?:은|는|이|가|을|를|의|도|만|에게|한테|와|랑|께)(?=$|[\s,.!?;:…~]))')
_ANY_SISTER = re.compile(r'언니|누나|누님')
# Match full 姐姐 / 姊姊 only, not 姐夫, 小姐, 師姐, 大姐姐 等.
_SIBLING = re.compile(r'姐姐|姊姊')
_OWN = re.compile(r'(?<![他她它其])我(?:的)?(?:姐姐|姊姊)(?![夫妹弟們们])')
# Unqualified subject at a narrative clause edge AND a direct first-person relation
# in the same clause/sentence. A bare 姐姐 alone does not identify the owner.
_SUBJECT = re.compile(r'(?:^|[，,；;])\s*(?:(?:那天|当天|當天|今天|昨天|翌日|次日|傍晚|早晨|清晨|晚上|夜里|夜裡|这时|這時|此时|此時)\s*)?(?:姐姐|姊姊)(?![夫妹弟們们，,：:！!？?])')
_SELF_LINK = re.compile(r'比我|我的|给我|給我|替我|帮我|幫我|问我|問我|对我|對我|骂我|罵我|叫我|喊我|看我|拉我|推我|抱我|递给我|遞給我|瞒着我|瞞著我|瞒我|瞞我')
_OTHER_OWNER = re.compile(r'(?:他|她|它|其|别人|別人|人家|对方|對方)(?:的)?(?:姐姐|姊姊)|(?:姐姐|姊姊)(?:夫|妹|弟|們|们)')
_KO_FOLLOWS_SUBJECT = r'(?=은|는|이|가|의|도|만|을|를|에게|한테|께|\s+[가-힣]{1,8}(?:은|는|이|가)\s)'
_KO_SUBJECT = re.compile(r'(?:^|[,;]\s*)(?:\s*)(?:(?:내|나의|우리)\s+)?언니'+_KO_FOLLOWS_SUBJECT)
_KO_OWN = re.compile(r'(?<!\w)(?:내|나의|우리)\s+언니'+_KO_FOLLOWS_SUBJECT)
_INLAW = re.compile(r'^\s*(?:姐姐|姊姊)的(?:丈夫|夫君|老公)')
_INLAW_CALL = re.compile(r'我(?:平时|平時|一向|通常)?(?:喊|叫|称|稱)(?:他|那人)(?:作|为|為)?(?:姐夫|姊夫)')
_KO_INLAW = re.compile(r'(?<!\w)(?:매형|자형|매부)(?:이?라|이라고|라|으로|로)?\s*(?:부르|부른|부를|불러|불렀|칭하)')
_AGE = re.compile(r'^\s*(?:姐姐|姊姊)[^，。；！？]{0,12}比我大')
_OTHER_WOMAN = re.compile(r'她|母亲|母親|妈妈|媽媽|娘|女人|女子|姑娘|女孩|妹妹|嫂|妻|婶|嬸|姨|女儿|女兒')
_KO_SISTER_HEAD = re.compile(r'^\s*(?:(?:내|나의|우리)\s+)?(?:누나|누님)(?=$|[\s,.!?;:…~]|은|는|이|가|을|를|의)')



def enabled(profile, content_kind, rows, terms) -> bool:
    if getattr(profile, 'source_language', '') != 'zh' or getattr(profile, 'id', '') != 'zh-ko' or content_kind != 'novel':
        return False
    if narrator_gender(rows) != 'male':
        return False
    # Respect explicitly configured kinship/name translations.
    if any(_OVERRIDE.search(str(key)) for key in (terms or {})):
        return False
    family = False
    for row in rows or ():
        if not isinstance(row,dict):
            continue
        sp, li = row.get('speaker'), row.get('listener')
        if '나' not in (sp, li):
            continue
        other = li if sp == '나' else sp
        if not _SISTER.fullmatch(str(other or '')):
            continue
        address = str(row.get('address') or '')
        if sp == '나' and address and address not in ('누나', '누님'):
            return False
        if _FAMILY.fullmatch(str(row.get('note') or '').strip()):
            family = True
    return family


def worker_enabled(worker) -> bool:
    return enabled(getattr(worker,'profile',None), getattr(worker,'content_kind','novel'),
                   getattr(worker,'speech_table',None), getattr(worker,'terms',None))


def _parts(text):
    # Preserve the original punctuation/quotations and refuse unbalanced/nested
    # or unsupported quotes rather than guess who is speaking.
    out = []
    pos = 0
    for m in _QUOTE.finditer(text):
        plain = text[pos:m.start()]
        literal = m.group()
        if _QUOTE_CHAR.search(plain) or _QUOTE_CHAR.search(literal[1:-1]):
            return None
        out.extend((plain, literal))
        pos = m.end()
    plain = text[pos:]
    if _QUOTE_CHAR.search(plain):
        return None
    return out + [plain]


def _sentences(text, zh):
    return re.findall(r'[^。！？]+[。！？]*|[。！？]+' if zh else r'[^.!?]+[.!?]*|[.!?]+', text)


def _fix_sentence(source, target, inlaw=False, pronoun=False):
    # Avoid ambiguous groups, multiple sisters, titles, and any third-party
    # possessive. Only one source reference and one isolated wrong target word.
    if re.search(r'[:：]\s*\S', source) or re.search(r'[:：]\s*\S', target):
        return target
    if not pronoun and (len(_SIBLING.findall(source)) != 1 or _OTHER_OWNER.search(source)):
        return target
    wrong = list(_WRONG.finditer(target))
    if len(wrong) != 1 or len(_ANY_SISTER.findall(target)) != 1:
        return target
    explicit = _OWN.search(source)
    if explicit and re.search(r'他|她|它|其|别人|別人|人家|对方|對方', source[:explicit.start()]):
        return target
    if not (explicit or inlaw or pronoun):
        subject = _SUBJECT.search(source)
        if not subject or not _SELF_LINK.search(source[subject.end():]):
            return target
        # Another person/possessor before the subject can change the viewpoint.
        if re.search(r'他|她|它|其|别人|別人|人家|对方|對方', source[:subject.start()]):
            return target
    ko = _KO_OWN.search(target) if explicit else None
    if not ko:
        ko = _KO_SUBJECT.search(target)
    if not ko or ko.end() != wrong[0].end():
        return target
    i, j = wrong[0].span()
    return target[:i] + '누나' + target[j:]


def correct(source: str, body: str, active: bool = False) -> str:
    if not active or '언니' not in body or not _SIBLING.search(source) or re.search(r'[가-힣]', source):
        return body
    # Pasted scripts, markup, multi-line turns, and malformed quotes are not safe.
    if any(c in source or c in body for c in ('\n', '\r', '<', '>', '`')):
        return body
    src, dst = _parts(source), _parts(body)
    if src is None or dst is None or len(src) != len(dst):
        return body
    for i in range(0, len(src), 2):
        srun, trun = src[i].rstrip(), dst[i].rstrip()
        tail = dst[i][len(trun):]
        ss, tt = _sentences(srun, True), _sentences(trun, False)
        if len(ss) != len(tt):
            continue
        fixed = []
        for j,(s,t) in enumerate(zip(ss,tt)):
            # The next sentence may explicitly identify the sister's husband
            # as the narrator's own brother-in-law, independently of the table.
            inlaw = bool(j+1 < len(ss) and _INLAW.match(s)
                         and _INLAW_CALL.search(ss[j+1]) and _KO_INLAW.search(tt[j+1]))
            # Only a directly following feminine subject after an established
            # own-sister age comparison; never propagate across paragraphs,
            # quotations, or a sentence introducing another woman.
            pronoun = bool(j and re.match(r'^\s*她(?!的|们|們)', s) and not _SIBLING.search(s)
                           and _AGE.match(ss[j-1]) and not _OTHER_WOMAN.search(ss[j-1])
                           and _KO_SISTER_HEAD.match(fixed[-1])
                           and len(_ANY_SISTER.findall(fixed[-1])) == 1)
            fixed.append(_fix_sentence(s,t,inlaw,pronoun))
        dst[i] = ''.join(fixed) + tail
    return ''.join(dst)
