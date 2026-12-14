from __future__ import annotations
from pathlib import Path
import re
from .result_names import result_name

GENERATED_SUFFIXES = ('.ko.txt', '.ko.partial.txt', '.ko.failed.txt', '.ko.pdf', '.ko.epub')
SUMMARY_NAME = '번역_요약.txt'
SOURCE_SUFFIXES = ('.txt', '.pdf', '.epub')   # a folder run translates TXT, PDF and EPUB files

# An earlier folder run's summary, kept when a new run writes 번역_요약.txt (v2.6.11).
_OLD_SUMMARY = re.compile(r'^번역_요약_\d{8}-\d{6}(?:_\d+)?\.txt$')
KEEP_OLD_SUMMARIES = 5


def is_generated_txt(path: Path) -> bool:
    low=path.name.lower()
    match=result_name(path)
    return (low.endswith(GENERATED_SUFFIXES) or bool(match and match['number'])
            or path.name == SUMMARY_NAME or bool(_OLD_SUMMARY.match(path.name)))


def keep_summary_aside(summary: Path) -> Path | None:
    """Before a folder run writes 번역_요약.txt, the one already there (an earlier run into the
    same result folder) is renamed 번역_요약_날짜-시각.txt instead of being overwritten.
    Only the newest few old summaries are kept. Never raises."""
    try:
        summary=Path(summary)
        if not summary.is_file():
            return None
        from datetime import datetime
        stamp=datetime.fromtimestamp(summary.stat().st_mtime).strftime('%Y%m%d-%H%M%S')
        target=summary.with_name(f'번역_요약_{stamp}.txt'); n=1
        while target.exists():
            target=summary.with_name(f'번역_요약_{stamp}_{n}.txt'); n+=1
        summary.replace(target)
        old=sorted((p for p in summary.parent.iterdir() if _OLD_SUMMARY.match(p.name)), key=lambda p: p.name, reverse=True)
        for extra in old[KEEP_OLD_SUMMARIES:]:
            try: extra.unlink()
            except OSError: pass
        return target
    except Exception:
        return None

def discover_txt_files(root: Path, include_subfolders: bool=False, excluded_root: Path|None=None) -> list[Path]:
    # Preserve the caller's lexical path (including a possible Windows 8.3 alias)
    # while resolving only for scanning/exclusion checks.
    lexical_root=Path(root)
    scan_root=lexical_root.resolve()
    excluded=excluded_root.resolve() if excluded_root else None
    it=scan_root.rglob('*') if include_subfolders else scan_root.iterdir()
    out=[]
    for p in it:
        if not p.is_file() or p.suffix.casefold() not in SOURCE_SUFFIXES or is_generated_txt(p):
            continue
        rp=p.resolve()
        if excluded and (rp == excluded or excluded in rp.parents):
            continue
        rel=p.relative_to(scan_root)
        out.append(lexical_root / rel)
    def natural_key(path: Path):
        rel=str(path.relative_to(lexical_root)).casefold().replace('\\','/')
        return [int(x) if x.isdigit() else x for x in re.split(r'(\d+)', rel)]
    return sorted(out,key=natural_key)

def output_dir_for(source: Path, batch_root: Path, output_root: Path) -> Path:
    try:
        rel_parent=source.parent.resolve().relative_to(batch_root.resolve())
    except Exception:
        rel_parent=Path()
    return output_root / rel_parent

def should_continue_after_result(relation: str, status: str) -> bool:
    """Whether a folder queue may advance after one file finishes.

    The queue must finish the whole folder unattended. Completed, partial (some
    paragraphs kept as source) and unreadable files all advance; in continuous mode an
    unreadable file simply passes no context to the next one. Only an explicit user
    stop ends the queue. Temporary pauses (quota, rate limit, network) are resumed
    automatically by the main window before this decision is made.
    """
    status=(status or '').strip().lower()
    return status in {'completed','partial','file_error','skipped'}


def preserve_file_order(discovered, previous):
    """Keep the user's queue order for surviving paths, then append new files."""
    paths=list(discovered)
    by_path={str(p.resolve()):p for p in paths}
    out=[]
    for old in previous:
        key=str(Path(old).resolve())
        if key in by_path:
            out.append(by_path.pop(key))
    for p in paths:
        key=str(p.resolve())
        if key in by_path:
            out.append(by_path.pop(key))
    return out


def move_pending_file(files, row: int, direction: int, first_pending: int):
    """Return a reordered copy; the processed/current prefix cannot be moved."""
    target=row+direction
    if direction not in (-1,1) or not (0<=first_pending<=row<len(files) and first_pending<=target<len(files)):
        return None
    out=list(files)
    out[row],out[target]=out[target],out[row]
    return out
