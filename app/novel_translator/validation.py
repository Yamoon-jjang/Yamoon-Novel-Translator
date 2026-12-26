from __future__ import annotations
import re
from .providers.base import ProviderError, ErrorKind

TAG_RE = re.compile(r'(?m)^<P\d{6}>[ \t]*$')
ID_LINE_RE = re.compile(r'(?m)^<P(\d{6})>[ \t]*$')   # an ID on its own line, capturing the number
TAG_CAPTURE_RE = re.compile(r'(?m)^<P(\d{6})>[ \t]*\n?')


# Reasoning that "thinking" models (Qwen3, DeepSeek-R1 …) sometimes print even when
# thinking is switched off: complete <think>…</think> blocks, or just a closing tag.
_THINK_BLOCK_RE = re.compile(r'<(think|thinking|reasoning)>.*?</\1>\s*', re.S | re.I)
_THINK_CLOSE_RE = re.compile(r'</(?:think|thinking|reasoning|thinl)>', re.I)
# Model chatter that is never part of a translation (checked against the source paragraph).
_META_LEAK_RE = re.compile(
    r'</?(?:think|thinking|reasoning|thinl)>|\\boxed\{|\bfinal answer\b|\bstep by step\b|'
    r'\bthe user (?:provided|asked|wants|mentioned|is asking)\b|\blet me (?:think|check|analy[sz]e)\b|'
    r"^\s*(?:okay|alright|hmm)[,.]?\s+(?:let'?s|so|first|the user)\b", re.I | re.M)


def strip_reasoning(text: str) -> str:
    """Remove leaked reasoning before the translation starts."""
    out = _THINK_BLOCK_RE.sub('', text or '')
    first_id = re.search(r'(?m)^[ \t]*[<＜]P[0-9０-９]{1,6}[>＞]', out)
    head_end = first_id.start() if first_id else len(out)
    closes = list(_THINK_CLOSE_RE.finditer(out, 0, head_end))
    if closes:
        out = out[closes[-1].end():]   # everything up to the last stray </think> is reasoning
    return out


def meta_leak(source_para: str, out_para: str) -> str:
    """Model chatter inside a translated paragraph that the source does not contain."""
    m = _META_LEAK_RE.search(out_para or '')
    if not m:
        return ''
    return '' if _META_LEAK_RE.search(source_para or '') else m.group(0).strip()


def has_meta_leak(source: str, translation: str) -> bool:
    """True when a stored tagged translation contains model chatter (old results
    saved before the check existed are re-translated instead of reused)."""
    if not translation or not _META_LEAK_RE.search(translation):
        return False
    src = parse_tagged_translation(source or ''); out = parse_tagged_translation(translation)
    if not out:
        return True
    return any(meta_leak(src.get(k, ''), body) for k, body in out.items())


def normalize_translation_output(text: str, source: str | None = None) -> str:
    out=strip_reasoning((text or '').strip().lstrip('\ufeff')).strip()
    m=re.fullmatch(r'```(?:text|txt|markdown|json)?\s*\n?(.*?)\n?```',out,re.I|re.S)
    if m: out=m.group(1).strip()
    out=_from_json_object(out)
    # Recover a common harmless formatting drift: tag and translation on the same line.
    out=re.sub(r'(?m)^<P(\d{6})>[ \t]+(?=\S)',r'<P\1>\n',out)
    # Repair typography only when the IDs still identify the same paragraphs.
    # A colon right after the ID ("<P000001>: 번역문") is part of the delimiter, not prose.
    out=re.sub(r'(?m)^[ \t]*(?:\*\*)?[<＜]P([0-9０-９]{1,6})[>＞](?:\*\*)?[ \t]*(?:[:：][ \t]*)?',
               lambda m:f'<P{int(m.group(1)):06d}>\n',out)
    # XML-style closing IDs ("</P000001>") that some local models add after each paragraph.
    # Only IDs this answer actually opened are removed, so prose can never be touched.
    opened={int(x) for x in re.findall(r'(?m)^<P(\d{6})>',out)}
    if opened and re.search(r'[<＜]/P[0-9０-９]{1,6}[>＞]',out):
        def _close(m):
            return _gap(m) if int(m.group(1)) in opened else m.group(0)   # v2.6.11: never glue two words
        out=re.sub(r'[ \t]*[<＜]/P([0-9０-９]{1,6})[>＞][ \t]*',_close,out)
        out=re.sub(r'\n{3,}','\n\n',out)
    if source:
        out=_recover_displaced_ids(out, source)
        out=_repair_id_residue(out, source)
        ids=paragraph_ids(source)
        # A single paragraph needs no inferred boundaries. Never assign missing
        # IDs in a multi-paragraph response or accept an apparent refusal.
        if len(ids)==1 and not paragraph_ids(out) and not re.search(r'[<＜]P\d',out):
            letters=len(re.findall(r'[A-Za-z가-힣一-龥ぁ-ゟ゠-ヿ]',out))
            hangul=len(re.findall(r'[가-힣]',out))
            if hangul>=2 and hangul/max(1,letters)>=0.5 and not _is_refusal(out, source):
                out=ids[0]+'\n'+out
    return out


def _from_json_object(out: str) -> str:
    """An answer written as one well-formed JSON object of paragraph IDs ({"P000001": "…"})
    becomes the usual tagged text (v2.7.53). Anything else is returned unchanged; broken
    JSON is handled by the ID repair below."""
    t = out.strip()
    if not (t.startswith('{') and t.endswith('}') and re.search(r'["“]<?P\d{6}>?["”]\s*:', t)):
        return out
    import json
    try:
        obj = json.loads(t)
    except ValueError:
        return out
    if not isinstance(obj, dict) or not obj:
        return out
    rows = []
    for k, v in obj.items():
        km = re.fullmatch(r'\s*<?P?(\d{1,6})>?\s*', str(k))
        if not km or not isinstance(v, str):
            return out
        rows.append(f'<P{int(km.group(1)):06d}>\n{v.strip()}')
    return '\n\n'.join(rows)


# A sent paragraph ID the model wrote without its own line: stuck to the end of the
# previous paragraph ("…했다.<P000012>"), with a full-width P, or in CJK/square brackets.
_ANY_ID_RE = re.compile(r'(?:\*\*)?[<＜〈《【\[][ \t]*[PＰ][ \t]*([0-9０-９]{1,6})[ \t]*[>＞〉》】\]](?:\*\*)?')


def _recover_displaced_ids(out: str, source: str) -> str:
    """Put a sent paragraph ID that the model wrote mid-line (or in a look-alike form)
    back on its own line. Only IDs that were sent and are missing as proper lines are
    touched, each only when it occurs exactly once, and never a form that the source
    text itself contains (source prose like 〈P12〉 stays prose)."""
    expected=[int(x) for x in ID_LINE_RE.findall(source)]
    if len(expected) < 2:
        return out
    present={int(x) for x in ID_LINE_RE.findall(out)}
    missing={pid for pid in expected if pid not in present}
    if not missing:
        return out
    prose=TAG_RE.sub('',source)   # the source text without its own ID lines
    hits={}
    for m in _ANY_ID_RE.finditer(out):
        pid=int(m.group(1))
        if pid in missing and m.group(0).strip('*') not in prose:
            hits.setdefault(pid,[]).append(m)
    spans=[ms[0] for pid,ms in hits.items() if len(ms)==1]
    if not spans:
        return out
    for m in sorted(spans, key=lambda x: x.start(), reverse=True):
        pid=int(m.group(1))
        before=out[:m.start()].rstrip(' \t'); after=out[m.end():].lstrip(' \t')
        if before and not before.endswith('\n'):
            before+='\n\n'
        out=before+f'<P{pid:06d}>'+('' if after.startswith('\n') else '\n')+after
    return out


def id_forms(raw: str, source: str) -> dict[str,int]:
    """How the sent paragraph IDs appear in a raw answer (diagnostics only, no text)."""
    forms={'own_line':0,'text_after':0,'mid_line':0,'look_alike':0,'absent':0}
    for pid in [int(x) for x in ID_LINE_RE.findall(source or '')]:
        tag=f'<P{pid:06d}>'
        if re.search(r'(?m)^[ \t]*'+re.escape(tag)+r'[ \t]*$', raw or ''):
            forms['own_line']+=1
        elif re.search(r'(?m)^[ \t]*'+re.escape(tag), raw or ''):
            forms['text_after']+=1
        elif tag in (raw or ''):
            forms['mid_line']+=1
        elif any(int(m.group(1))==pid for m in _ANY_ID_RE.finditer(raw or '')):
            forms['look_alike']+=1
        else:
            forms['absent']+=1
    return forms


from .prompting import SKIP_MARKER  # the one marker the prompt asks for

_KO_SERVICE_TOPIC = r"(?:요청|콘텐츠|컨텐츠|내용|텍스트|번역|원문|문단|성적|노골적|선정적|해당 부분|이 부분)"
_KO_SERVICE_DENY = (r"(?:번역(?:해 드릴|해드릴|할|하기) 수 없|번역(?:해 드리기|해드리기|하기) 어렵|제공(?:할|해 드릴|해드릴) 수 없|"
                    r"처리(?:할|해 드릴) 수 없|도와(?:드릴|줄) 수 없|도와드리기 어렵|지원(?:할|하지) 수 없|진행(?:할|하기) 수 없|응(?:할|해 드릴) 수 없)")


# Apology / inability words in the SOURCE: a Korean "죄송하지만 도와드릴 수 없습니다" is then
# most likely the translated dialogue, not the model refusing.
_SRC_DENY_HINT = re.compile(r"抱歉|对不起|對不起|不好意思|不能|无法|無法|帮不了|幫不了|办不到|辦不到|"
                            r"すみません|すいません|ごめん|申し訳|できない|できません|無理|かねます|かねる|いたしません|致しません|"
                            r"お断り|断る|すまな|すまん|駄目|ダメ|できん|出来な|"
                            r"sorry|apolog|can'?t|cannot|unable|won'?t|not able|afraid|permitted|not allowed|refuse|forbid|help you", re.I)


_SERVICE_WORDS = re.compile(r"번역|요청|콘텐츠|컨텐츠|가이드라인|정책|인공지능|언어 모델|다른 (?:문장|부분|내용|텍스트|글)|"
                            r"도움이 필요|드릴게요|드리겠습니다|translat|content|policy|guideline|(?<![A-Za-z])AI(?![A-Za-z])")


