"""번역 기록(DB) 정리 (v2.7.51): the [번역 기록 정리] button of 고급 설정.

Only translations.db is touched. Result TXT files, the 공용 용어집, 작품 개요, API keys, the
settings and the refinement records (refinement_links.json · refinement_jobs) all stay.

What stays in the DB is the work the user will go on with:
  - the job the "이전 작업을 열까요?" question would open (one file, or every file of a folder
    run — its finished files too, so going on with the folder never translates them again; a
    refinement note keeps the translation it came from),
  - the book open in the window, when it is not finished.
Everything else goes: finished books and books that were stopped and left. A book is one
source file; every job recorded for it goes or stays together.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from .storage import Database


def _norm(path) -> str:
    try:
        return os.path.normcase(os.path.abspath(str(path)))
    except Exception:
        return str(path)


def db_size(path: Path) -> int:
    """Bytes the record takes on disk (the file and its write-ahead log)."""
    total = 0
    for p in (Path(path), Path(str(path) + '-wal')):
        try:
            total += p.stat().st_size
        except OSError:
            pass
    return total


def size_text(size: int) -> str:
    if size >= 1024 * 1024:
        return f'{size / (1024 * 1024):,.1f}MB'
    return f'{max(size, 0) / 1024:,.0f}KB'


@dataclass
class Book:
    key: str
    path: str
    ids: list[int] = field(default_factory=list)
    total: int = 0          # chunks of the latest job
    done: int = 0
    finished: bool = False

    @property
    def name(self) -> str:
        return Path(self.path).name or self.path

    @property
    def percent(self) -> int:
        return int(self.done * 100 / self.total) if self.total else 0


@dataclass
class Plan:
    size: int = 0
    keep: list[Book] = field(default_factory=list)
    drop: list[Book] = field(default_factory=list)
    keep_folder: str = ''   # the folder run the kept books belong to (for the window's line)

    @property
    def drop_finished(self) -> int:
        return sum(1 for b in self.drop if b.finished)

    @property
    def drop_stopped(self) -> int:
        return sum(1 for b in self.drop if not b.finished)

    @property
    def drop_ids(self) -> list[int]:
        return [i for b in self.drop for i in b.ids]


def keep_targets(notes: dict) -> tuple[set[str], list[str], str]:
    """(file keys, folder roots, folder name) of the work that stays. `notes` is the content of
    the "이전 작업" note: {'translation': {...}, 'refinement': {...}}."""
    files: set[str] = set()
    roots: list[str] = []
    folder = ''
    t = (notes or {}).get('translation') or {}
    if t.get('kind') == 'single' and t.get('path') and not t.get('job_uid'):
        files.add(_norm(t['path']))
    elif t.get('kind') == 'folder':
        for p in list(t.get('selection') or []) + list(t.get('names') or []):
            files.add(_norm(p))
        if t.get('current'):
            files.add(_norm(t['current']))
        if t.get('root') and not t.get('selection'):
            roots.append(_norm(t['root']))
        folder = Path(str(t.get('root') or '')).name
    r = (notes or {}).get('refinement') or {}
    if r.get('origin') and not r.get('job_uid'):
        files.add(_norm(r['origin']))
    return files, roots, folder


def _under(key: str, roots: list[str]) -> bool:
    for root in roots:
        if key == root or key.startswith(root.rstrip('\\/') + os.sep):
            return True
    return False


def make_plan(db_path: Path, notes: dict, open_path=None) -> Plan:
    """What [정리] would do now (nothing is changed here)."""
    plan = Plan(size=db_size(db_path))
    if not Path(db_path).exists():
        return plan
    files, roots, folder = keep_targets(notes)
    open_key = _norm(open_path) if open_path else ''
    protected_uids={str(n.get('job_uid') or n.get('current_job_uid') or '')
                    for n in (notes or {}).values() if isinstance(n,dict)}
    for job in Database(Path(db_path)).job_overview():
        key = _norm(job['path']) if job['path'] else f"#{job['id']}"
        # Keep separate job generations even when the displayed file name is equal.
        book=Book(key=f"{key}#{job['id']}",path=job['path'],ids=[job['id']],
                  total=job['total'],done=job['done'],
                  finished=job['total']>0 and job['done']>=job['total'])
        if (job.get('uid') and job['uid'] in protected_uids) or key in files or _under(key, roots) or (key == open_key and not book.finished):
            plan.keep.append(book)
        else:
            plan.drop.append(book)
    if folder and plan.keep:
        plan.keep_folder = folder
    return plan


def run_plan(db_path: Path, plan: Plan, log_dir: Path | None = None) -> tuple[int, int, bool]:
    """Delete the planned jobs and shrink the file. (size before, size after, shrunk)."""
    before = db_size(db_path)
    db = Database(Path(db_path))
    chunks = db.remove_projects(plan.drop_ids) if plan.drop_ids else 0
    shrunk = db.compact(force=True)
    after = db_size(db_path)
    if log_dir is not None:
        try:
            Path(log_dir).mkdir(parents=True, exist_ok=True)
            with open(Path(log_dir) / 'db_cleanup.log', 'a', encoding='utf-8') as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} · [번역 기록 정리] 기록 {len(plan.drop)}권 "
                        f"(작업 {len(plan.drop_ids)}개 · 청크 {chunks:,}개) 정리 · 남긴 기록 {len(plan.keep)}권 · "
                        f"DB {size_text(before)} → {size_text(after)}" + ('' if shrunk else ' (크기 줄이기 실패)') + '\n')
        except OSError:
            pass
    return before, after, shrunk
