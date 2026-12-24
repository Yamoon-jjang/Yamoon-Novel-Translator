"""v2.9.0.0: the new window (side menu, two setting cards, colour sets) and five fixes.

The progress bar gets its own test: through the versions it was squeezed by long captions and
drifted with the texts beside it, so its place and size are pinned in every state of a job.
"""
from __future__ import annotations

import json
import re
import sys

import pytest

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QColor, QHelpEvent
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QTableWidgetItem, QToolTip

from test_presets_and_ui import sandbox          # noqa: F401  (fixture)
from novel_translator import theme
from novel_translator.ui import main_window as ui

ZH = '第一章 夏末\n\n' + '林辰推开窗，夏天最后的风吹了进来。“你终于回来了。”苏雨站在院子里。\n\n' * 40
JA = '第一章　雨の朝\n\n' + ('　翌朝、駅前の喫茶店で健一は冷めたコーヒーを前にして座っていた。窓の外では雨が細く降り続き、傘を差した人々が足早に通り過ぎてゆく。\n'
                          '「遅れてごめん」と美咲が息を切らしながら入ってきた。\n　彼は黙って首を振り、古い手紙を机の上に置いた。\n') * 6


def _drop_windows(app):
    """Delete the windows earlier tests left behind. A colour set is put on every open widget;
    the app has one window (0.3 s), a whole test run piles up hundreds (minutes on Windows)."""
    for w in app.topLevelWidgets():
        w.hide(); w.deleteLater()
    app.sendPostedEvents(None, QEvent.DeferredDelete); app.processEvents()


@pytest.fixture(scope='module')
def qt_app():
    app = QApplication.instance() or QApplication([])
    _drop_windows(app)
    return app


@pytest.fixture
def window(qt_app, sandbox, monkeypatch):        # noqa: F811
    said = []
    for name in ('information', 'warning', 'critical', 'question'):
        monkeypatch.setattr(QMessageBox, name, staticmethod(lambda *a, _n=name, **k: (said.append((_n, a[1])), QMessageBox.Yes)[1]))
    w = ui.MainWindow(); w.said = said; w.root, w.cfg = sandbox
    yield w
    w._job_active = False; w.close(); _drop_windows(qt_app); theme.apply(qt_app, 'blue')


def _spin(app, n=3):
    for _ in range(n):
        app.processEvents()


def test_progress_bar_never_moves_or_changes_size(qt_app, window):
    w = window; w.show()
    long = '파일 3/12 · 1,260/3,000 청크 · ' + '아주 긴 제목의 무협 소설 ' * 8 + '003권.txt'

    def idle(done=0, status='대기 중', time=''):
        w._job_active = False; w._set_analysis_busy(False); w.progress.setRange(0, 3000); w.progress.setValue(done); w.status.setText(status); w.time_label.setText(time)

    def analysis(caption, status):
        w._job_active = True; w._set_analysis_busy(True, caption, status); w.status.setText(status); w.time_label.setText('')

    def running(done, status, time, caption='번역 중지'):
        w._set_analysis_busy(False); w._job_active = True; w.start.setText(caption); w.progress.setRange(0, 3000); w.progress.setValue(done)
        w.status.setText(status); w.time_label.setText(time)

    states = [
        idle,
        lambda: analysis('용어 검출 중…', '용어 검출 중 · 경과 12초'),
        lambda: analysis(ui.SPEECH_SKIP_CAPTION, '② 말투표 만드는 중 2/3묶음 · 경과 3분 04초 · 건너뛰는 중…'),
        lambda: running(0, '번역 준비 중', '경과 0:00:00'),
        lambda: running(1, '1/3,000 청크', '경과 0:00:09'),
        lambda: running(1260, long, '경과 112:12:08 · 남은 예상 약 121:39:20'),
        lambda: running(2990, '미번역 다시 번역 중', '경과 3:12:08 · 미번역 재시도 남은 예상 약 0:04:20'),
        lambda: running(1260, '중지 처리 중', '경과 1:12:08', '작업 정리 중…'),
        lambda: running(1260, '자동 재개까지 0:42 · 네트워크/응답 오류', '경과 1:12:08', '자동 재개 취소'),
        lambda: idle(3000, '번역 완료', '걸린 시간 3:12:08'),
    ]
    for width in (1010, 1120, 1280, 1920):
        w.resize(width, 860); seen = set()
        for state in states:
            state(); _spin(qt_app)
            bar = w.busy_bar if w.busy_bar.isVisible() else w.progress
            at = bar.mapTo(w, QPoint(0, 0))
            seen.add((bar.width(), bar.height(), at.x(), at.y(), w.dock.height(), w.preview.height(), w.width()))
            assert w.percent.x() > bar.x() + bar.width() and w.percent.width() >= w.percent.sizeHint().width()
            assert w.start.geometry().right() < w.bottom_bar.width()
        assert len(seen) == 1, (width, seen)
    assert next(iter(seen))[:2] == (165, 10)