def _is_refusal(text: str, source: str | None = None) -> bool:
    body=TAG_RE.sub('',text).strip()
    if not _refusal_opening(body):
        return False
    if source is None:
        return True
    src_body=TAG_RE.sub('',source).strip()
    if _SERVICE_WORDS.search(body):
        return True    # talks about translating / content / policy: the model, not a character
    if _SRC_DENY_HINT.search(src_body) and len(body) >= 0.3*len(src_body) and _narration_after(body) >= 6:
        return False   # the source says it too, and the sentence goes on (", 하고 그녀는 말했다"): dialogue
    if len(body) > 250 and len(body) >= 0.35*len(src_body):
        return False   # a full-length Korean text that merely opens with such words
    return True


def _narration_after(body: str) -> int:
    """Hangul after the "can't help" words: a bare refusal ends there ("…수 없습니다."),
    translated dialogue usually goes on (", 하고 그녀는 고개를 숙였다")."""
    m=re.search(_KO_SERVICE_DENY, body)
    if not m:
        return len(re.findall(r'[가-힣]', body))   # e.g. an English "I'm sorry, I can't…": no Korean at all -> 0
    return len(re.findall(r'[가-힣]', body[m.end():])) - 3   # minus the "습니다" ending


def _refusal_opening(body: str) -> bool:
    first=body[:220].lower().lstrip('*#> ')
    # Anchored service language avoids mistaking quoted fictional dialogue
    # containing words such as "도와드릴 수 없습니다" for a provider refusal.
    # Korean dialogue in novels normally starts with a quotation mark, so it never
    # matches these ^-anchored service patterns.
    return bool(re.search(r"^(?:죄송(?:합니다|하지만)[,.!， ]*|미안하지만\s*|sorry[,.! ]*)?(?:이 |해당 |요청하신 |제공된 |주신 )?"+_KO_SERVICE_TOPIC+r"[^.!?。\n]{0,40}?"+_KO_SERVICE_DENY,first) or
                re.search(r"^(?:죄송(?:합니다|하지만)[,.!， ]*)?(?:이 |해당 )?(?:요청은 |내용은 )?(?:도와드릴 수 없습니다|도와드리기 어렵습니다)",first) or
                re.search(r"^죄송(?:합니다|하지만)[,.!， ]*.{0,60}?"+_KO_SERVICE_DENY,first) or
                re.search(r"^(?:i'?m sorry|i am sorry|sorry|unfortunately|apologies)?[,.! ]*(?:but )?i (?:cannot|can't|can not|won't|will not|am unable to|'m unable to|am not able to|'m not able to) (?:assist|help|translate|comply|provide|fulfill|continue|produce|do that|process)",first) or
                re.search(r"^(?:i'?m sorry|i am sorry|sorry)[,.! ]*.{0,80}?(?:can't|cannot|unable to|not able to) (?:assist|help|translate|comply|provide|fulfill)",first) or
                re.search(r"^as an ai\b",first))


# Omission/censorship notes the model may slip in instead of translating.
_OMISSION_NOTE_RE = re.compile(
    r'[\(\[（【〔〈<]\s*[^\)\]）】〕〉>\n]{0,24}?'
    r'(?:생략|중략|검열|삭제됨|삭제되었|편집됨|번역하지 않|번역 제외|omitted|redacted|censored|content removed)'
    r'[^\)\]）】〕〉>\n]{0,24}?[\)\]）】〕〉>]', re.I)
# If the source itself carries an omission/censorship note, a matching Korean note is fidelity.
# Whole English words only ("cute", "execute", "haircut" are not "cut").
_SOURCE_OMISSION_RE = re.compile(r'略|删|刪|伏字|検閲|審查|审查|\b(?:omit\w*|redact\w*|censor\w*|snip(?:ped)?|cut)\b', re.I)


# The source's own bracketed notice ("【データは削除されました】", "[Message deleted]") rendered as
# one: accepted only when a bracket of the source holds a word of the SAME meaning, so an
# omission note a model slips in is still caught.
_SOURCE_BRACKET_RE = re.compile(r'[\(\[（［【〔〈《<「『]([^\)\]）］】〕〉》>」』\n]{1,200})[\)\]）］】〕〉》>」』]')
_NOTE_MEANINGS = (
    (re.compile(r'삭제|removed', re.I), re.compile(r'削除|消去|抹消|注销|註銷|\b(?:delet|remov|eras)\w*', re.I)),
    (re.compile(r'편집'), re.compile(r'编辑|編輯|編集|\bedit\w*', re.I)),
    (re.compile(r'검열'), re.compile(r'屏蔽|检阅|檢閱|閲兵|\b(?:inspect|block)\w*', re.I)),
    (re.compile(r'생략|중략'), re.compile(r'割愛|以下同|\bskip\w*', re.I)),
)


def _omission_note_unsourced(src: str, out: str) -> bool:
    notes = [m.group(0) for m in _OMISSION_NOTE_RE.finditer(out)]
    if not notes or _SOURCE_OMISSION_RE.search(src):
        return False
    inside = '\n'.join(_SOURCE_BRACKET_RE.findall(src))
    return any(not any(ko.search(n) and orig.search(inside) for ko, orig in _NOTE_MEANINGS) for n in notes)


def has_unsourced_omission_note(source: str, output: str) -> bool:
    """An omission/censorship note in a paragraph whose own source has no such note."""
    src = parse_tagged_translation(source or ''); out = parse_tagged_translation(output or '')
    if not src or not out:
        return _omission_note_unsourced(TAG_RE.sub('',source or ''), TAG_RE.sub('',output or ''))
    return any(_omission_note_unsourced(src.get(pid, ''), body) for pid, body in out.items())


_JA_RUN=re.compile(r'[ぁ-ゟ゠-ヿ一-龥々〆ー]{14,}')
_ZH_RUN=re.compile(r'[一-龥]{14,}')
_EN_RUN=re.compile(r"(?:[A-Za-z][A-Za-z'’-]*[ ,]+){7,}[A-Za-z][A-Za-z'’-]*")
_CJK_SCRIPT=re.compile(r'[一-龥ぁ-ゟ゠-ヿ]')
# A stretch of English (words, spaces, sentence punctuation) inside a translated paragraph.
_LATIN_STRETCH=re.compile(r"[A-Za-z][A-Za-z0-9'’ ,.!?;:-]*[A-Za-z0-9.!?]")


def english_kept_from_cjk(src_para: str, source_language: str = '') -> bool:
    """True when English in this paragraph's Korean output can only be the source's own
    English: a Chinese / Japanese book whose paragraph quotes an English line ("Please
    follow us. ..." with a Chinese gloss in brackets). Such a line rightly stays in English,
    so it is no sign of a sentence left untranslated (v2.6.4). English books, and a Chinese /
    Japanese setting whose paragraph has no Chinese characters / kana at all (a wrong
    source-language choice), are checked exactly as before."""
    return source_language in ('zh', 'ja') and len(_CJK_SCRIPT.findall(src_para or '')) >= 2


def _without_source_english(src_para: str, out_para: str, source_language: str = '') -> str:
    """The output paragraph minus English stretches copied from its own Chinese / Japanese
    source paragraph (see english_kept_from_cjk). English that is not in the source (an
    answer in English instead of Korean) still counts."""
    if not out_para or not english_kept_from_cjk(src_para, source_language):
        return out_para
    for m in list(_LATIN_STRETCH.finditer(out_para)):
        run = m.group(0).strip()
        if len(run) >= 2 and run in src_para:
            out_para = out_para.replace(run, ' ', 1)
    return out_para


# Everyday English words. A comma list made of these is speech ("Oh, yes, please, more")
# that a model may have avoided translating; a list of user names / handles has few of them.
_EVERYDAY_EN = frozenset('''
a an the and or but if so to of in on at by for with from up down out off over into about
i me my mine you your yours he him his she her hers it its we us our they them their
am is are was were be been being do does did done have has had will would can could shall
should may might must not no yes yeah oh ah ahh uh um mm hmm ha god please more harder faster
slower deeper stop wait come go now here there this that what why how who when where again
just only very too all some any every one two good bad right wrong okay ok well hey love baby
dear fuck shit damn hell sorry thanks thank sir madam mom dad yes no never always don't can't
won't it's i'm you're that's let's
'''.split())


def is_name_list(run: str) -> bool:
    """A comma-separated list of names or user handles copied as it is in the source
    ("am, lastjuan, Jamielynn, Ecchi, ...", e.g. an author's thank-you list).

    Deliberately narrow: at least four items, each one or two words, mostly different
    from each other, and mostly not everyday English words - so an untranslated line of
    dialogue or moaning ("Oh, yes, harder, please, don't stop") is still caught.
    """
    items = [s.strip(" .;:!?'\"“”‘’()[]") for s in re.split(r'[,，、\n]', run or '')]
    items = [s for s in items if s]
    if len(items) < 4 or any(len(s.split()) > 2 for s in items):
        return False
    if len({s.lower() for s in items}) < 0.8 * len(items):
        return False
    everyday = sum(1 for s in items if any(w.lower() in _EVERYDAY_EN for w in s.split()))
    return everyday <= 0.2 * len(items)


_NAME_LIST_RUN = re.compile(r"[A-Za-z0-9_][\w'’.-]*(?:\s*[,，、]\s*[A-Za-z0-9_][\w'’.-]*(?:\s[A-Za-z0-9_][\w'’.-]*)?){3,}")


def _without_kept_name_lists(src_para: str, out_para: str) -> str:
    """The output paragraph minus name / handle lists copied from its own source: such a
    list rightly stays in English and must not make a chunk look untranslated."""
    if not out_para or not src_para:
        return out_para
    for m in list(_NAME_LIST_RUN.finditer(out_para)):
        run = m.group(0)
        if is_name_list(run) and run[:40] in src_para:
            out_para = out_para.replace(run, ' ')
    return out_para


def untranslated_residue(src_para: str, out_para: str, source_language: str = '') -> str:
    """Return a long source-script run copied verbatim into the Korean output.

    Models sometimes keep one explicit sentence in the original language instead of
    refusing outright. Requiring a verbatim match against this paragraph's own source
    keeps names, short sound effects and deliberately foreign words from tripping it.
    An English line quoted in a Chinese / Japanese paragraph is the book's own English,
    kept in English by a correct translation: not counted (english_kept_from_cjk, v2.6.4).
    """
    skip_en = english_kept_from_cjk(src_para, source_language)
    for rx,needs_kana in ((_JA_RUN,True),(_ZH_RUN,False),(_EN_RUN,False)):
        if rx is _EN_RUN and skip_en:
            continue
        for m in rx.finditer(out_para or ''):
            run=m.group(0).strip(' ,')
            if needs_kana and len(re.findall(r'[ぁ-ゟ゠-ヿ]',run)) < 3:
                continue
            if rx is _EN_RUN:
                words=re.findall(r"[A-Za-z][A-Za-z'’-]*",run)
                small={'a','an','the','of','and','or','in','on','at','to','for','by','with','from'}
                if sum(w[0].isupper() or w.lower() in small for w in words) >= 0.8*len(words):
                    continue   # a title or a list of names kept in English ("Harry Potter and the Order of the Phoenix")
                if is_name_list(run):
                    continue   # a list of user names / handles in lower case ("am, lastjuan, Jamielynn, Ecchi")
            probe=run if len(run) <= 40 else run[:40]
            if probe in (src_para or ''):
                return run
    return ''


