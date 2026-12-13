"""Bounded, backward-compatible source-call references in the existing five
speech-table columns. No schema change and no unscoped automatic address.
Older builds read the first source tag and ignore the optional additional
tags. Long notes are never truncated to squeeze in an automatic reference.
"""
from __future__ import annotations
import re
from collections import defaultdict

_TAG='원문호칭:'
_ALT='추가호칭:'
_SEP=' · '
_MAX_NOTE=40

def _valid(source, address):
    return bool(re.fullmatch(r'[一-龥]{1,16}',str(source or '')) and
                re.fullmatch(r'[가-힣 ]{1,12}',str(address or '')))

def source_calls(note,address):
    """Return only valid, non-conflicting original → Korean pairs.
    A missing primary address (user cleared it) disables all automatic tags.
    """
    parts=str(note or '').split(_SEP)
    if not parts[0].startswith(_TAG): return []
    source=parts[0][len(_TAG):]
    if not _valid(source,address): return []
    candidates=defaultdict(set)
    candidates[source].add(address)
    for part in parts[1:]:
        if not part.startswith(_ALT) or '=' not in part: continue
        o,a=part[len(_ALT):].split('=',1)
        if _valid(o,a): candidates[o].add(a)
    # A conflict in the primary cannot erase the user's visible address.
    # The extra tag for the same source is ignored.
    return [(source,address)]+[(o,next(iter(v))) for o,v in candidates.items()
                              if o!=source and len(v)==1]

def attach_calls(row, proposals):
    """Only unambiguous validated candidates. Preserve all existing fields
    except an empty address and source metadata, and never overwrite a
    previously populated (including untagged manual) address.
    """
    r=dict(row); note=str(r.get('note') or ''); address=str(r.get('address') or '')
    valid=defaultdict(set)
    for o,a in proposals:
        if _valid(o,a): valid[o].add(a)
    calls={o:next(iter(v)) for o,v in valid.items() if len(v)==1}
    if not calls: return r
    if address:
        current=source_calls(note,address)
        if not current: return r
    else:
        # A cleared tagged address is a manual choice, not an empty auto slot.
        if note.startswith(_TAG): return r
        current=[]
        for o,a in calls.items():
            primary=_TAG+o+(_SEP+note if note else '')
            if len(primary)>_MAX_NOTE: continue
            r['address']=address=a; r['note']=note=primary
            current=[(o,a)]
            break
        if not current: return r
    existing=dict(current)
    for o,a in calls.items():
        if o in existing: continue
        extra=_SEP+_ALT+o+'='+a
        if len(note)+len(extra)>_MAX_NOTE: continue
        note+=extra; existing[o]=a
    r['note']=note
    return r