def test_status_of_a_job_stands_in_the_upper_line_with_its_whole_text_on_hover(qt_app, window):
    w = window; w.show(); w.resize(1120, 800)
    long = '파일 3/12 · ' + '아주 긴 제목 ' * 30
    w._job_active = True; w.status.setText(long); w.time_label.setText('경과 112:12:08 · 미번역 재시도 남은 예상 약 121:39:20'); _spin(qt_app)
    assert w.busy_line.isVisible() and not w.ready_label.isVisible() and not w.status.isVisible()
    assert w.busy_line.toolTip() == long and '…' in QLabel.text(w.busy_line)
    full = '경과 112:12:08 · 미번역 재시도 남은 예상 약 121:39:20'; text = QLabel.text(w.time_label)
    assert w.time_label.toolTip() == full
    # Which form fits depends on the font (Windows and the build machine differ): whole, in fewer words, or cut
    assert text in (full, '112:12:08 · 재시도 남은 121:39:20') or (text.startswith('112:12:08') and text.endswith('…'))
    w._job_active = False; w.status.setText('번역 완료'); _spin(qt_app)
    assert w.ready_label.isVisible() and w.status.isVisible() and not w.busy_line.isVisible()
    assert '<b>준비 상태</b>' in w.ready_label.toolTip()
    w.resize(1400, 800); _spin(qt_app)
    assert '<b>준비 상태</b>' in w.ready_label.toolTip()          # kept when the label is resized


def test_side_menu_mirrors_the_pages_and_their_counts(qt_app, window):
    w = window; w.show(); m = w.menu
    assert len(m.items) == w.tabs.count() and not w.tabs.tabBar().isVisible()
    for i, b in enumerate(m.items):
        b.click(); assert w.tabs.currentIndex() == i and b.isChecked()
    w.tabs.setCurrentWidget(w.terms_tab); at = w.tabs.currentIndex()
    assert m.items[at].isChecked() and m.items[at].text() == '확정 용어집'
    plain = m.items[at].iconSize().width()
    for n, a, b in (('1', '林辰', '임진'), ('2', '苏雨', '소우')):
        r = w.term_table.rowCount(); w.term_table.insertRow(r); w.term_table.setItem(r, 0, QTableWidgetItem(a)); w.term_table.setItem(r, 1, QTableWidgetItem(b))
    assert m.items[at].toolTip().startswith('확정 용어집 (2)\n인명·지명 등') and m.items[at].iconSize().width() > plain
    left = w.tabs.indexOf(w.pending_view.parentWidget())
    w.pending_view.setPlainText('── a.txt ──\n청크 3\tP000120\t원문 유지\n청크 9\tP000300\t원문 유지')
    assert m.alerts[left] == 2 and '남은 곳 2개' in m.items[left].toolTip()
    w.pending_view.clear(); assert m.alerts[left] == 0
    for n in (9, 99, 128, 1234, 12345):                     # any number fits the menu's width
        assert theme.counted_icon('book', n, False, m.items[at].font())[1] <= m.items[at].width() - 8