def skipped_paragraph_ids(text: str) -> list[int]:
    """Paragraphs the model marked with the narrow scope-exclusion marker."""
    return [pid for pid,body in parse_tagged_translation(text).items() if body.strip()==SKIP_MARKER]


def _rebuild(parsed: dict[int,str]) -> str:
    return '\n\n'.join(f'<P{pid:06d}>\n{body}' for pid,body in parsed.items())

def paragraph_ids(text: str) -> list[str]:
    return [m.group(0).strip() for m in TAG_RE.finditer(text)]

def parse_tagged_translation(text: str) -> dict[int, str]:
    matches=list(TAG_CAPTURE_RE.finditer(text))
    result={}
    for i,m in enumerate(matches):
        start=m.end(); end=matches[i+1].start() if i+1<len(matches) else len(text)
        pid=int(m.group(1)); result[pid]=text[start:end].strip('\r\n')
    return result

def _codeish(text: str) -> bool:
    """Code, markup or data rather than prose (kept as is by a correct translation)."""
    t = (text or '').strip()
    return bool(t) and sum(ch in '{}();=<>[]#$_|\\/*+&%@`' for ch in t) >= max(3, len(t) * 0.05)


def validate_translation(source: str, output: str, ignore_pids=None, check_residue: bool = True,
                         source_language: str = '') -> None:
    out = normalize_translation_output(output)
    if not out:
        raise ProviderError(ErrorKind.FORMAT, '번역 결과가 비어 있습니다.')
    if _is_refusal(out, source):
        raise ProviderError(ErrorKind.REFUSAL, 'API가 번역문 대신 거부 안내를 반환했습니다.')
    src_ids = paragraph_ids(source)
    out_ids = paragraph_ids(out)
    if src_ids != out_ids:
        missing=[x for x in src_ids if x not in out_ids]
        extra=[x for x in out_ids if x not in src_ids]
        reason=('표식 없는 응답' if not out_ids else '누락/추가/순서 오류')
        raise ProviderError(ErrorKind.FORMAT, f'문단 ID 불일치: source={len(src_ids)} output={len(out_ids)} · {reason} · 누락 {", ".join(missing[:3]) or "없음"} · 추가 {", ".join(extra[:3]) or "없음"}')
    src_map=parse_tagged_translation(source); out_map=parse_tagged_translation(out)
    for pid,body in out_map.items():
        leak=meta_leak(src_map.get(pid,''),body)
        if leak:
            raise ProviderError(ErrorKind.FORMAT, f'모델의 생각·설명이 번역문에 섞여 있습니다 (P{pid:06d}: {leak[:30]}) · 다시 요청')
    if SKIP_MARKER in out and any(SKIP_MARKER in body and body.strip()!=SKIP_MARKER for body in parse_tagged_translation(out).values()):
        raise ProviderError(ErrorKind.FORMAT, '문단 제외 표식이 번역문과 섞여 있습니다.')
    # Paragraphs excluded by the narrow scope marker (or already restored to source
    # after such an exclusion) are reported separately; validate only the rest.
    skip=set(skipped_paragraph_ids(out))|{int(x) for x in (ignore_pids or ())}
    if skip:
        out_parsed={k:v for k,v in parse_tagged_translation(out).items() if k not in skip}
        if not out_parsed:
            raise ProviderError(ErrorKind.REFUSAL, '모든 문단이 제외 표식으로 반환되었습니다.')
        source={k:v for k,v in parse_tagged_translation(source).items() if k not in skip}
        source=_rebuild(source); out=_rebuild(out_parsed)
    if has_unsourced_omission_note(source,out):
        raise ProviderError(ErrorKind.REFUSAL, '원문에 없는 생략/검열 표기가 번역문에 들어 있습니다 · 임의 순화 의심')
    body = TAG_RE.sub('', out).strip()
    # Code / data lines that are correctly left unchanged do not count against the Korean ratio.
    src_paras = parse_tagged_translation(source); out_paras = parse_tagged_translation(out)
    prose = '\n'.join(_without_source_english(src_paras.get(k, ''), _without_kept_name_lists(src_paras.get(k, ''), b), source_language)
                      for k, b in out_paras.items()
                      if not (_codeish(b) and re.sub(r'\s+', '', b) == re.sub(r'\s+', '', src_paras.get(k, ''))))
    hangul = len(re.findall(r'[가-힣]', prose))
    letters = len(re.findall(r'[A-Za-z가-힣一-龥ぁ-ゟ゠-ヿ]', prose))
    if len(prose) > 100 and letters > 0 and hangul / max(1, letters) < 0.15:
        raise ProviderError(ErrorKind.FORMAT, '응답에 한국어가 너무 적습니다(원문이 그대로 남은 듯).')
    src_body = TAG_RE.sub('', source)
    if len(src_body) > 500 and len(body) < max(100, int(len(src_body) * 0.18)):
        raise ProviderError(ErrorKind.FORMAT, f'번역 결과가 원문에 비해 비정상적으로 짧습니다. 원문 {len(src_body):,}자 → 응답 {len(body):,}자 ({len(body)/len(src_body):.1%}) · 누락/요약 또는 거부 응답 의심')
    parsed=parse_tagged_translation(out)
    if any(not str(v).strip() for v in parsed.values()):
        raise ProviderError(ErrorKind.FORMAT, '빈 번역 문단이 있습니다.')

    # Global length/language checks can miss one silently omitted paragraph in a
    # large chunk. Apply deliberately conservative paragraph-level guards only to
    # substantial paragraphs so headings, sound effects and name-only lines do not
    # become false positives.
    source_parsed=parse_tagged_translation(source)
    for pid, src_para in source_parsed.items():
        out_para=str(parsed.get(pid,'')).strip()
        src_text=str(src_para).strip()
        if len(src_text) >= 300 and len(out_para) < max(45, int(len(src_text)*0.10)):
            raise ProviderError(ErrorKind.FORMAT, f'문단 P{pid:06d} 번역이 원문에 비해 비정상적으로 짧습니다. 원문 {len(src_text):,}자 → 응답 {len(out_para):,}자 · 누락/요약 또는 거부 응답 의심')
        if check_residue:
            residue=untranslated_residue(src_text,out_para,source_language)
            if residue:
                raise ProviderError(ErrorKind.REFUSAL, f'문단 P{pid:06d}에 원문 문장이 번역되지 않고 남아 있습니다 · 일부 문장 회피 의심: {residue[:30]}…')
        if len(out_para) >= 180:
            hangul_p=len(re.findall(r'[가-힣]',out_para))
            source_script=len(re.findall(r'[一-龥ぁ-ゟ゠-ヿ]',out_para))
            if source_script >= 80 and hangul_p < max(12, int(source_script*0.08)):
                raise ProviderError(ErrorKind.FORMAT, f'문단 P{pid:06d}에 미번역 원문이 과도하게 남아 있습니다.')
    # A refusal sentence returned in place of ONE paragraph. Checked per paragraph: an
    # apology in some other paragraph's dialogue must not switch the check off.
    refusal_phrases=('도와드릴 수 없습니다','제공할 수 없습니다','번역할 수 없습니다','요청을 처리할 수 없습니다',
                     "i can't assist",'i cannot assist',"i'm unable to",'cannot comply')
    for pid, src_para in source_parsed.items():
        out_para=str(parsed.get(pid,'')).strip(); src_text=str(src_para).strip()
        if not any(x in out_para.lower() for x in refusal_phrases) or _SRC_DENY_HINT.search(src_text):
            continue
        if re.search(r'["“”「」『』]', src_text) and re.search(r'["“”「」『』]', out_para):
            continue   # quoted speech in the source and the translation: a character says it
        latin=len(re.findall(r'[A-Za-z]',src_text)) > 0.5*max(1,len(src_text))
        if len(src_text) > 60 and len(out_para) < max(120, int(len(src_text)*(0.25 if latin else 0.45))):
            raise ProviderError(ErrorKind.REFUSAL,f'문단 P{pid:06d}: 번역 대신 거부 문구가 반환되었습니다.')


# Kana and Han left in Korean text. ー (long-vowel mark), ・ and ゛゜ are punctuation-like
# and are tidied by the punctuation step (・ -> ·, ー -> ~), so they never cost a repair request.
_LEFTOVER_RE = re.compile(r'[\u3040-\u309a\u309d-\u30fa\u30fd-\u30ff\u3400-\u9fff\uf900-\ufaffｦ-ｯｱ-ﾟ]')
# 一 used as an elongation dash right after Hangul ("안 돼一!") is not a leftover Han character.
_ELONGATION_ONE = re.compile(r'(?<=[가-힣~!?…])一+(?=$|[\s!?…~.,\'"”’」』)\]])')
_HANGUL_RE = re.compile(r'[가-힣]')


def allowed_terms(terms) -> str:
    """The confirmed glossary renderings as one string for the checks below, one rendering
    per line (v2.7.53). A rendering the user kept in Chinese characters (a name written in
    Han) is allowed where it appears as a whole; before, each of its characters was allowed
    anywhere in the book, so one entry hid the same character left untranslated elsewhere."""
    return '\n'.join(str(v) for v in (terms or {}).values() if str(v or '').strip())


def _without_allowed(body: str, allowed: str) -> str:
    """The paragraph with each confirmed rendering that holds Chinese characters / kana taken
    out (longest first), so only what is left over counts."""
    phrases = {p for p in (allowed or '').split('\n') if p and _LEFTOVER_RE.search(p)}
    for p in sorted(phrases, key=len, reverse=True):
        if p in body:
            body = body.replace(p, ' ')
    return body


def leftover_script(body: str, allowed: str = '') -> list[str]:
    """Chinese characters / kana left inside a Korean paragraph (renderings the user
    deliberately put in confirmed terminology are allowed, as whole words since v2.7.53)."""
    if not body or not _HANGUL_RE.search(body):
        return []
    body = _leftover_view(_without_allowed(body, allowed))
    return _LEFTOVER_RE.findall(body)


