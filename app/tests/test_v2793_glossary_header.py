"""Verify actual glossary header clicks, including the read-only translation view."""
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QAbstractItemView, QTableWidgetItem
from PySide6.QtTest import QTest
from test_alpha17 import _window, qt_app, sandbox


def click_column(table,col,app):
    hh=table.horizontalHeader()
    pos=QPoint(hh.sectionViewportPosition(col)+hh.sectionSize(col)//2,hh.height()//2)
    QTest.mouseClick(hh.viewport(),Qt.LeftButton,Qt.NoModifier,pos)
    app.processEvents()


def rows(table):
    return [(table.item(i,0).text(),table.item(i,1).text()) for i in range(table.rowCount())]


def test_korean_header_click_sorts_in_both_directions_even_when_editing_locked(qt_app,sandbox,monkeypatch):
    w=_window(monkeypatch)
    try:
        t=w.term_table
        t.blockSignals(True)
        t.setRowCount(3)
        initial=[('丙','다라'),('甲','가나'),('乙','나라')]
        for i,row in enumerate(initial):
            for j,v in enumerate(row):
                t.setItem(i,j,QTableWidgetItem(v))
        t.blockSignals(False)
        w._term_locks={'甲':'가나'}
        w._term_seen=w._terms()
        w.tabs.setCurrentWidget(w.terms_tab)
        w.resize(1200,900); w.show(); qt_app.processEvents()
        click_column(t,0,qt_app)
        assert rows(t)==initial
        click_column(t,1,qt_app)
        assert rows(t)==sorted(initial,key=lambda x:x[1])
        assert t.horizontalHeader().isSortIndicatorShown()
        assert t.horizontalHeader().sortIndicatorSection()==1
        assert t.horizontalHeader().sortIndicatorOrder()==Qt.AscendingOrder
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        assert not t.history_editable()
        click_column(t,1,qt_app)
        assert rows(t)==sorted(initial,key=lambda x:x[1],reverse=True)
        assert t.horizontalHeader().sortIndicatorOrder()==Qt.DescendingOrder
        assert t.editTriggers()==QAbstractItemView.NoEditTriggers
        click_column(t,1,qt_app)
        assert rows(t)==sorted(initial,key=lambda x:x[1])
        assert w._terms()==dict(initial)
        assert w._term_locks=={'甲':'가나'}
    finally:
        w.close()


def test_conflicting_duplicate_does_not_silently_change_effective_translation(qt_app,sandbox,monkeypatch):
    w=_window(monkeypatch)
    try:
        t=w.term_table
        t.blockSignals(True); t.setRowCount(2)
        initial=[('甲','나라'),('甲','가나')]
        for i,row in enumerate(initial):
            for j,v in enumerate(row):
                t.setItem(i,j,QTableWidgetItem(v))
        t.blockSignals(False)
        w.tabs.setCurrentWidget(w.terms_tab)
        w.show(); qt_app.processEvents()
        click_column(t,1,qt_app)
        assert rows(t)==initial
        assert w._terms()=={'甲':'가나'}
        assert '중복 용어' in w.status.text()
    finally:
        w.close()