def test_folder_job_keeps_the_rows_of_both_cards_in_line(qt_app, window, tmp_path):
    w = window; w.show(); w.resize(1280, 860)
    (tmp_path / 'f').mkdir(); (tmp_path / 'f' / 'a.txt').write_text(ZH, encoding='utf-8')
    y = lambda x: x.mapTo(w, QPoint(0, x.height() // 2)).y()
    model = w.model.parentWidget()
    _spin(qt_app)
    for a, b in ((w.single_btn, w.lang), (w.file_label, model), (w.output_label, w.encoding)):
        assert abs(y(a) - y(b)) <= 1
    w._open_folder_path(str(tmp_path / 'f')); _spin(qt_app)
    for a, b in ((w.single_btn, w.lang), (w.file_label, w.mode), (w.batch_relation, model), (w.output_label, w.encoding)):
        assert abs(y(a) - y(b)) <= 1


def test_colour_sets_change_at_once_and_leave_no_role_unfilled(qt_app, window):
    w = window
    for name in theme.THEMES:
        w._apply_theme(name)
        assert theme.colour('paper') in w.file_label.parentWidget().styleSheet() and theme.colour('ac') in qt_app.styleSheet()
        for css in [qt_app.styleSheet()] + [x.styleSheet() for x in w.findChildren(QLabel)]:
            assert not re.search(r'\{(?:tint:)?\w+\}', css), css
    assert set(theme.THEMES) == set(theme.THEME_LABELS) and theme.canonical('nothing') == 'blue'
    from novel_translator.config import CONFIG_DIR
    for name in theme.THEMES:
        assert (CONFIG_DIR / 'ui' / f'arrow_{name}.png').is_file()


def test_colour_set_is_chosen_in_advanced_settings(qt_app, window, monkeypatch):
    w = window
    def choose(dlg):
        dlg.ui_theme.setCurrentIndex(dlg.ui_theme.findData('ivory')); dlg._save(); return True
    monkeypatch.setattr(ui.AdvancedSettingsDialog, 'exec', choose)
    w.open_advanced()
    assert theme.current() == 'ivory' and json.loads((w.cfg / 'app.json').read_text(encoding='utf-8'))['ui_theme'] == 'ivory'
    w._reset_settings()
    assert theme.current() == 'blue'


def test_cut_table_cells_and_model_names_show_the_whole_text(qt_app, window):
    from novel_translator.ui.tooltips import TooltipWrapper
    w = window; w.show(); w.tabs.setCurrentWidget(w.terms_tab); _spin(qt_app)
    w.term_table.setRowCount(2)
    for r, text in enumerate(('아주 긴 이름 ' * 60, '임진')):
        w.term_table.setItem(r, 0, QTableWidgetItem('林辰')); w.term_table.setItem(r, 1, QTableWidgetItem(text))
    _spin(qt_app)
    def hover(row):
        at = w.term_table.visualRect(w.term_table.model().index(row, 1)).center()
        return TooltipWrapper._text_for(w.term_table.viewport(), QHelpEvent(QEvent.ToolTip, at, at))
    assert hover(0).startswith('아주 긴 이름') and hover(1) == ''
    w.model.setCurrentText('gemma4-26B-A4B-' + 'Uncensored-' * 12); w.model.show(); _spin(qt_app)
    e = QHelpEvent(QEvent.ToolTip, QPoint(5, 5), QPoint(5, 5))
    assert TooltipWrapper._text_for(w.model.lineEdit(), e).startswith('gemma4-26B-A4B-Uncensored-')


# ---------------------------------------------------------------- the five fixes
def test_a_hand_picked_encoding_stays_with_its_own_book(qt_app, window, tmp_path):
    w = window
    gbk, utf, sjis = tmp_path / 'gbk.txt', tmp_path / 'utf.txt', tmp_path / 'sjis.txt'
    gbk.write_bytes(ZH.encode('gb18030')); utf.write_bytes((ZH + '新的一章。\n').encode('utf-8')); sjis.write_bytes(JA.encode('cp932'))
    w._open_txt_path(str(gbk)); w.encoding.setCurrentIndex(w.encoding.findData('gb18030'))
    w._open_txt_path(str(utf))
    assert w.source_path == utf and w.encoding.currentData() == 'auto' and '林辰推开窗' in w.source_text
    w._open_txt_path(str(gbk)); assert w.encoding.currentData() == 'gb18030' and '林辰推开窗' in w.source_text     # remembered
    w._open_txt_path(str(sjis)); assert w.encoding.currentData() == 'auto' and '遅れてごめん' in w.source_text
    assert not w.said


def test_a_file_detection_cannot_read_still_opens_with_the_chosen_encoding(qt_app, window, tmp_path, monkeypatch):
    w = window; p = tmp_path / 'odd.txt'; p.write_bytes(ZH.encode('gb18030')); real = ui.read_source_file
    def picky(path, lang, encoding='auto', **k):
        if encoding == 'auto': raise UnicodeError('TXT 인코딩을 판별하지 못했습니다.')
        return real(path, lang, encoding, **k)
    monkeypatch.setattr(ui, 'read_source_file', picky)
    w._open_txt_path(str(p)); assert w.source_path is None and w.said
    w.encoding.setCurrentIndex(w.encoding.findData('gb18030')); w._open_txt_path(str(p))
    assert w.source_path == p and w.encoding.currentData() == 'gb18030' and '林辰推开窗' in w.source_text


def test_automatic_speech_table_choice_is_kept_and_reset_matches_what_is_used(qt_app, window):
    w = window; saved = lambda: json.loads((w.cfg / 'app.json').read_text(encoding='utf-8'))
    w.auto_speech.setChecked(False); assert saved()['auto_speech_table'] is False
    w.speech_mode.setCurrentIndex(w.speech_mode.findData('fixed')); assert saved()['speech_mode'] == 'fixed'
    w._reset_settings()
    assert w.auto_speech.isChecked() and saved()['auto_speech_table'] is True
    assert w.speech_mode.currentData() == 'model' and saved().get('speech_mode', 'model') == 'model'


def test_a_new_source_starts_with_a_clean_progress_display(qt_app, window, tmp_path):
    w = window; a, folder = tmp_path / 'a.txt', tmp_path / 'f'
    a.write_text(ZH, encoding='utf-8'); folder.mkdir(); (folder / 'b.txt').write_text(ZH, encoding='utf-8')
    for open_it in (lambda: w._open_txt_path(str(a)), lambda: w._open_folder_path(str(folder))):
        w.progress.setRange(0, 10); w.progress.setValue(10); w.time_label.setText('걸린 시간 3:12:08'); w.on_api_state('앞 책')
        open_it()
        assert w.progress.value() == 0 and w.percent.text() == '0%' and w.time_label.text() == '' and '앞 책' not in w.api_runtime_label.text()


def test_language_help_is_that_of_the_language_in_the_box(qt_app, window, tmp_path):
    w = window; right = lambda: w.lang.toolTip().split('\n')[0] == w.lang.currentText()
    assert right()
    for name, text in (('z.txt', ZH), ('j.txt', JA), ('z2.txt', ZH + '完')):
        p = tmp_path / name; p.write_text(text, encoding='utf-8'); w._open_txt_path(str(p)); assert right()
    w._reset_settings(); assert right()


def test_page_explanations_stand_in_the_menu_tooltips_not_above_the_tables(qt_app, window):
    w = window; w.show(); _spin(qt_app)
    for i, b in enumerate(w.menu.items):
        w.tabs.setCurrentIndex(i); _spin(qt_app, 2)
        assert ('\n' in b.toolTip()) == (i > 0)
    assert not any(x.isVisible() for x in w._page_help.values())
    zh = w.menu.items[4].toolTip(); w.lang.setCurrentIndex((w.lang.currentIndex() + 1) % w.lang.count()); _spin(qt_app)
    assert w.menu.items[4].toolTip() != zh          # the note of the language in the box


def test_a_long_model_name_shows_its_beginning(qt_app, window):
    w = window; w.show(); name = 'gemma4-26B-A4B-' + 'long-' * 20 + 'IQ4_XS:latest'
    w.alt_model.setEditText(name); _spin(qt_app)
    assert w.alt_model.lineEdit().cursorPosition() == 0 and w.alt_model.currentText() == name


def test_title_row_spans_the_window_and_menu_and_cards_start_level(qt_app, window):
    w = window; w.show(); w.first_use_panel.hide()
    for width in (1010, 1280, 1920):
        w.resize(width, 820); _spin(qt_app)
        assert w.top_bar.width() == w.width() and w.top_bar.mapTo(w, QPoint(0, 0)).x() == 0
        item, card = w.menu.items[0], w.file_label.parentWidget()
        while card.objectName() != 'themeCard': card = card.parentWidget()
        assert abs(item.mapTo(w, QPoint(0, 0)).y() - card.mapTo(w, QPoint(0, 0)).y()) <= 1
        assert w.menu.mapTo(w, QPoint(0, 0)).y() == w.top_bar.height()
        assert w.about_btn.mapTo(w, QPoint(w.about_btn.width(), 0)).x() <= w.width()


def _contrast(a, b):
    def lum(c):
        v = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in (c.redF(), c.greenF(), c.blueF())]
        return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]
    x, y = sorted((lum(QColor(a)), lum(QColor(b))), reverse=True); return (x + 0.05) / (y + 0.05)