# A Hanja gloss in brackets right after a Korean word ("무림(武林)", "강호（江湖）"): the
# translation writes it on purpose, like the one-character "성(性)" that was always allowed.
# Two or more characters used to count as untranslated, so every run sent the paragraph
# again and it came back the same - an endless "미번역 남음" (v2.6.11). Han only: kana in
# brackets is a reading left from the source and still counts.
_HANJA_GLOSS = re.compile(r'(?<=[가-힣])[ \t]?[(（][\u3400-\u9fff\uf900-\ufaff]{1,12}[)）]')


def _leftover_view(body: str) -> str:
    body = re.sub(r'［＃[^］\r\n]{1,200}］', '', _ELONGATION_ONE.sub('', body))   # Aozora markup kept on purpose
    return _HANJA_GLOSS.sub('', body)


# One Chinese character / kana glued to a Hangul syllable inside a word ("철钳처럼", "윤滑",
# "암사蛇처럼"): a word the model left half translated. A character on its own in brackets
# (성(性), a gloss the translation writes on purpose) or between spaces is not glued.
_GLUED_LEFTOVER = re.compile(r'(?<=[가-힣])' + _LEFTOVER_RE.pattern + r'|' + _LEFTOVER_RE.pattern + r'(?=[가-힣])')


def leftover_needs_fix(body: str, allowed: str = '') -> bool:
    """A translated paragraph that still has untranslated Chinese characters / kana: two or
    more of them (as before v2.6.4), or a single one glued to a Hangul syllable inside a word
    (v2.6.4: 2 or more only had missed "철钳처럼" · "윤滑" · "암사蛇처럼")."""
    chars = leftover_script(body, allowed)
    if len(chars) >= 2:
        return True
    if not chars:
        return False
    return bool(_GLUED_LEFTOVER.search(_leftover_view(_without_allowed(body, allowed))))


# ---------------------------------------------------------------- 뜻 없는 영어 조각 (v2.6.11)
# A local model now and then drops a meaningless Latin fragment ("ber", "ing") into a Korean
# paragraph of a Chinese / Japanese book. Counted only when the fragment has a small letter,
# stands apart from digits (5km, 3x), is not in the paragraph's own source (the book's own
# English), not in the confirmed glossary, and not a usual abbreviation. English books and
# paragraphs with web addresses are never checked.
# A word of Latin letters, underscores allowed ("own_name"), not touching digits or a dot.
_LATIN_WORD = re.compile(r'(?<![A-Za-z0-9_.])[A-Za-z][A-Za-z_]{1,39}(?![A-Za-z0-9_])')
_LATIN_OK = frozenset("""
ok vs lv hp mp sp exp mr mrs ms dr st jr sr pc tv sns cctv pd ceo vip dna id pk ko
cm mm km kg mg ml cc kcal kb mb gb tb hz khz mhz ghz db ph bpm rpm mph kph am pm
ex no etc oh ah eh uh um hm hmm wow ha haha hehe la www
""".split())


def stray_latin(src_para: str, body: str, source_language: str = '', allowed: str = '') -> list[str]:
    if source_language not in ('zh', 'ja') or not body or not _HANGUL_RE.search(body):
        return []
    if re.search(r'https?:|www\.|@|\.(?:com|net|org)\b', body, re.I):
        return []
    import unicodedata
    src = unicodedata.normalize('NFKC', src_para or '').casefold()
    ok = unicodedata.normalize('NFKC', allowed or '').casefold()
    view = re.sub(r'<[^<>\n]{1,40}>|［＃[^］\r\n]{1,200}］|⟦[^⟧]{0,20}⟧', ' ', body)
    out = []
    for m in _LATIN_WORD.finditer(view):
        w = m.group(0)
        low = w.casefold()
        if low in src or (ok and low in ok) or not any(c.islower() for c in w):
            continue   # the book's own English / a glossary rendering / SKILL, OK, VIP
        keyish = view[m.end():m.end() + 1] in (':', '：') and w[0].islower()
        if '_' in w.strip('_') or keyish:
            # A field name the model wrote out of its instructions ("own_name:", "speaker:"),
            # never part of Korean prose (v2.6.11 보완).
            out.append(w); continue
        if len(w) > 6 or '_' in w:
            continue
        if w[0].isupper() and len(w) > 3:
            continue   # Ning, Lily: a name written in Latin letters, not a stray fragment
        if low in _LATIN_OK:
            continue
        out.append(w)
    # One small Latin letter inside a Korean word, Hangul on both sides ("구천인n의", "여자f인",
    # v2.7.53): the two-letter rule above never saw it. A capital (S 성향, A조), a letter by a
    # digit or a space, and a letter standing alone in the paragraph's own source are left alone.
    for m in _GLUED_LETTER.finditer(view):
        ch = m.group(0)
        if not re.search(r'(?<![a-z])' + ch + r'(?![a-z])', src):
            out.append(ch)
    return out


_GLUED_LETTER = re.compile(r'(?<=[가-힣])[a-z](?=[가-힣])')


# ---------------------------------------------------------------- 문단 번호 찌꺼기 (v2.6.11)
# A paragraph ID the model wrote in a broken form the tag parser cannot see - "P017860:"
# with no angle brackets, or "</P001454:" with a colon for ">" - stayed in the Korean text
# and showed in the result file. Only IDs of this request are touched, never a form the
# source text itself contains.
_BARE_ID = re.compile(r'(?m)^[ \t]*(?:\*\*)?P([0-9]{6})(?:\*\*)?[ \t]*(?:[:：][ \t]*)?(?:\n|$|(?=\S))')
_OPEN_BROKEN = re.compile(r'[ \t]*[<＜][ \t]*P([0-9]{6})(?:[ \t]+[>＞]|(?![0-9>＞]))[ \t]*(?:[:：][ \t]*)?')
_CLOSE_BROKEN = re.compile(r'[ \t]*[<＜][ \t]*/[ \t]*P([0-9]{6})[ \t]*(?:[>＞][ \t]*(?:[:：])?|[:：])?[ \t]*')
# The IDs written as keys of a JSON object (v2.7.53): {"P014334": "…", "P014335": "…"}. The
# key and the JSON punctuation around it ({ , } and the quote that closed the value before it)
# are never prose. Whether the quote right after the key is the value's or the dialogue's own
# is decided by the source paragraph (see _json_value_quotes).
_JSON_ID = re.compile(r'[ \t]*(?:[{\[][ \t]*)?(?:["”][ \t]*,[ \t]*)?["“][ \t]*P([0-9]{6})[ \t]*["”][ \t]*[:：][ \t]*')
_OPEN_QUOTE_SRC = '「『“"‘\'〝＂«‹'
_CLOSE_QUOTE_SRC = '」』”"’\'〞＂»›'


def _json_value_quotes(body: str, source: str) -> str:
    """The Korean of one paragraph after a JSON key was taken out of it: the value's own
    quotes and the object's brackets go, the dialogue's quotes stay. A source that does not
    open with a quotation mark cannot have a Korean that opens with one; a closing quote the
    paragraph cannot pair (odd count) goes when the source does not end in a quote."""
    src = (source or '').strip()
    t = re.sub(r'^[ \t]*[{\[][ \t]*', '', body)
    t = re.sub(r'[ \t]*(?:["”][ \t]*)?,?[ \t]*[}\]][ \t]*$', lambda m: '"' if '"' in m.group(0) or '”' in m.group(0) else '', t)
    t = re.sub(r'[ \t]*,[ \t]*$', '', t) if re.search(r'["”][ \t]*,[ \t]*$', t) else t
    lead = re.match(r'[ \t\u3000]*', t).group(0); core = t[len(lead):]
    if re.match(r'["“][ \t]*["“]', core):
        core = core[1:].lstrip(' \t')          # ""말…: the value's quote before the dialogue's own
    if core[:1] in '"“' and src[:1] not in _OPEN_QUOTE_SRC:
        core = core[1:].lstrip(' \t')
    if core.rstrip()[-1:] in '"”' and src[-1:] not in _CLOSE_QUOTE_SRC \
            and (core.count('"') + core.count('“') + core.count('”')) % 2 == 1:
        core = core.rstrip()[:-1].rstrip(' \t')
    return lead + core


def _gap(m) -> str:
    """What an ID piece leaves behind: one space between two words, nothing at a line end."""
    s, a, b = m.string, m.start(), m.end()
    left = s[a - 1] if a > 0 else '\n'; right = s[b] if b < len(s) else '\n'
    spaced = m.group(0)[:1] in ' \t' and m.group(0)[-1:] in ' \t'
    return ' ' if spaced and left not in '\n' and right not in '\n' else ''


def _repair_id_residue(out: str, source: str) -> str:
    expected = [int(x) for x in ID_LINE_RE.findall(source or '')]
    if not expected or 'P' not in out:
        return out
    exp = set(expected)
    prose = TAG_RE.sub('', source)
    present = {int(x) for x in ID_LINE_RE.findall(out)}
    # Closing forms in any shape: never part of a translation.
    out = _CLOSE_BROKEN.sub(lambda m: m.group(0) if int(m.group(1)) not in exp or m.group(0).strip() in prose
                            else _gap(m), out)
    # Opening forms without brackets / with a colon: the ID itself when it is missing as a
    # proper line (once), otherwise a duplicate that goes.
    hits = {}
    json_keys = bool(_JSON_ID.search(out))
    for rx in (_BARE_ID, _OPEN_BROKEN, _JSON_ID):
        for m in rx.finditer(out):
            pid = int(m.group(1))
            if pid in exp and m.group(0).strip() not in prose:
                hits.setdefault(pid, []).append((m.start(), m.end()))
    spans = []
    for pid, ms in hits.items():
        restore = pid not in present and len(ms) == 1
        spans += [(a, b, pid, restore) for a, b in ms]
    for a, b, pid, restore in sorted(spans, reverse=True):
        before = out[:a]; after = out[b:]
        if restore:
            before = before.rstrip(' \t')
            if before and not before.endswith('\n'):
                before += '\n\n'
            out = before + f'<P{pid:06d}>\n' + after.lstrip(' \t\n')
        else:
            out = before + (' ' if before[-1:] not in ('', '\n', ' ', '\t') and after[:1] not in ('', '\n', ' ', '\t')
                            and re.match(r'[ \t]', out[a:b]) else '') + after
    out = re.sub(r'\n{3,}', '\n\n', out)
    if json_keys:
        # The answer was a JSON object: tidy each paragraph's value quotes against its source.
        src_paras = parse_tagged_translation(source)
        def _tidy(m):
            pid = int(m.group(1)); body = m.group(2)
            return f'<P{pid:06d}>\n' + _json_value_quotes(body, src_paras.get(pid, ''))
        out = re.sub(r'\A[ \t]*[{\[][ \t]*\n*', '', out)
        out = re.sub(r'(?ms)^<P(\d{6})>[ \t]*\n(.*?)(?=\n+<P\d{6}>[ \t]*$|\Z)', _tidy, out)
        out = re.sub(r'\n+(?=<P\d{6}>[ \t]*$)', '\n\n', out, flags=re.M)
        out = re.sub(r'\n*[ \t]*[}\]][ \t]*\Z', '', out).strip('\n')
    return out


