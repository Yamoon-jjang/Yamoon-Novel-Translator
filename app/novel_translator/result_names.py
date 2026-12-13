"""Canonical names for automatic translation results (legacy and numbered)."""
from __future__ import annotations

import re
from pathlib import Path

_RESULT = re.compile(
    r'^(?P<family>(?P<stem>.+)\.ko(?P<number> \([1-9][0-9]*\))?)'
    r'(?P<state>\.partial|\.failed)?(?P<refined>(?:\.refined)*)'
    r'\.(?P<ext>txt|pdf|epub)$', re.I)


def result_name(path):
    return _RESULT.fullmatch(Path(path).name)


def translation_family(path) -> str | None:
    m = result_name(path)
    if m and m['ext'].lower() == 'txt' and not m['refined']:
        return m['family']
    return None


def translation_state(path) -> str | None:
    m = result_name(path)
    if m and m['ext'].lower() == 'txt' and not m['refined']:
        return (m['state'] or '').lower()
    return None


def translation_sibling(path, state: str) -> Path | None:
    path = Path(path)
    m = result_name(path)
    if translation_family(path) is None or state not in ('', '.partial', '.failed'):
        return None
    # Preserve the historical lower-case suffix even for .KO.TXT inputs.
    return path.with_name(m['stem'] + '.ko' + (m['number'] or '') + state + '.txt')


def numbered_family(stem: str, number: int) -> str:
    return stem + '.ko' + (f' ({number})' if number else '')
