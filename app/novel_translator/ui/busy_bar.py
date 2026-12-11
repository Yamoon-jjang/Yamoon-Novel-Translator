"""A calm "working" bar for analysis steps whose length cannot be known (v2.7.4).

Names / speech table / 작품 개요 are a few long requests to an engine, so a percentage
would only sit at 0 %. Instead a short soft segment glides slowly from side to side and
back (about four seconds a round trip, eased at both ends), easy on the eyes.
"""
from __future__ import annotations
import math
import time

from PySide6.QtCore import QRectF, QTimer, Qt, QSize
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QSizePolicy, QWidget, QProgressBar


PREFERRED_BAR_WIDTH = 240
MIN_BAR_WIDTH = 135


class BottomProgressBar(QProgressBar):
    """Same preferred/minimum width as the analysis bar. A stretch item gets spare space."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.setMinimumWidth(MIN_BAR_WIDTH)
        self.setMaximumWidth(PREFERRED_BAR_WIDTH)

    def setValue(self, value):
        super().setValue(value)
        span=self.maximum()-self.minimum()
        if span>0:
            done=max(0,min(span,self.value()-self.minimum()))
            percent=100.0*done/span
            self.setFormat('0%' if not done else '100%' if done==span else '<0.1%' if percent<0.1 else f'{percent:.1f}%')

    def sizeHint(self):
        return QSize(PREFERRED_BAR_WIDTH, max(18, super().sizeHint().height()))

    def minimumSizeHint(self):
        return QSize(MIN_BAR_WIDTH, max(18, super().minimumSizeHint().height()))


class BusyBar(QWidget):
    PERIOD = 4.2          # seconds for one round trip
    SEGMENT = 0.24        # part of the width the moving segment covers

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.setMinimumWidth(MIN_BAR_WIDTH)
        self.setMaximumWidth(PREFERRED_BAR_WIDTH)
        self.setMinimumHeight(18)
        self._t0 = time.monotonic()
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._tick)
        self.setToolTip('분석 중입니다 · 엔진의 답을 기다리는 동안이라 진행률(%)을 알 수 없어 움직임으로만 표시합니다')

    def sizeHint(self):
        return QSize(PREFERRED_BAR_WIDTH, max(18, self.minimumHeight()))

    def minimumSizeHint(self):
        return QSize(MIN_BAR_WIDTH, max(18, self.minimumHeight()))

    def _tick(self):
        self.update()

    def start(self):
        self._t0 = time.monotonic()
        self._timer.start()
        self.show()

    def stop(self):
        self._timer.stop()
        self.hide()

    def running(self) -> bool:
        return self._timer.isActive()

    def position(self, now: float | None = None) -> float:
        """0 … 1: where the segment's left edge is (eased ping-pong)."""
        t = ((now if now is not None else time.monotonic()) - self._t0) % self.PERIOD / self.PERIOD
        return (1 - math.cos(2 * math.pi * t)) / 2

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = min(6.0, r.height() / 2)
        p.setPen(QColor('#c9d1dc')); p.setBrush(QColor('#eef1f5'))
        p.drawRoundedRect(r, radius, radius)
        w = r.width() * self.SEGMENT
        x = r.left() + (r.width() - w) * self.position()
        seg = QRectF(x, r.top() + 2, w, r.height() - 4)
        p.setPen(Qt.NoPen); p.setBrush(QColor('#9dbbe6'))
        p.drawRoundedRect(seg, radius - 1, radius - 1)
        p.setPen(QColor('#334155'))
        p.drawText(r, Qt.AlignCenter, '분석 중')
        p.end()
