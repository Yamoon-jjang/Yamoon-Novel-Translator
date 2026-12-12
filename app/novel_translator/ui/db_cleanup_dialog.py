"""[번역 기록 정리] window (v2.7.51), opened from 고급 설정.

Short on purpose: what the record takes, that only the DB is cleaned (result TXT files stay),
how many books' records go and which stay, then [정리] / [닫기]. Nothing to choose.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from ..config import DATA_DIR, LOG_DIR
from ..storage import TRANSLATION_DB_NAME
from .. import db_cleanup


class _CleanupThread(QThread):
    finished_ok = Signal(int, int, bool)
    failed = Signal(str)

    def __init__(self, db_path: Path, plan, parent=None):
        super().__init__(parent)
        self.db_path, self.plan = db_path, plan

    def run(self):
        try:
            before, after, shrunk = db_cleanup.run_plan(self.db_path, self.plan, LOG_DIR)
            self.finished_ok.emit(before, after, shrunk)
        except Exception as e:      # the record itself is never left half changed (one transaction)
            self.failed.emit(f'{type(e).__name__}: {e}')


def _short(name: str, limit: int = 34) -> str:
    return name if len(name) <= limit else name[:limit - 12] + '…' + name[-11:]


class DbCleanupDialog(QDialog):
    def __init__(self, notes: dict, open_path=None, parent=None, db_path: Path | None = None):
        super().__init__(parent)
        self.setWindowTitle('번역 기록 정리')
        self.db_path = Path(db_path or (DATA_DIR / TRANSLATION_DB_NAME))
        self.plan = db_cleanup.make_plan(self.db_path, notes, open_path)
        self._thread = None
        self._busy = False
        self.result_text = ''

        root = QVBoxLayout(self); root.setContentsMargins(22, 18, 22, 16); root.setSpacing(10)
        self.size_line = QLabel(f'번역 기록(DB)이 <b>{db_cleanup.size_text(self.plan.size)}</b>를 차지하고 있습니다.')
        self.main_line = QLabel('DB만 정리 · 번역된 TXT는 지우지 않음')
        self.main_line.setStyleSheet('font-weight:700;color:#1745b5;padding:6px 0;')
        self.drop_line = QLabel(self._drop_text())
        self.keep_line = QLabel(self._keep_text())
        for lab in (self.size_line, self.drop_line, self.keep_line):
            lab.setTextFormat(Qt.RichText if lab is self.size_line else Qt.PlainText)
        self.keep_line.setToolTip('\n'.join(b.path for b in self.plan.keep[:30]))
        self.result_line = QLabel(''); self.result_line.setStyleSheet('font-weight:700;color:#166534;padding-top:4px;')
        self.result_line.hide()
        for w in (self.size_line, self.main_line, self.drop_line, self.keep_line, self.result_line):
            root.addWidget(w)
        buttons = QHBoxLayout(); buttons.addStretch(1)
        self.run_btn = QPushButton('정리'); self.close_btn = QPushButton('닫기')
        self.run_btn.setMinimumWidth(80); self.close_btn.setMinimumWidth(80)
        self.run_btn.setEnabled(self.plan.size > 0)
        self.run_btn.clicked.connect(self._run); self.close_btn.clicked.connect(self.reject)
        buttons.addWidget(self.run_btn); buttons.addWidget(self.close_btn)
        root.addSpacing(6); root.addLayout(buttons)
        self.close_btn.setDefault(True)
        self.setMinimumWidth(430)

    def _drop_text(self) -> str:
        n = len(self.plan.drop)
        if not n:
            return '· 지울 기록 없음'
        return f'· 지울 기록 {n:,}권 (다 번역 {self.plan.drop_finished:,} · 중단 {self.plan.drop_stopped:,})'

    def _keep_text(self) -> str:
        keep = self.plan.keep
        if not keep:
            return '· 남길 기록 없음'
        if self.plan.keep_folder:
            return f'· 남길 기록 {len(keep):,}권 : {self.plan.keep_folder} 폴더 (일괄 번역, 이어서 번역)'
        if len(keep) == 1:
            b = keep[0]
            return f'· 남길 기록 1권 : {_short(b.name)} ({b.percent}%, 이어서 번역)'
        return f'· 남길 기록 {len(keep):,}권 : {_short(keep[0].name)} 외 {len(keep) - 1}권 (이어서 번역)'

    def _run(self):
        if self._busy:
            return
        self._busy = True
        self.run_btn.setEnabled(False); self.close_btn.setEnabled(False)
        self.result_line.setText('정리 중… DB 크기를 줄이는 동안 잠시 기다려 주세요.'); self.result_line.show()
        self._thread = _CleanupThread(self.db_path, self.plan, self)
        self._thread.finished_ok.connect(self._done)
        self._thread.failed.connect(self._failed)
        self._thread.start()

    def _done(self, before: int, after: int, shrunk: bool):
        self._busy = False
        if shrunk:
            self.result_text = f'{db_cleanup.size_text(before)} → {db_cleanup.size_text(after)}로 줄었습니다.'
        else:
            self.result_text = (f'기록은 정리했지만 파일 크기는 줄이지 못했습니다 ({db_cleanup.size_text(after)}). '
                                '디스크 빈 공간을 확인한 뒤 다시 [정리]를 누르세요.')
        self.result_line.setText(self.result_text)
        self.size_line.setText(f'번역 기록(DB)이 <b>{db_cleanup.size_text(after)}</b>를 차지하고 있습니다.')
        self.drop_line.setText('· 지울 기록 없음')
        self.close_btn.setEnabled(True); self.close_btn.setFocus()
        self.run_btn.setEnabled(not shrunk)

    def _failed(self, why: str):
        self._busy = False
        self.result_text = '정리하지 못했습니다 · ' + why
        self.result_line.setStyleSheet('font-weight:700;color:#b91c1c;padding-top:4px;')
        self.result_line.setText(self.result_text)
        self.close_btn.setEnabled(True); self.run_btn.setEnabled(True)

    def reject(self):
        if self._busy:          # never leave while the record is being rewritten
            return
        super().reject()

    def closeEvent(self, event):
        if self._busy:
            event.ignore(); return
        super().closeEvent(event)
