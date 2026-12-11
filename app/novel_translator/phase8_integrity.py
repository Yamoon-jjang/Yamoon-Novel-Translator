"""Conservative translation-integrity checks; no analysis-table changes or model calls."""
from __future__ import annotations
import re
import unicodedata
from .validation import (leftover_needs_fix, leftover_script, stray_latin,
                         meta_leak, untranslated_residue, narration_dropped,
                         speech_lost, narration_collapsed)
from .protected_literals import stale_bracket_prose

_HAN = re.compile(r'[\u3400-\u9fff\uf900-\ufaff]')
_KO = re.compile(r'[가-힣]')
_LATIN = re.compile(r'(?<![A-Za-z0-9_.])[A-Za-z][A-Za-z_]{1,39}(?![A-Za-z0-9_])')
_CAP = re.compile(r'(?<![A-Za-z0-9_.])[A-Z][a-z]{3,19}(?![A-Za-z0-9_])')
_NOTE = re.compile(r'(?<=[。！？」』”）)])\s*(?:[（(]\s*)?(?:作者\s*)?[注註]\s*[:：]\s*')
_KO_NOTE = re.compile(r'(?:^|[\s("“”「」『』.。!?])(?:작가(?:의)?\s*(?:주석|설명|주)|역주|편집자\s*주|주석|참고|주|註|注)\s*[:：]')
_CLOSE_QUOTE = re.compile(r'["”」』’]\s*[.。!?…]*\s*$')


def explicit_missing_note(src: str, ko: str, lang: str) -> str:
    """Only a substantial explicit author-note suffix after dialogue; no semantic guesses.

    A translation ending in the dialogue's closing quote has no following narration.
    Do not flag unmarked notes already translated as ordinary trailing Korean prose.
    """
    if lang != 'zh' or not src or not ko or not _CLOSE_QUOTE.search(ko) or _KO_NOTE.search(ko):
        return ''
    matches=list(_NOTE.finditer(src))
    if len(matches)!=1:
        return ''
    m=matches[0]; prefix=src[:m.start()].rstrip(); note=src[m.end():].strip()
    if not re.search(r'[」』”][。！？]?\s*$',prefix) or len(_HAN.findall(note))<16:
        return ''
    # If the old output already includes prose after a quote and ends with another quote,
    # a quoted phrase in the note could mimic the suffix. Require comparable dialogue counts.
    if len(re.findall(r'[「『“]',prefix)) != len(re.findall(r'[「『“]',src)):
        return ''
    ascii_quotes=ko.count(chr(34))
    ko_quotes=ascii_quotes//2+len(re.findall(r'[“「『]',ko))
    if ascii_quotes%2 or ko_quotes!=len(re.findall(r'[「『“]',prefix)):
        return ''
    return note


def note_output(ko: str) -> str:
    ko=(ko or '').strip()
    return ko if _KO_NOTE.search(ko) else '주: '+ko


def latin_fragments(src: str, ko: str, lang: str, allowed: str='') -> list[str]:
    """Original fragment guard plus standalone title-case contamination for CJK prose.

    Only when source has no Latin, output has Hangul, no URL, and no glossary match.
    Never silently delete suspected foreign names; a guarded repair may keep the old text.
    """
    found=list(stray_latin(src,ko,lang,allowed))
    if lang not in ('zh','ja') or not _KO.search(ko or '') or _LATIN.search(src or ''):
        return found
    if re.search(r'https?:|www\.|@|\.(?:com|net|org)\b',ko,re.I):
        return found
    norm=lambda t:unicodedata.normalize('NFKC',t or '').casefold()
    glossary=set(re.findall(r'[a-z][a-z_]{1,39}',norm(allowed)))
    for m in _CAP.finditer(ko):
        word=m.group(0)
        if word.casefold() in glossary or word in found:
            continue
        # Narrowly select a single capitalized word next to Korean prose, not an English phrase.
        before=ko[max(0,m.start()-12):m.start()]; after=ko[m.end():m.end()+12]
        if (_KO.search(before) or _KO.search(after)) and not re.search(r'[A-Za-z]\s*$',before) and not re.match(r'\s*[A-Za-z]',after):
            found.append(word)
    return found


def residue_count(src: str, ko: str, lang: str, allowed: str='') -> int:
    return len(leftover_script(ko,allowed))+len(latin_fragments(src,ko,lang,allowed))


def paragraph_issues(src: str, ko: str, lang: str, allowed: str='') -> tuple[str,...]:
    if not (ko or '').strip():
        return ('문단 누락',)
    bad=[]
    if meta_leak(src,ko): bad.append('모델 설명 혼입')
    unchanged_cjk=(lang in ('zh','ja') and bool(re.search(r'[\u3400-\u9fff\u3040-\u30ff]',ko)) and not _KO.search(ko)
                   and re.sub(r'\s+','',src or '')==re.sub(r'\s+','',ko) and ko.strip() not in set((allowed or '').splitlines()))
    if unchanged_cjk or untranslated_residue(src,ko,lang): bad.append('원문 잔존')
    if leftover_needs_fix(ko,allowed): bad.append('한자·가나 잔존')
    if latin_fragments(src,ko,lang,allowed): bad.append('영문 조각')
    if stale_bracket_prose(src,ko): bad.append('미번역 효과음')
    if explicit_missing_note(src,ko,lang): bad.append('명시적 작가 주석 누락')
    return tuple(bad)


def local_repair_better(src: str, old: str, new: str, lang: str, allowed: str='') -> bool:
    """Accept a character repair only if the defect decreases and surrounding Korean survives.

    Cheap prefix/suffix bound first, limited edit-distance work only for actual repair responses.
    """
    if not new or old==new or not _KO.search(new): return False
    if residue_count(src,new,lang,allowed)>=residue_count(src,old,lang,allowed): return False
    old_issues=set(paragraph_issues(src,old,lang,allowed)); new_issues=set(paragraph_issues(src,new,lang,allowed))
    if new_issues-old_issues: return False
    if len(_KO.findall(new))<.85*len(_KO.findall(old)): return False
    if narration_dropped(src,new,lang) and not narration_dropped(src,old,lang): return False
    if narration_collapsed(src,new,lang) and not narration_collapsed(src,old,lang): return False
    if speech_lost(src,new) and not speech_lost(src,old): return False
    if len(old)>12000 or len(new)>12000: return False  # long paragraph goes through established full retry
    # Exact matching outside local edits; never accept a wholesale rewritten paragraph as a small fix.
    from difflib import SequenceMatcher
    return SequenceMatcher(None,old,new,autojunk=False).ratio()>=.84


def full_retry_better(src: str, old: str, new: str, lang: str, allowed: str='') -> bool:
    """On retry of a saved Korean paragraph, never trade one known defect for a new one."""
    if not new or not _KO.search(new): return False
    old_issues=set(paragraph_issues(src,old,lang,allowed)); new_issues=set(paragraph_issues(src,new,lang,allowed))
    if not old_issues: return False
    if new_issues-old_issues: return False
    if not new_issues < old_issues and residue_count(src,new,lang,allowed)>=residue_count(src,old,lang,allowed): return False
    if len(_KO.findall(old))>=20 and len(_KO.findall(new))<.75*len(_KO.findall(old)): return False
    if narration_dropped(src,new,lang) and not narration_dropped(src,old,lang): return False
    if narration_collapsed(src,new,lang) and not narration_collapsed(src,old,lang): return False
    if speech_lost(src,new) and not speech_lost(src,old): return False
    return True