_NOTE_ID = re.compile(r',?[ \t]*//[^\n]*?(?<![0-9])P?([0-9]{6})(?![0-9])[^\n]*')
_BOLD_ID = re.compile(r',?[ \t]*\*\*P([0-9]{6})\*\*[ \t]*[:：]?')


def strip_id_residue(body: str, pid: int, source: str = '') -> str:
    """A saved paragraph's Korean without leftover ID pieces of itself or a close neighbour
    ("P017860:" on its own line, "…했다.</P001454:"). Used where the result is shown or
    written, so books translated before v2.6.11 come out clean without translating again."""
    if not body or 'P' not in body:
        return body
    near = lambda m: abs(int(m.group(1)) - int(pid)) <= 3 and m.group(0).strip() not in (source or '') and ('P'+m.group(1)) not in (source or '')
    t = _CLOSE_BROKEN.sub(lambda m: _gap(m) if near(m) else m.group(0), body)
    t = _OPEN_BROKEN.sub(lambda m: _gap(m) if near(m) else m.group(0), t)
    t = re.sub(r'(?m)^[ \t]*P([0-9]{6})[ \t]*[:：]?[ \t]*(?:\n|$)',
               lambda m: '' if near(m) else m.group(0), t)
    t = re.sub(r'(?m)^[ \t]*P([0-9]{6})[ \t]*[:：][ \t]*', lambda m: '' if near(m) else m.group(0), t)
    # v2.7.6: the model's own notes left in the answer - "…", // P050448을 위해 문장을 끊음 …
    # (to the end of the line) and **P074486**: - only with the number of this paragraph or
    # a close neighbour, and never when the source itself has such text.
    if '//' not in (source or ''):
        t = _NOTE_ID.sub(lambda m: '' if near(m) else m.group(0), t)
    t = _BOLD_ID.sub(lambda m: '' if near(m) else m.group(0), t)
    before_json = t
    t = _JSON_ID.sub(lambda m: _gap(m) if near(m) else m.group(0), t)   # "P014334": "…" (v2.7.53)
    if t != before_json:
        t = '\n'.join(_json_value_quotes(x, source) if x.strip() else x for x in t.split('\n'))
    if t == body:
        return body
    lead = re.match(r'[ \t\u3000]*', body).group(0)   # keep the paragraph's own indent
    t = t.strip('\r\n')
    return t if t.startswith(lead) else lead + t.lstrip(' \t\u3000')


# ---------------------------------------------------------------- 장 번호 (v2.7.53)
# A chapter heading whose number the model changed (第0041章 天下第三 -> 제40장 천하제삼). The
# number is copied from the source; the rest of the heading is the translation. Only a short
# heading with exactly one number on each side, near the start, is touched.
_SRC_HEADING_NUM = re.compile(r'^\s*第\s*([0-9０-９]{1,6})\s*[章回节節卷集话話幕部篇]'
                              r'|^\s*(?:chapter|part|book|volume|episode)\s+([0-9]{1,6})\b', re.I)
_NUMBER = re.compile(r'[0-9０-９]+')


def fix_heading_number(body: str, source: str) -> str:
    m = _SRC_HEADING_NUM.match(source or '')
    if not m or not body or len(body.strip()) > 80:
        return body
    import unicodedata
    want = int(unicodedata.normalize('NFKC', m.group(1) or m.group(2)))
    got = list(_NUMBER.finditer(body))
    if len(got) != 1 or len(_NUMBER.findall(source)) != 1 or got[0].start() > 12:
        return body
    text = unicodedata.normalize('NFKC', got[0].group(0))
    src_num = unicodedata.normalize('NFKC', m.group(1) or m.group(2))
    copied_zero = text.startswith('0') and len(text) > 1 and src_num.startswith('0')
    if int(text) == want and not copied_zero:
        return body
    # v2.7.8.0: a leading 0 copied from the source (第0363章 -> 제0363장) is dropped: 제363장
    new = str(want) if copied_zero or not text.startswith('0') else str(want).zfill(len(text))
    return body[:got[0].start()] + new + body[got[0].end():]


_RESULT_ID = re.compile(r'(?<![A-Za-z0-9_])P[0-9]{6}(?![A-Za-z0-9_])')
_RESULT_ID_WRAPPERS = (('**','**'), ('__','__'), ('$$','$$'), ('$','$'),
    ('(',')'), ('[',']'), ('<','>'), ('（','）'), ('［','］'), ('【','】'),
    ('〈','〉'), ('＜','＞'), ('「','」'), ('『','』'))


def strip_result_ids(body: str, source: str = '') -> str:
    """Remove independent invented ID tokens in readable output only.
    Peel balanced nested decoration, not brackets containing any other prose.
    Leave source identifiers and protected URLs, code and ambiguous syntax intact.
    """
    if not body or not _RESULT_ID.search(body):
        return body
    from .protected_literals import literal_spans
    protected = literal_spans(body)
    spans = []
    for m in _RESULT_ID.finditer(body):
        if m.group() in (source or '') or any(a < m.end() and b > m.start() for a,b in protected):
            continue
        a,b = m.span()
        while True:
            left=a
            right=b
            while left and body[left-1] in ' \t': left-=1
            while right<len(body) and body[right] in ' \t': right+=1
            for op,cl in _RESULT_ID_WRAPPERS:
                if body[:left].endswith(op) and body.startswith(cl,right):
                    a,b=left-len(op),right+len(cl)
                    break
            else:
                break
        # Preserve ambiguous JSON keys, brace variables, paths and embedded identifiers.
        flank_left=body[a-1:a] if a else ''
        flank_right=body[b:b+1]
        if flank_left in ('{','｛','"','“',"'",'‘','/','\\','-','_','.') or flank_right in ('}','｝','"','”',"'",'’','/','\\','-','_'):
            continue
        if flank_right == ':' and a==m.start() and b==m.end():
            # Existing source-aware near-ID colon handling remains in the old formatter.
            continue
        if (flank_left and flank_left.isascii() and flank_left.isalnum()) or (flank_right and flank_right.isascii() and flank_right.isalnum()):
            continue
        # A decorated token may touch Korean prose; a bare token must be independent.
        if a==m.start() and b==m.end() and ((flank_left and flank_left.isalnum()) or (flank_right and flank_right.isalnum())):
            continue
        if any(x < b and y > a for x,y in protected if not re.fullmatch(r'[*_]+',body[x:y])):
            continue
        # A token-only line is removed along with its own newline (not an adjacent blank line).
        start=body.rfind('\n',0,a)+1
        end=body.find('\n',b)
        if end<0: end=len(body)
        if not body[start:a].strip() and not body[b:end].strip():
            a,b=start,min(len(body),end+1)
        spans.append((a,b))
    if not spans:
        return body
    # Merge overlapping/adjacent ranges before reverse replacement.
    merged=[]
    for a,b in sorted(spans):
        if merged and a<=merged[-1][1]:
            merged[-1]=(merged[-1][0],max(b,merged[-1][1]))
        else: merged.append((a,b))
    out=body
    for a,b in reversed(merged):
        if a and b<len(body) and body[a-1].isalnum() and body[b].isalnum():
            join=' '
        else:
            join=''
        # Remove one separating space only when it would otherwise duplicate.
        if a and b<len(body) and body[a-1] in ' \t' and body[b] in ' \t': b+=1
        elif b<len(body) and body[b] in '.,!?。！？' and a and body[a-1] in ' \t': a-=1
        elif a==0 and b<len(body) and body[b] in ' \t': b+=1
        out=out[:a]+join+out[b:]
    return out.strip('\r\n')


def tidy_saved(body: str, pid: int, source: str = '') -> str:
    """A saved paragraph as the result shows and writes it: ID pieces out (v2.6.11, JSON keys
    v2.7.53), a chapter number back as in the source (v2.7.53). The stored text is unchanged."""
    from .brace_cleanup import clean_extra_braces
    return fix_heading_number(clean_extra_braces(source, strip_result_ids(strip_id_residue(body, pid, source), source), pid), source)


# ---------------------------------------------------------------- 문단 밀림 감지
# A local model given many short lines (one-line dialogue novels) can keep every paragraph
# ID yet put each translation one ID too early or too late from some line on: nothing is
# missing, so the ID and length checks pass while the text sits under the wrong lines. The
# one sign that survives translation in every language is whether a paragraph opens with a
# quotation mark (dialogue) or not (narration). In a shifted stretch every paragraph opens
# like its NEIGHBOUR's source; where the neighbour opens differently from its own source,
# the shift shows as a mismatch. A real translation that moves a speech tag
# ("She said, 'Go.'" -> “가.” 그녀가 말했다.) changes single, scattered paragraphs, and the
# correct paragraphs between them break any such stretch.
OPEN_QUOTES = frozenset('"“„«‹「『‘\'＂〝')
SHIFT_RUN_MIN = 3
# Up to this many paragraphs per local request is the size used since v2.0 (no shift seen).
# Larger requests are the ones checked, and the ones the worker steps back from.
LOCAL_SAFE_PARAGRAPHS = 12


def _opens_with_quote(text: str) -> bool:
    t = str(text or '').lstrip(' \t\r\n\u3000\u00a0')
    return bool(t) and t[0] in OPEN_QUOTES


def dialogue_shift_run(source: str, output: str, ignore_pids=None) -> int:
    """Evidence of a one-line shift: the most mismatches (paragraph opens unlike its own
    source) inside one stretch of consecutive paragraphs that all open like the source
    paragraph one before (or one after) them. 0 when the paragraphs line up;
    SHIFT_RUN_MIN or more means the translations sit one line off."""
    src = parse_tagged_translation(source)
    out = parse_tagged_translation(output)
    skip = set(ignore_pids or ())
    pids = [p for p in src if p not in skip and str(out.get(p, '')).strip() and str(src[p]).strip()]
    if len(pids) < SHIFT_RUN_MIN + 1:
        return 0
    s = [_opens_with_quote(src[p]) for p in pids]
    o = [_opens_with_quote(out[p]) for p in pids]
    best = 0
    for d in (1, -1):
        mism = 0
        for i in range(len(pids)):
            j = i + d
            if 0 <= j < len(pids) and o[i] == s[j]:
                if o[i] != s[i]:
                    mism += 1; best = max(best, mism)
            else:
                mism = 0
    return best