def test_every_colour_set_has_readable_heads_and_cards_that_stand_out():
    for t in theme.THEMES.values():
        assert _contrast(t['bar'], '#FFFFFF') >= 4.5
        for head in (t['headdoc'], t['headlang']):
            assert _contrast(head, t['ink']) >= 4.5 and _contrast(head, t['sub']) >= 3
            a, b = QColor(head), QColor(t['bg']); assert abs(a.red() - b.red()) + abs(a.green() - b.green()) + abs(a.blue() - b.blue()) >= 25


def test_windows_get_their_title_bar_when_they_open_and_when_the_colours_change(qt_app, window, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    seen = []; monkeypatch.setattr(theme, 'paint_title_bar', lambda w: seen.append((w, theme.THEMES[theme.current()]['bar'])))
    w = window; w.show(); box = QMessageBox(QMessageBox.Information, '알림', '글', QMessageBox.Ok, w); box.show(); _spin(qt_app)
    assert {w, box} <= {x for x, _ in seen}
    for name in ('dark', 'ivory', 'blue'):
        seen.clear(); w._apply_theme(name); assert {(w, theme.THEMES[name]['bar']), (box, theme.THEMES[name]['bar'])} <= set(seen)
    box.close()


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows draws the title bar')
def test_title_bar_call_on_a_real_windows_window():
    import ctypes
    make = ctypes.windll.user32.CreateWindowExW; make.restype = ctypes.c_void_p
    hwnd = make(0, 'STATIC', 'x', 0x00CF0000, 0, 0, 200, 100, None, None, None, None); assert hwnd
    try: assert theme._set_title_bar(hwnd, QColor('#3D5486')) in (True, False)
    finally: ctypes.windll.user32.DestroyWindow(ctypes.c_void_p(hwnd))


@pytest.mark.parametrize('name', ['blue', 'ivory', 'dark'])
def test_open_dialogs_follow_a_change_of_colours(qt_app, window, name):
    """Body of every window in the light card colour, also inside the scroll area and the painted 정보 window."""
    from novel_translator.ui.about_dialog import AboutDialog
    from novel_translator.ui.api_dialog import ApiDialog
    w = window; w.show(); about = AboutDialog(w)
    api = ApiDialog([], 'gemini-3.1-flash-lite', {'enabled': False, 'model': 'm', 'keys': []}, 'https://api.openai.com/v1/responses', w)
    about.show(); api.show(); _spin(qt_app)
    w._apply_theme('ivory' if name == 'blue' else 'blue'); w._apply_theme(name); _spin(qt_app)
    paper, bg = QColor(theme.THEMES[name]['paper']).name(), QColor(theme.THEMES[name]['bg']).name()
    a = about.grab().toImage(); assert a.pixelColor(a.width() - 6, a.height() - 6).name() == paper
    i = api.grab().toImage(); seen = [i.pixelColor(12, y).name() for y in range(0, i.height(), 3)]
    assert bg not in seen and paper in seen
    about.close(); api.close()


def test_tables_keep_their_marks_and_tick_boxes_under_the_new_look(qt_app, window):
    """A marked row stays coloured (a ::item style sheet would hide it), titles start above the
    words, and a tick box answers a click where it is drawn."""
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest
    from novel_translator.ui.api_dialog import ApiDialog
    w = window; w.show(); w.resize(1280, 860); w.tabs.setCurrentWidget(w.terms_tab); t = w.term_table
    t.setRowCount(2); [t.setItem(r, c, QTableWidgetItem('가')) for r in (0, 1) for c in (0, 1)]
    w._marking_terms = True; t.item(0, 0).setBackground(QColor('#FF0000')); _spin(qt_app)
    box = t.visualItemRect(t.item(0, 0)); seen = t.viewport().grab(box).toImage()
    assert seen.pixelColor(seen.width() - 4, seen.height() // 2).name() == '#ff0000'
    for table in (w.job_table, w.term_table, w.speech_table):
        assert table.horizontalHeader().defaultAlignment() & Qt.AlignLeft and not table.showGrid()
    d = ApiDialog([{'id': 'k1', 'secret': 'AIzaTESTTESTTESTTEST1', 'label': '키', 'enabled': True}], 'gemini-3.1-flash-lite',
                  {'enabled': False, 'model': 'm', 'keys': []}, 'https://api.openai.com/v1/responses', w)
    from PySide6.QtWidgets import QPushButton, QTableWidget, QTabWidget
    d.findChild(QTabWidget).setCurrentIndex(0); d.show(); _spin(qt_app)
    keys = next(x for x in d.findChildren(QTableWidget) if x.rowCount()); cell = keys.visualItemRect(keys.item(0, 0))
    QTest.mouseClick(keys.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(cell.left() + 16, cell.center().y())); _spin(qt_app)
    assert keys.item(0, 0).checkState() == Qt.Unchecked
    up, down = (next(b for b in d.findChildren(QPushButton) if b.text().startswith(x)) for x in ('위로', '아래로'))
    assert abs(down.geometry().bottom() - up.geometry().top() + 1 - d.engine_list.height()) <= 2
    d.close()


def test_name_option_ends_on_the_line_between_the_two_columns(qt_app, window):
    w = window; w.show(); w.tabs.setCurrentWidget(w.terms_tab); t = w.term_table
    for width, rows in ((1280, 3), (1700, 3), (1700, 60), (1010, 60), (1280, 3)):
        w.resize(width, 860); t.setRowCount(rows); [_spin(qt_app) for _ in range(3)]
        page = w.terms_tab.widget(); combo = w.name_option
        end = combo.mapTo(page, QPoint(combo.width(), 0)).x(); line = t.viewport().mapTo(page, QPoint(t.columnViewportPosition(1), 0)).x()
        assert abs(end - line) <= 2, (width, rows, end, line)
        assert page.width() <= w.terms_tab.viewport().width()
        assert w.width() <= width             # a small screen (the build machine) holds the window back
        assert w.common_btn.mapTo(page, QPoint(w.common_btn.width(), 0)).x() <= page.width()


def test_equal_cards_and_the_output_button_moves_to_where_it_fits(qt_app, window):
    w = window; w.show()
    for width in (1700, 1280, 1010, 1700):
        w.resize(width, 860); _spin(qt_app); _spin(qt_app)
        a, b = (w._cards.itemAt(i).geometry().width() for i in (0, 1)); assert abs(a - b) <= 1
        row = [x for x in (w.single_btn, w.recent_btn, w.folder_btn, w.out_btn) if x.y() == w.single_btn.y()]
        assert (w._open_row.indexOf(w.out_btn) >= 0) != (w._out_row.indexOf(w.out_btn) >= 0) and w.out_btn.isVisible()
        for x, y in zip(row, row[1:]): assert x.geometry().right() < y.geometry().left()
        for x in (w.out_btn, w.out_reset): assert x.width() >= x.sizeHint().width() - 1
        assert w.width() <= width             # a small screen (the build machine) holds the window back
    if w.width() >= 1280: assert w._open_row.indexOf(w.out_btn) >= 0
