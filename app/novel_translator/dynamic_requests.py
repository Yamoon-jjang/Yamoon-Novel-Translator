"""Conservative, request-only lookahead. Never alter persisted chunk boundaries."""
from __future__ import annotations
import re
from .chunking import Chunk, estimate_tokens
from .front_matter import is_heading

_HEADING = re.compile(r'^\s*(?:第[零〇一二三四五六七八九十百千万萬兩两0-9０-９]+[章节節回卷部]|(?:chapter|part|volume)\s+\d+|제\s*\d+\s*[장화회])', re.I)


def _heading(text):
    # Never weaken the existing guard; also honor the result heading recognizer.
    return bool(_HEADING.match(text)) or is_heading(text)


def make_work(index, paras, lang):
    paras=list(paras)
    return Chunk(index, paras, sum(estimate_tokens(p.text,lang) for p in paras),
                 sum(len(p.text) for p in paras))


def count_groups(n, cap):
    return (n+cap-1)//cap


def plan_prefix(current, following, cap, lang, max_tokens):
    """Borrow only enough of the next chunk to remove >=1 ordinary request.

    Both chunks must already require a split. No change to the current cap,
    character/estimated-token budgets, order or chapter boundaries. The
    caller checks pending status, engine availability and persists the prefix.
    Return (combined work, prefix length, current groups, next groups before,
    next groups after), or None. The worker's existing balanced splitting
    and recovery checks still run on the combined work.
    """
    if not 20 <= cap <= 30:
        return None
    a,b=list(current.paragraphs),list(following.paragraphs)
    if len(a)<=cap or len(b)<=cap or len(a)>3*cap or len(b)>3*cap:
        return None
    if following.index != current.index+1:
        return None
    rows=a+b
    # Gaps inside either original chunk are normal: non-translatable rows are
    # restored by the render plan. Still reject repeated/reversed IDs anywhere.
    if any(not p.translatable for p in rows) or any(q.pid<=p.pid for p,q in zip(rows,rows[1:])):
        return None
    # Never borrow across the original boundary if a preserved row lies there.
    if b[0].pid!=a[-1].pid+1 or _heading(b[0].text):
        return None
    ga,gb=count_groups(len(a),cap),count_groups(len(b),cap)
    slack=ga*cap-len(a)
    if slack<=0:
        return None
    # Preserve the previous maximum source size of either logical chunk;
    # token budget is additionally limited by the active worker setting.
    chars=max(sum(len(p.text) for p in a),sum(len(p.text) for p in b))
    tokens=min(max_tokens,max(sum(estimate_tokens(p.text,lang) for p in a),
                              sum(estimate_tokens(p.text,lang) for p in b)))
    for n in range(1,min(slack,len(b)-1)+1):
        if _heading(b[n-1].text) or (n>1 and b[n-1].pid!=b[n-2].pid+1):
            break
        after=count_groups(len(b)-n,cap)
        if after>=gb:
            continue
        work=make_work(current.index,a+b[:n],lang)
        if work.estimated_tokens>max_tokens:
            continue  # do not trigger the existing token-first split
        base,extra=divmod(len(work.paragraphs),ga)
        pos=0
        for j in range(ga):
            size=base+(j<extra)
            part=make_work(current.index,work.paragraphs[pos:pos+size],lang)
            pos+=size
            if size>cap or part.estimated_chars>chars or part.estimated_tokens>tokens:
                break
        else:
            return work,n,ga,gb,after
    return None


def tagged_subset(paras, parsed):
    """Use the supplied IDs in source order. Do not fabricate a translation."""
    from .chunking import escape_protocol_literals
    return '\n\n'.join(f'<P{p.pid:06d}>\n{parsed.get(p.pid) or escape_protocol_literals(p.text)}' for p in paras)


def split_exclusions(exclusions, ids):
    """Keep every original exclusion that intersects this original chunk."""
    out=[]
    for pids,kind,reason,bodies in exclusions:
        matching=[p for p in pids if p in ids]
        if matching:
            # Not all callers provide a 1:1 list of retained source bodies.
            kept=[b for p,b in zip(pids,bodies) if p in ids] if len(pids)==len(bodies) else list(bodies)
            out.append((matching,kind,reason,kept))
    return out


class DynamicRecoveryGate:
    """Only a recovered ordinary position error can temporarily suspend lookahead.

    Hard failures retain the old per-run disable. Count successful wide worker
    calls separately from the adaptive cap (which also observes non-format
    provider failures). Recovery calls, saved paragraphs and tiny calls cannot
    earn a restart. No persistent state or translation identity is changed.
    """

    def __init__(self, clean_required: int, safe_size: int):
        self.clean_required = clean_required
        self.safe_size = safe_size
        self.state = 'ready'
        self.clean = 0
        self.begin_chunk()

    @property
    def disabled(self):
        return self.state != 'ready'

    def begin_chunk(self):
        self.misfit = False
        self.other_error = False

    def note(self, size, recovery, error=None):
        if error is not None:
            if error == 'misfit' and not recovery:
                self.misfit = True
            else:
                self.other_error = True
            self.clean = 0
        elif self.state == 'waiting' and not recovery and size > self.safe_size:
            self.clean = min(self.clean + 1, self.clean_required)

    def suspend(self, cap, top, unresolved=False):
        if self.state == 'blocked':
            return ''
        previous = self.state
        recoverable = (not unresolved and self.misfit and not self.other_error
                       and 20 <= cap <= top and 20 < top <= 30)
        self.state = 'waiting' if recoverable else 'blocked'
        self.clean = 0
        return self.state if self.state != previous else ''

    def resume(self, cap, top, safe_mode=False):
        if (self.state == 'waiting' and not safe_mode and 20 < top <= 30
                and cap == top and self.clean >= self.clean_required):
            self.state = 'ready'
            self.clean = 0
            return True
        return False