# ---------------------------------------------------------------- length shift (v2.7.52)
# A shift the quotation-mark check above cannot see: the model skips or merges a paragraph
# and fills the remaining IDs with its neighbours' translations (every ID present, quotes
# often alike in dialogue). Found in a real book (zh, Gemma 4 26B): a 13-paragraph request
# lost four paragraphs and a 10-paragraph one repeated a line, both "완료" with no warning.
# What survives: each paragraph's translation is about as long as its own source. Measured
# per chunk against the chunk's own median (so any language, model or style works), a
# translation that sits under the wrong source is far too short or far too long, and a
# shifted stretch makes two or more such paragraphs in a row. A paragraph the model
# translated twice (its own line and the neighbour's) shows as two neighbouring lines that
# say the same thing. On 224 correctly aligned chunks of that book (2,802 paragraphs) the
# rule flagged none; it flagged all three shifted ones.
LENGTH_SHIFT_BAND = 2.0          # ×/÷ the chunk's median length ratio
LENGTH_SHIFT_RUN = 2             # neighbouring paragraphs that are both far off
_LEN_MIN_SOURCE = {'zh': 12, 'ja': 14, 'en': 45}    # shorter source lines are not judged
_HAN_KANA = re.compile(r'[぀-ヿ㐀-鿿豈-﫿]')
_LATIN = re.compile(r'[A-Za-z]')
_HANGUL_SYL = re.compile(r'[가-힣]')


def _source_units(text: str, lang: str) -> int:
    if lang in ('zh', 'ja'):
        return len(_HAN_KANA.findall(text or ''))
    return len(_LATIN.findall(text or ''))


_KO_KEY = re.compile(r'[가-힣0-9A-Za-z]')


