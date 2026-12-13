"""Source-aware result formatting; no model call or semantic rewrite."""
from __future__ import annotations

import re

_BRACES = frozenset('{}｛｝')
_KOREAN = re.compile(r'[가-힣]')
_PAIR = re.compile(r'\{([^{}\r\n]*)\}|｛([^｛｝\r\n]*)｝')
_ID = re.compile(r'[{\uff5b][ \t]*P([0-9]{6})[ \t]*[}\uff5d]')
# Protect code, math, variables, escapes, and markup.
_SYNTAX = re.compile(r'\\[{}｛｝]|\\[A-Za-z]+|\x60|https?://|www\.|\$\s*[{｛]|[=<>+*/^|;]|[{}\uff5b\uff5d]\s*[0-9]+\s*[{}\uff5b\uff5d]|[{｛]\s*["\x27][^"\x27\r\n]+["\x27]\s*[:：]')
_ALT = re.compile(r'^(?:혹은|또는|다른\s*번역(?:안)?|대체\s*번역(?:안)?)(?:\s*[:：]\s*|\s+)')
_NOTE = re.compile(r'^(?:번역자|역자|모델|편집자)\s*(?:메모|설명|주석|주)\s*[:：]')
_MAPPING = re.compile(r'^\s*[\w.]+\s*[:：=]')


def _plain_korean(body: str) -> bool:
    return bool(_KOREAN.search(body)) and not _SYNTAX.search(body)


def clean_extra_braces(source: str, body: str, pid: int | None = None) -> str:
    """Format a translated/edited paragraph only with an available source.

    Preserve source braces, syntax and uncertain content. A near paragraph
    ID is protocol residue; an exactly repeated alternative is redundant.
    Korean prose inside accidental braces remains intact. Different alternatives
    or explicit notes remain parenthetical, rather than silently discarded.
    """
    if not body or not source or not any(c in body for c in _BRACES):
        return body
    if any(c in source for c in _BRACES) or _SYNTAX.search(body):
        return body
    if pid is not None:
        def remove_id(m):
            if abs(int(m.group(1))-pid)>3 or m.group(0) in source:
                return m.group(0)
            a,b=m.span()
            left=body[a-1:a] if a else ''
            right=body[b:b+1]
            return ' ' if left and right and left.isalnum() and right.isalnum() else ''
        candidate=_ID.sub(remove_id,body)
        if candidate.strip():
            body=candidate
    if not any(c in body for c in _BRACES) or not _plain_korean(body):
        return body
    matches=list(_PAIR.finditer(body))
    for m in matches:
        inside=m.group(1) if m.group(1) is not None else m.group(2)
        if not _plain_korean(inside):
            return body
        if _MAPPING.match(inside) and not (_NOTE.match(inside.strip()) or _ALT.match(inside.strip())):
            return body
    masked=_PAIR.sub('',body)
    if matches and any(c in masked for c in _BRACES):
        # Mixed unmatched or nested structures need human judgment.
        return body
    if not matches:
        # A lone unmatched marker in ordinary Korean prose is a stray glyph.
        if sum(c in _BRACES for c in body)==1:
            return ''.join(c for c in body if c not in _BRACES)
        return body
    def unwrap(m):
        inside=m.group(1) if m.group(1) is not None else m.group(2)
        content=inside.strip()
        alt=_ALT.match(content)
        if alt:
            phrase=content[alt.end():].strip()
            prior=body[:m.start()].rstrip()
            # Only exact repetition, not inferred equivalence.
            if len(phrase)>=6 and prior.endswith(phrase) and (
                len(prior)==len(phrase) or prior[-len(phrase)-1] in ' \t\n.?!…“”"'):
                return ''
            return '('+inside+')'
        if _NOTE.match(content):
            return '('+inside+')'
        return inside
    return _PAIR.sub(unwrap,body)
