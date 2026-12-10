"""v2.7.7.0: how long a book took to translate, for the refinement's time notice.

Each translation run of a single file adds the time it ran and the share of the book it
moved forward (resumed runs, retries and runs over several days add up). The whole book's
time is then the time per share × 1: a book translated partly before this version is still
estimated from the part that was timed. Small and best-effort: any error is ignored.
"""
from __future__ import annotations
import time
from .config import DATA_DIR, load_json, save_json

KEEP = 200            # books remembered
MIN_SHARE = 0.05      # under 5 % of the book timed, no estimate


def _path():
    return DATA_DIR / 'translate_time.json'


def note(source_sha: str, seconds: float, share: float, path=None) -> None:
    try:
        if not source_sha or seconds < 30 or share <= 0:
            return
        p = path or _path()
        data = load_json(p) if p.is_file() else {}
        books = data.get('books') if isinstance(data.get('books'), dict) else {}
        row = books.get(source_sha) or {}
        books[source_sha] = {'s': float(row.get('s', 0)) + float(seconds),
                             'f': min(5.0, float(row.get('f', 0)) + float(share)), 't': int(time.time())}
        if len(books) > KEEP:
            books = dict(sorted(books.items(), key=lambda kv: kv[1].get('t', 0))[-KEEP:])
        save_json(p, {'schema': 1, 'books': books})
    except Exception:
        pass


def whole_book_seconds(source_sha: str, path=None) -> float | None:
    """Estimated seconds to translate the whole book, or None when too little was timed."""
    try:
        p = path or _path()
        row = (load_json(p).get('books') or {}).get(source_sha) if p.is_file() else None
        if not row:
            return None
        s, f = float(row.get('s', 0)), float(row.get('f', 0))
        if f < MIN_SHARE or s <= 0:
            return None
        return s / f          # a book translated twice: the average of both
    except Exception:
        return None