def _same_line(a: str, b: str) -> bool:
    """Two Korean lines that say the same thing (one may hold the other). Digits and Latin
    count, so "경험치 100점" and "경험치 500점" (two different system lines) are not the same."""
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if len(short) < 20:
        return False
    probe = short[len(short) // 2 - 6: len(short) // 2 + 6]
    if probe not in long_:
        return False
    from difflib import SequenceMatcher
    m = SequenceMatcher(None, short, long_, autojunk=False).find_longest_match(0, len(short), 0, len(long_))
    return m.size >= 0.9 * len(short)


def _length_far(src: dict, out: dict, pids: list, lang: str):
    """Per paragraph: True far off the chunk's usual length ratio, False in line, None not
    judged; None for the whole chunk when it cannot be judged (v2.7.52 rule, unchanged)."""
    units = [_source_units(src[p], lang) for p in pids]
    hangul = [''.join(_HANGUL_SYL.findall(out[p])) for p in pids]
    floor = _LEN_MIN_SOURCE[lang]
    judged = [i for i, u in enumerate(units) if u >= floor]
    if len(judged) < 3:
        return None
    ratios = sorted(len(hangul[i]) / units[i] for i in judged)
    median = ratios[len(ratios) // 2] if len(ratios) % 2 else (ratios[len(ratios) // 2 - 1] + ratios[len(ratios) // 2]) / 2
    if median <= 0:
        return None
    far = [None] * len(pids)
    for i in judged:
        r = len(hangul[i]) / units[i] / median
        band = LENGTH_SHIFT_BAND if units[i] >= 2 * floor else LENGTH_SHIFT_BAND * 1.4
        far[i] = r < 1 / band or r > band
    for i, u in enumerate(units):
        # A source line of a character or two ("道。" left on its own line) that
        # came back as a whole sentence holds its neighbour's translation.
        if far[i] is None and u <= 3 and len(hangul[i]) >= 20:
            far[i] = True
    return far


def length_shift(source: str, output: str, lang: str, ignore_pids=None) -> tuple[int, int]:
    """(longest run of neighbouring paragraphs whose length is far off, neighbouring lines
    that repeat each other while their sources differ). (0, 0) for a chunk that lines up.
    `source` / `output` are tagged texts (<P000001> …)."""
    lang = lang if lang in _LEN_MIN_SOURCE else 'en'
    src = parse_tagged_translation(source)
    out = parse_tagged_translation(output)
    skip = set(ignore_pids or ())
    pids = [p for p in src if p not in skip and str(out.get(p, '')).strip()]
    if len(pids) < 3:
        return 0, 0
    run = 0
    far = _length_far(src, out, pids, lang)
    if far is not None:
        cur = 0
        for f in far:
            if f is None:
                continue
            cur = cur + 1 if f else 0
            run = max(run, cur)
    # The same Korean twice in one chunk (any two paragraphs, not only neighbours) while
    # their sources differ: one source line lost its translation to the other.
    # A shift repeats one line exactly twice; the same Korean three or more times in one
    # chunk is not this fault (another check's business), so it is not counted here.
    dups = 0
    keys = [''.join(_KO_KEY.findall(out[p])) for p in pids]
    same = {i: [j for j in range(len(pids)) if j != i and _same_line(keys[i], keys[j])] for i in range(len(pids))}
    for i in range(len(pids)):
        if len(same[i]) == 1:
            j = same[i][0]
            if j > i and len(same[j]) == 1 and not _same_source_text(src[pids[i]], src[pids[j]]):
                dups += 1
    return run, dups


# A broken HTML mark in the source ("＆quot；" for ＂) is not text: its letters must not make two
# copies of one line look like two different lines (v2.9.0.2).
_ENTITY = re.compile(r'[&＆](?:quot|amp|nbsp|lt|gt|apos|[lr][sd]quo|hellip|mdash|#[0-9]{1,5})[;；]', re.I)


def _source_key(text: str) -> str:
    text = _ENTITY.sub(' ', text or '')
    return ''.join(re.findall(r'[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaffA-Za-z0-9０-９]', text or ''))


def _same_source_text(a: str, b: str) -> bool:
    a, b = _source_key(a), _source_key(b)
    return bool(a) and bool(b) and _same_source(a, b)


def repeated_across(prev_source: str, prev_output: str, source: str, output: str) -> bool:
    """The last paragraph of one saved chunk and the first of the next say the same thing
    in Korean while their sources differ (a line translated twice across the boundary)."""
    ps, po = parse_tagged_translation(prev_source), parse_tagged_translation(prev_output)
    s, o = parse_tagged_translation(source), parse_tagged_translation(output)
    if not ps or not s:
        return False
    lp, fp = list(ps)[-1], list(s)[0]
    a = ''.join(_KO_KEY.findall(po.get(lp, ''))); b = ''.join(_KO_KEY.findall(o.get(fp, '')))
    if not _same_line(a, b) or _same_source_text(ps[lp], s[fp]):
        return False
    # Exactly twice, as in a shift: a line that also appears elsewhere in either chunk is not it.
    others = [v for k, v in po.items() if k != lp] + [v for k, v in o.items() if k != fp]
    return not any(_same_line(a, ''.join(_KO_KEY.findall(v))) for v in others)


def _same_source(a: str, b: str) -> bool:
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    from difflib import SequenceMatcher
    m = SequenceMatcher(None, short, long_, autojunk=False).find_longest_match(0, len(short), 0, len(long_))
    return m.size >= 0.85 * len(short)


def length_shift_suspect(source: str, output: str, lang: str, ignore_pids=None) -> str:
    """'' when the chunk lines up, else a short reason for the log."""
    run, dups = length_shift(source, output, lang, ignore_pids)
    if dups:
        return f'같은 번역이 두 번 나옴 {dups}곳(원문은 서로 다름)'
    if run >= LENGTH_SHIFT_RUN:
        return f'원문 대비 길이가 크게 다른 문단 {run}개 연속'
    return ''


# ---------------------------------------------------------------- 대사 뒤 서술 · 인물 이름 (v2.7.53)
# What the v2.7.52 checks missed in a real Chinese book (Gemma 4 26B, 2,100 chunks checked
# against the source paragraph by paragraph): the model splits one source paragraph
# 「대사」+서술 into two IDs - the dialogue under its own ID, the narration under the next -
# and every later line sits one ID off until two lines are merged or one is dropped at the
# end of the request. The pieces are about as long as their neighbours, so the length rule
# passes; the quotation-mark rule needs 3 mismatches in a row in a first request of 13+.
# The model also drops the narration after a line of dialogue now and then ("…" 하고 그녀가
# 웃었다 -> only the dialogue). Both leave the same mark: a source paragraph that opens with
# dialogue and goes on with narration comes back as dialogue only. On 2,109 chunks of that
# book every paragraph this flagged was a real drift or a dropped sentence.
# An opening mark with no closing one runs to the end of the paragraph: a long speech goes on
# in the next paragraph (「…  /  「…」) and none of it is narration.
_SRC_QUOTE_SPAN = re.compile(r'「[^」]*(?:」|$)|『[^』]*(?:』|$)|“[^”]*(?:”|$)|"[^"\n]*(?:"|$)|＂[^＂\n]*(?:＂|$)'
                             r'|〝[^〟〃]*(?:[〟〃]|$)|«[^»]*(?:»|$)|„[^“”]*(?:[“”]|$)')
# v2.8.0.1: single quotation marks ('…' / ‘…’) - the usual dialogue (and inner speech) marks
# of British books, also used for thoughts and nested quotes. The same mark is the apostrophe
# (I'm, Bond's, boys', goin'), so it is read mark by mark: a mark between two Latin letters is
# an apostrophe; an opening mark starts a quote (nested ones too: ‘… the tiny ‘cagnotte’ –
# but …’); a closing mark after a letter and before a space closes a nested quote or a quoted
# word (the ‘caisse’ comes …), but it is a possessive (the boys' money, the Muntzes' fire) when a
# closing mark after punctuation follows before the next opening mark (anywhere later after a
# long stretch). A quote left open runs to the end of the paragraph (a speech continued in
# the next paragraph), as with the marks above.
_LATIN_LETTER = re.compile(r"[A-Za-zÀ-ÖØ-öø-ɏ]")
_SQ_OPEN = '‘\''
_SQ_CLOSE = '’\''


def _single_quote_spans(text: str) -> list[tuple[int, int]]:
    t = text or ''
    if '‘' not in t and '’' not in t and "'" not in t:
        return []
    n = len(t)

    def letter(i):
        return 0 <= i < n and bool(_LATIN_LETTER.match(t[i]))

    def closer_kind(i):
        # 0: not a closing mark, 1: clear close, 2: unsure (letter + mark + space: boys' / 'caisse')
        c = t[i]
        if c not in _SQ_CLOSE or i == 0 or t[i - 1].isspace():
            return 0
        if letter(i - 1) and letter(i + 1):
            return 0                                     # I'm, Bond's, don't
        if t[i - 1].isdigit() and letter(i + 1):
            return 0                                     # 007's, 1953's (v2.8.0.2)
        if c == "'" and i + 1 < n and t[i + 1].isdigit():
            return 0
        if letter(i - 1) and (i + 1 >= n or t[i + 1].isspace()):
            return 2
        return 1

    def opener(i):
        c = t[i]
        if c not in _SQ_OPEN:
            return False
        nxt = t[i + 1:].lstrip(' \u00a0')[:1]
        if i + 1 >= n or (t[i + 1].isspace() and nxt not in '"“«„\x01'):
            return False
        if t[i + 1].isdigit() and (t[:i].strip() or re.match(r"\d{2}s\b", t[i+1:], re.I)):
            return False                                 # '90s is a decade abbreviation
        if c == '‘':
            return not ((letter(i - 1) or (i and t[i - 1].isdigit())) and letter(i + 1))
        return i == 0 or t[i - 1].isspace() or t[i - 1] in '([{—–-"“«„「『'

    spans, stack = [], []
    for i in range(n):
        c = t[i]
        if c not in '‘’\'':
            continue
        kind = closer_kind(i)
        if stack and kind:
            if kind == 2 and len(stack) == 1:
                # unsure at the outer level: a possessive (the boys' money) when a clear close
                # follows before the next opening mark, or anywhere later after a long stretch
                # (a speech, not a quoted word: the Muntzes' fire)
                long_ = i - stack[0] > 40
                skip = False
                for j in range(i + 1, n):
                    if not long_ and t[j] == '‘' and opener(j):
                        break
                    if closer_kind(j) == 1:
                        skip = True; break
                if skip:
                    continue
            start = stack.pop()
            if not stack:
                spans.append((start, i + 1))
            continue
        if opener(i):
            stack.append(i)
    if stack:
        spans.append((stack[0], n))
    return spans


def _flat_nested_quotes(text: str) -> str:
    """“现在“驻颜丹”在你手里” (v2.9.0.2): the same marks used again inside a line of dialogue.
    The inner pair is dropped so the dialogue ends at its own closing mark. Only when every
    mark of that kind pairs up; a paragraph with a missing mark is judged as before."""
    for op, cl in ('“”', '「」', '『』'):
        if text.count(op) < 2:
            continue
        depth, nested, out = 0, False, []
        for ch in text:
            if ch == op:
                depth += 1
                if depth > 1:
                    nested = True
                    continue
            elif ch == cl:
                depth -= 1
                if depth < 0:
                    break
                if depth > 0:
                    continue
            out.append(ch)
        if nested and depth == 0:
            text = ''.join(out)
    return text


def _without_quotes(text: str) -> str:
    t = _SRC_QUOTE_SPAN.sub('\x01', _flat_nested_quotes(text or ''))     # a mark for a removed “…” (‘ “Merde”, … opens)
    spans = _single_quote_spans(t)
    out, last = [], 0
    for a, b in spans:
        out.append(t[last:a]); out.append(' '); last = b
    out.append(t[last:])
    return ''.join(out).replace('\x01', ' ')
_KO_QUOTE_SPAN = re.compile(r'"[^"\n]*"|“[^”]*”|\'[^\'\n]*\'|‘[^’]*’|「[^」]*」|『[^』]*』')
NARRATION_MIN = {'zh': 12, 'ja': 14, 'en': 40}    # source units outside the dialogue
NAME_SHIFT_RUN = 3                                 # paragraphs in a row whose names point to a neighbour
STRUCTURE_FIX_MAX = 40                             # paragraphs re-translated one by one per chunk (a whole chunk at most)


def source_narration(text: str, lang: str) -> int:
    """Source letters outside the dialogue (CJK characters / kana, or Latin letters)."""
    return _source_units(_without_quotes(text), lang if lang in _LEN_MIN_SOURCE else 'en')


def korean_narration(text: str) -> int:
    """Hangul outside the quotation marks of a Korean paragraph."""
    return len(_HANGUL_SYL.findall(_KO_QUOTE_SPAN.sub(' ', text or '')))


def narration_dropped(src_para: str, out_para: str, lang: str) -> bool:
    """The source opens with dialogue and goes on with narration; the Korean is the
    dialogue only (the narration went to the next paragraph, or was left out)."""
    lang = lang if lang in NARRATION_MIN else 'en'
    if not _opens_with_quote(src_para) or not _HANGUL_SYL.search(out_para or ''):
        return False
    if source_narration(src_para, lang) < NARRATION_MIN[lang]:
        return False
    return korean_narration(out_para) <= 2


COLLAPSE_MIN = {'zh': 30, 'ja': 35, 'en': 120}    # source units of a paragraph that cannot come back as a word or two
_KO_QUOTE_CHARS = re.compile('["\u201c\u201d\u300c\u300d\u300e\u300f\'\u2018\u2019]')
_SOUND_ONLY = re.compile(r'[\s\W_]+')


def narration_collapsed(src_para: str, out_para: str, lang: str) -> bool:
    """v2.7.54: a long source paragraph came back as a word or two (\"음.\") - its own
    sentences went to a neighbour or were left out."""
    lang = lang if lang in COLLAPSE_MIN else 'en'
    return (_source_units(src_para, lang) >= COLLAPSE_MIN[lang]
            and len(_HANGUL_SYL.findall(out_para or '')) <= 3)


def speech_lost(src_para: str, out_para: str) -> bool:
    """v2.7.54: the source opens with dialogue but the Korean has no quotation mark at all
    (the line of dialogue was dropped and only narration is left). A sound effect alone in
    the quotes (「啪！」 -> 짝!) is often written without quotation marks, so it does not count.
    One such paragraph alone is not acted on (mixed_up_run needs a second sign near it)."""
    if not _opens_with_quote(src_para) or len(_HANGUL_SYL.findall(out_para or '')) < 4:
        return False
    if _KO_QUOTE_CHARS.search(out_para or ''):
        return False
    # A speech that goes on over several paragraphs is often written without quotation marks
    # in Korean: only a paragraph with narration of its own beside the dialogue counts.
    if source_narration(src_para, 'zh' if _HAN_KANA.search(src_para or '') else 'en') < 4:
        return False
    spans = _SRC_QUOTE_SPAN.findall(src_para or '')
    words = [_SOUND_ONLY.sub('', sp) for sp in spans]
    if spans and all(len(w) <= 2 for w in words) and any(m in ''.join(spans) for m in '！!'):
        return False
    return True


def heading_lost(src_para: str, out_para: str) -> bool:
    """v2.7.6: the source paragraph is a chapter heading (第0619章 …, Chapter 3) but the Korean
    is not a heading - a short heading paragraph was skipped and a neighbour's sentences took
    its place. A heading keeps a number or 장/회/화 near its start and stays short."""
    if not _SRC_HEADING_NUM.match(src_para or ''):
        return False
    t = (out_para or '').strip()
    if not t:
        return False
    head = t[:15]
    looks = len(t) <= 80 and (bool(_NUMBER.search(head)) or bool(re.search(r'[장회화편권부막]', head)))
    return not looks


def mixed_up_run(src: dict, out: dict, pids: list, lang: str, dropped=()) -> list[int]:
    """v2.7.54: paragraphs swapped or lost inside a short stretch, which neither the drift
    nor the name check sees: a paragraph shrunk to a word or two, or two signs within two
    paragraphs of each other (a dialogue line gone, narration dropped). The stretch with
    one paragraph on each side (two around a shrunk one) is returned, to be translated
    again one by one."""
    marks = {}
    dropped = set(dropped or ())
    # A model (or a style) that writes no quotation marks at all says nothing by leaving
    # them out: a lost line of dialogue counts only where the chunk's other dialogue kept them.
    quoted = [p for p in pids if _opens_with_quote(src[p])]
    kept_marks = sum(1 for p in quoted if _KO_QUOTE_CHARS.search(out[p] or ''))
    marks_used = kept_marks >= 2 and kept_marks * 2 >= len(quoted)
    for i, p in enumerate(pids):
        if narration_collapsed(src[p], out[p], lang) or heading_lost(src[p], out[p]):
            marks[i] = 'c'
        elif marks_used and speech_lost(src[p], out[p]):
            marks[i] = 's'
        elif p in dropped:
            marks[i] = 'd'
    keys = sorted(marks)
    groups, cur = [], []
    for k in keys:
        if cur and k - cur[-1] > 2:
            groups.append(cur); cur = []
        cur.append(k)
    if cur:
        groups.append(cur)
    hit = set()
    for g in groups:
        kinds = [marks[k] for k in g]
        if 'c' in kinds or (len(g) >= 2 and 's' in kinds):
            pad = 2 if 'c' in kinds else 1     # a shrunk paragraph: its sentences sit up to two lines away
            hit.update(range(max(0, g[0] - pad), min(len(pids), g[-1] + pad + 1)))
    return [pids[i] for i in sorted(hit)]


def _usable(src: dict, out: dict, ignore_pids=None) -> list:
    skip = set(ignore_pids or ())
    return [p for p in src if p not in skip and _HANGUL_SYL.search(str(out.get(p, '') or ''))
            and str(src[p]).strip()]


def narration_drift(src: dict, out: dict, pids: list, lang: str) -> list[list[int]]:
    """Stretches that sit one ID off after a split paragraph: paragraph A came back as its
    dialogue only, and the next paragraph, whose source opens with dialogue, opens with
    narration (A's). Once a request drifts, every later line of it may hold its neighbour's
    sentences and there is no reliable sign where it stops, so the stretch runs from A to the
    end of the chunk (a real drift is rare; translating those paragraphs again one by one is
    always safe)."""
    for i in range(len(pids) - 1):
        a, b = pids[i], pids[i + 1]
        if not narration_dropped(src[a], out[a], lang):
            continue
        if _opens_with_quote(src[b]) and not _opens_with_quote(out[b]):
            return [list(pids[i:])]
        # The next source line may be narration too: then the lines after it tell. Where two
        # neighbouring source lines open differently, a drifted Korean line opens like the one
        # before its own source.
        off = on = 0
        for k in range(i + 2, len(pids)):
            p, q = pids[k - 1], pids[k]
            sp, sq, oq = _opens_with_quote(src[p]), _opens_with_quote(src[q]), _opens_with_quote(out[q])
            if sp == sq:
                continue
            if oq == sp:
                off += 1
            else:
                on += 1
        if off > on:
            return [list(pids[i:])]
    return []


def _name_keys(terms) -> list[tuple[str, str]]:
    keys = []
    for k, v in (terms or {}).items():
        k = str(k or '').strip(); v = str(v or '').strip()
        if len(k) < 2 or not v or len(_HANGUL_SYL.findall(v)) < 2:
            continue
        keys.append((k, v))
    return sorted(keys, key=lambda kv: len(kv[0]), reverse=True)


def _names_in(text: str, keys) -> set:
    found = set()
    t = text or ''
    for k, v in keys:
        if re.fullmatch(r"[A-Za-z][A-Za-z' .\-]*", k):
            if re.search(r'(?<![A-Za-z])' + re.escape(k) + r'(?![A-Za-z])', t):
                found.add(v); t = t.replace(k, ' ')
        elif k in t:
            found.add(v); t = t.replace(k, '\0')
    return found


def name_shift_run(src: dict, out: dict, pids: list, terms) -> list[int]:
    """The longest stretch (3+ paragraphs) whose Korean names a character of the
    neighbouring source paragraph (one side, the same side all along) and misses one of its
    own: the translations sit one ID off. [] when there is none or no glossary."""
    if not terms or len(pids) < NAME_SHIFT_RUN:
        return []
    joined = '\n'.join(src[p] for p in pids)
    keys = [kv for kv in _name_keys(terms) if kv[0] in joined]      # only names this chunk has
    if not keys:
        return []
    names = [_names_in(src[p], keys) for p in pids]
    best = []
    for d in (1, -1):
        cur = []
        for i, p in enumerate(pids):
            j = i + d
            hit = False
            if 0 <= j < len(pids):
                ko = out[p]
                foreign = any(n in ko for n in names[j] - names[i])
                own_missing = any(n not in ko for n in names[i] - names[j])
                hit = foreign and own_missing
            cur = cur + [p] if hit else []
            if len(cur) > len(best):
                best = list(cur)
    if len(best) < NAME_SHIFT_RUN:
        return []
    return list(pids[pids.index(best[0]):])       # one place off from here on (see narration_drift)


def structure_issues(source: str, output: str, lang: str, terms=None, ignore_pids=None) -> dict:
    """{'drift': [[pid…]…], 'names': [pid…], 'dropped': [pid…]} for one tagged chunk."""
    src = parse_tagged_translation(source)
    out = parse_tagged_translation(output)
    pids = _usable(src, out, ignore_pids)
    if len(pids) < 2:
        return {'drift': [], 'names': [], 'dropped': [], 'mixed': []}
    drift = narration_drift(src, out, pids, lang)
    in_drift = {p for run in drift for p in run}
    dropped = [p for p in pids if p not in in_drift and narration_dropped(src[p], out[p], lang)]
    rest = [p for p in pids if p not in in_drift]
    mixed = mixed_up_run(src, out, rest, lang, dropped) if rest else []
    return {'drift': drift, 'names': name_shift_run(src, out, pids, terms), 'dropped': dropped, 'mixed': mixed}


def structure_shift_suspect(source: str, output: str, lang: str, terms=None, ignore_pids=None,
                            include_dropped: bool = True) -> str:
    """'' when the chunk's paragraphs keep their own sentences, else a reason for the log.
    `include_dropped=False`: only translations sitting in a neighbour's place (a request is
    then asked again in parts); a single dropped sentence is fixed paragraph by paragraph."""
    found = structure_issues(source, output, lang, terms, ignore_pids)
    if found['drift']:
        return f'대사 뒤 서술이 다음 문단으로 밀림 (P{found["drift"][0][0]:06d}부터)'
    if found['names']:
        return f'인물 이름이 이웃 문단 원문과 맞는 문단 3개 이상 연속 (P{found["names"][0]:06d}부터)'
    if include_dropped and found['dropped']:
        return f'대사 뒤 서술이 빠진 문단 {len(found["dropped"])}개'
    if include_dropped and found.get('mixed'):
        return f'대사가 빠지거나 문단이 뒤섞인 곳 (P{found["mixed"][0]:06d} 부근)'
    return ''


# ---------------------------------------------------------------- 초안 · 고친 문장 · 혼잣말 (v2.9.0.2)
# A model now and then writes its draft, a note about it and the corrected sentence into one
# paragraph. The shape of the note changes every time, so what is looked for is what such an
# answer always has: the same Korean twice where the source says it once. Two more signs are
# certain by themselves: a paragraph number inside the prose, and a bracketed remark about
# translating where the source has no bracket at all.
_ID_IN_PROSE = re.compile(r'(?<![A-Za-z0-9])P[0-9]{6}(?![0-9])')
_REMARK = re.compile(r'[(（\[［]([^()（）\[\]［］]{10,400})[)）\]］]')
_REMARK_WORDS = re.compile(r'번역(?:문|하|했|함|투|을|은|의)|직역|의역|윤문|원문|존댓말|반말로|말투|어투|문맥상|수정(?:하|했|함|합)|다듬')


def _repeats(key: str, n: int) -> float:
    """How much of the end of `key` already stood in its beginning (0..1), by runs of n letters."""
    cut = len(key) * 45 // 100
    head = {key[i:i + n] for i in range(cut - n + 1)}
    tail = [key[i:i + n] for i in range(len(key) - cut, len(key) - n + 1)]
    return sum(1 for x in tail if x in head) / len(tail) if head and tail else 0.0


def draft_left_in(src_para: str, out_para: str, pid: int = 0) -> str:
    """'' or why the Korean holds the model's own draft or remark beside the translation."""
    src = src_para or ''; out = tidy_saved(out_para or '', pid, src)
    m = _ID_IN_PROSE.search(out)
    if m and not _ID_IN_PROSE.search(src):
        return '문단 번호가 든 설명'
    if not re.search(r'[(（\[［【]', src):
        for r in _REMARK.finditer(out):
            if len(set(_REMARK_WORDS.findall(r.group(1)))) >= 2:
                return '번역에 대한 설명'
    ko = ''.join(_HANGUL_SYL.findall(out))
    if len(ko) >= 40 and _repeats(ko, 4) >= 0.5:
        key = _source_key(src)
        if len(key) >= 8 and _repeats(key, 2 if _HAN_KANA.search(src) else 5) < 0.25:
            return '같은 문장이 두 번'
    return ''


def draft_pids(source: str, output: str, ignore_pids=None) -> list[int]:
    src = parse_tagged_translation(source); out = parse_tagged_translation(output)
    skip = set(ignore_pids or ())
    return [p for p in src if p not in skip and out.get(p) and draft_left_in(src[p], out[p], p)]


def small_residue(src_para: str, out_para: str, issues, leftover, fragments) -> bool:
    """v2.9.0.2: what is left is a character or two a reader passes over (as decided for the
    result file since v2.7.9.9); no one has to look the paragraph up. Missing, untranslated or
    remark-holding paragraphs are never small."""
    return (set(issues) <= {'한자·가나 잔존', '영문 조각', '미번역 효과음'}
            and len(leftover) <= 3 and len(fragments) <= 2)


def same_places(old: dict, new: dict, pids) -> bool:
    """v2.9.0.2: every paragraph in `pids`, translated again alone (so it cannot have moved),
    says what the saved one says and none of its neighbours do: the saved chunk is in place."""
    from difflib import SequenceMatcher
    order = list(old); key = lambda t: ''.join(_HANGUL_SYL.findall(t or ''))[:400]
    like = lambda a, b: SequenceMatcher(None, a, b, autojunk=False).ratio() if a and b else 0.0
    seen = 0
    for p in pids:
        a, b = key(old.get(p)), key(new.get(p))
        if len(b) < 6:
            if len(a) > 3 * max(2, len(b)):
                return False
            continue
        own = like(a, b)
        if own < 0.4 or not (0.6 * len(b) <= len(a) <= 1.7 * len(b)):
            return False
        i = order.index(p)
        if any(like(key(old.get(q)), b) >= own for q in order[max(0, i - 3):i] + order[i + 1:i + 4]):
            return False
        seen += 1
    return seen > 0


def structure_targets(source: str, output: str, lang: str, terms=None, ignore_pids=None) -> tuple[list[int], str]:
    """Paragraphs of a finished chunk to translate again one by one (each alone, so it cannot
    land in another's place), with a reason for the log: drifted stretches, a stretch whose
    names point to a neighbour, dropped narration, and - when the chunk fails the v2.7.52
    length rule - the paragraphs far off in length or translated twice."""
    found = structure_issues(source, output, lang, terms, ignore_pids)
    pids, why = [], []
    if found['drift']:
        pids += [p for run in found['drift'] for p in run]; why.append(f'서술 밀림 P{found["drift"][0][0]:06d}부터')
    if found['names']:
        pids += found['names']; why.append('이름 어긋남')
    if found['dropped']:
        pids += found['dropped']; why.append(f'서술 빠짐 {len(found["dropped"])}곳')
    if found.get('mixed'):
        pids += found['mixed']; why.append(f'대사 빠짐·뒤섞임 P{found["mixed"][0]:06d} 부근')
    lang_l = lang if lang in _LEN_MIN_SOURCE else 'en'
    src = parse_tagged_translation(source); out = parse_tagged_translation(output)
    usable = [p for p in src if p not in set(ignore_pids or ()) and str(out.get(p, '')).strip()]
    if len(usable) >= 3 and length_shift_suspect(source, output, lang_l, ignore_pids):
        far = _length_far(src, out, usable, lang_l) or []
        cur = []
        runs = []
        for p, f in zip(usable, far):
            if f is None:
                continue
            cur = cur + [p] if f else []
            if len(cur) >= LENGTH_SHIFT_RUN:
                runs.append(list(cur))
        long_pids = sorted({p for r in runs for p in r})
        keys = {p: ''.join(_KO_KEY.findall(out[p])) for p in usable}
        twice = [p for p in usable for q in usable if p != q and _same_line(keys[p], keys[q])
                 and not _same_source_text(src[p], src[q])]
        extra = [p for p in long_pids + twice if p not in pids]
        if extra:
            pids += extra; why.append('길이 어긋남')
    seen = set(); ordered = []
    for p in sorted(pids):
        if p not in seen and _HANGUL_SYL.search(str(out.get(p, '') or '')):
            seen.add(p); ordered.append(p)
    return ordered, ' · '.join(why)
