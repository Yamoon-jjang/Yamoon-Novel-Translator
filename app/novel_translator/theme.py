"""The look of the whole app (v2.9.0.0): colours, icons and widget styles, all in this file.

Three colour sets (고급 설정 → 화면 색): 청회색 (default), 미색 and 어두운 색. Windows dark mode
is never followed: Qt would switch only part of the colours. Every widget style names a colour
by its role - 'color:{sub};' - and is filled in from the current set, so changing the set
restyles the open windows at once and a colour is written in one place only.
"""
from __future__ import annotations
import os, re, sys
from PySide6.QtCore import QByteArray, QEvent, QObject, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import QStyle, QStyledItemDelegate, QStyleOptionViewItem, QWidget


def prepare_environment() -> None:
    """Before QApplication exists: ask Qt's Windows platform plugin not to follow dark mode."""
    if sys.platform == 'win32' and not os.environ.get('QT_QPA_PLATFORM'):
        os.environ['QT_QPA_PLATFORM'] = 'windows:darkmode=0'


# bar title bar of every window (white text) · headdoc, headlang the two settings cards
# bg main window · pane field/disabled · paper card/box/table · line soft border · edge button border
# ink text · sub quiet text · ac accent (on = text on it) · sel selected/hover · bad stop/error
# ok done · okbg its background · flag marked table cell · note… the amber notice
THEMES = {
    'blue': dict(bar='#3D5486', headdoc='#D0E0FF', headlang='#E4DBFF', bg='#ECEFF8', pane='#F7F9FD', paper='#FFFFFF', line='#CBD2E0', edge='#8C96A9', ink='#1B2130', sub='#566076',
                 ac='#2E62C4', on='#FFFFFF', sel='#DCE7FA', bad='#A8232B', ok='#1E7A52', okbg='#E3F3EA', flag='#FDE2E2',
                 note='#FBEFD3', noteink='#6B4708', noteline='#D9A400', glide='#7FBF9F'),
    'ivory': dict(bar='#6B5638', headdoc='#D3E2F5', headlang='#E6DAF5', bg='#F1EBDD', pane='#F9F5EA', paper='#FFFDF6', line='#D9CFB8', edge='#9C8F73', ink='#2B2418', sub='#6A5E48',
                  ac='#8A5A16', on='#FFFFFF', sel='#EFE2C2', bad='#A8232B', ok='#1E7A52', okbg='#E4EAD2', flag='#F8DCD3',
                  note='#F6DDB0', noteink='#6B4708', noteline='#C99A2E', glide='#8FBF9A'),
    'dark': dict(bar='#35476E', headdoc='#2F4C80', headlang='#493C80', bg='#1D212B', pane='#242935', paper='#2A303D', line='#3B4354', edge='#78839A', ink='#E6EAF2', sub='#A7B1C4',
                 ac='#8DB4FF', on='#111622', sel='#34425E', bad='#FF9BA0', ok='#7FD3A8', okbg='#28402F', flag='#5A3036',
                 note='#4A3D20', noteink='#F6DFA9', noteline='#8A6D1E', glide='#4F8F70'),
}
THEME_LABELS = {'blue': '청회색 (기본)', 'ivory': '미색', 'dark': '어두운 색'}
DEFAULT_THEME = 'blue'
THEME_KEY = 'ui_theme'          # config/app.json
BAR_GREEN = '#2E9A6B'

_current = DEFAULT_THEME
_applied = None                 # (application, set) the styles were last put on
_ROLE = re.compile(r'\{(' + '|'.join(sorted(THEMES['blue'], key=len, reverse=True)) + r')\}')
_TINT = re.compile(r'\{(tint|wash):(\w+)\}')


def canonical(name) -> str:
    return name if name in THEMES else DEFAULT_THEME


def saved_theme() -> str:
    try:
        from .config import CONFIG_DIR, load_json
        return canonical(load_json(CONFIG_DIR / 'app.json').get(THEME_KEY))
    except Exception:
        return DEFAULT_THEME


def current() -> str:
    return _current


def colour(role: str) -> str:
    return THEMES[_current][role]


def fill(css: str) -> str:
    """'color:{sub};' → 'color:#566076;' ; {tint:doc} is a light wash of that icon's colour, {wash:doc} a fuller one."""
    def tint(m):
        c = QColor(ICONS[m[2]][0]); return f'rgba({c.red()},{c.green()},{c.blue()},{34 if m[1] == "tint" else 58})'
    return _TINT.sub(tint, _ROLE.sub(lambda m: THEMES[_current][m[1]], css))


def style(widget, css: str):
    """Style a widget by colour roles; it follows a later change of the colour set."""
    if widget.property('themeCss') == css and widget.property('themeSet') == _current:
        return widget
    widget.setProperty('themeCss', css); widget.setProperty('themeSet', _current)
    widget.setStyleSheet(fill(css))
    return widget


def set_icon(widget, name: str):
    """An icon on a button, or an 18-pixel one as a label's picture."""
    widget.setProperty('themeIcon', name)
    if hasattr(widget, 'setIcon'): widget.setIcon(icon(name))
    else: widget.setPixmap(pixmap(name, 18))
    return widget


# ---------------------------------------------------------------- icons (drawn, no image files)
ICONS = {
    'doc': ('#3F74D8', '<path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4M9 12h6M9 16h6"/>'),
    'list': ('#2E9A6B', '<rect x="4" y="4" width="16" height="16" rx="2"/><path d="M8 9h8M8 12.5h8M8 16h5"/>'),
    'log': ('#C77A1E', '<circle cx="12" cy="12" r="8.5"/><path d="M12 7v5.5l3.5 2"/>'),
    'todo': ('#D4545B', '<path d="M12 4l9 16H3z"/><path d="M12 10v4.5M12 17v.3"/>'),
    'lang': ('#7A5AC8', '<circle cx="12" cy="12" r="8.5"/><path d="M3.5 12h17M12 3.5c5 5 5 12 0 17c-5-5-5-12 0-17"/>'),
    'memo': ('#B98A12', '<path d="M4 4h16v11l-5 5H4z"/><path d="M15 20v-5h5M8 9h8M8 13h4"/>'),
    'book': ('#2A8FA3', '<path d="M12 6c-2-2-5-2-8-2v14c3 0 6 0 8 2c2-2 5-2 8-2V4c-3 0-6 0-8 2z"/><path d="M12 6v14"/>'),
    'talk': ('#C4568F', '<path d="M4 5h16v11H11l-4 4v-4H4z"/><path d="M8 9.5h8M8 12.5h5"/>'),
    'folder': ('#B98A12', '<path d="M3 6h7l2 2h9v11H3z"/>'),
    'gear': ('#7C879B', '<circle cx="12" cy="12" r="3.2"/><path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.2 2.2M16.2 16.2l2.2 2.2M18.4 5.6l-2.2 2.2M7.8 16.2l-2.2 2.2"/>'),
    'plug': ('#2E9A6B', '<path d="M7 9h10v3a5 5 0 0 1-10 0z"/><path d="M9.5 9V4M14.5 9V4M12 17v4"/>'),
    'pen': ('#7A5AC8', '<path d="M4 20l1-5L16 4l4 4L9 19z"/>'),
    'check': ('#2A8FA3', '<circle cx="12" cy="12" r="8.5"/><path d="M8 12.5l3 3l5-6"/>'),
}
_pixmaps: dict = {}


def pixmap(name: str, size: int = 24) -> QPixmap:
    dark = _current == 'dark'; key = (name, size, dark)
    if key not in _pixmaps:
        from PySide6.QtSvg import QSvgRenderer
        c, body = ICONS[name]
        if dark: c = QColor(c).lighter(140).name()
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="{c}" fill-opacity=".22" stroke="{c}" '
               f'stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round">{body}</svg>')
        pm = QPixmap(size, size); pm.fill(Qt.transparent)
        p = QPainter(pm); QSvgRenderer(QByteArray(svg.encode())).render(p); p.end()
        _pixmaps[key] = pm
    return _pixmaps[key]


def icon(name: str) -> QIcon:
    out = QIcon()
    for n in (16, 20, 24, 32, 48):
        out.addPixmap(pixmap(name, n))
    return out


def counted_icon(name: str, count: int, alert: bool, font: QFont, scale: float = 2.0) -> tuple[QIcon, int]:
    """The icon with a number pill at its right; (icon, width). One or two digits stand beside
    it; from 100 on the pill lies slightly over the icon's edge, with a thin rim in the menu's
    colour, so a glossary of thousands of terms still fits the narrow menu."""
    f = QFont(font); f.setPixelSize(11); f.setBold(True)
    text = f'{count:,}'; w = max(17, QFontMetrics(f).horizontalAdvance(text) + 8)
    x = max(14, min(27, 50 - w)); width = x + w + 1
    pm = QPixmap(int(width * scale), int(24 * scale)); pm.setDevicePixelRatio(scale); pm.fill(Qt.transparent)
    p = QPainter(pm); p.setRenderHint(QPainter.Antialiasing)
    p.drawPixmap(QRect(0, 0, 24, 24), pixmap(name, 48))
    top = 4 if x >= 24 else 1; p.setPen(Qt.NoPen)
    if x < 27:
        p.setCompositionMode(QPainter.CompositionMode_Clear); p.drawRoundedRect(QRectF(x - 1.5, top - 1.5, w + 3, 19), 9.5, 9.5)
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
    p.setBrush(QColor('#C93C45' if alert else colour('ac'))); p.drawRoundedRect(QRectF(x, top, w, 16), 8, 8)
    p.setPen(QColor('#FFFFFF' if alert else colour('on'))); p.setFont(f); p.drawText(QRect(x, top, w, 16), Qt.AlignCenter, text); p.end()
    return QIcon(pm), width


# ---------------------------------------------------------------- styles
QUIET = ('QPushButton,QPushButton:checked{background:transparent;color:{ink};border:1px solid transparent;border-radius:5px;padding:5px 10px;}'
         'QPushButton:hover{background:{sel};} QPushButton:focus{border-color:{edge};} QPushButton:disabled{color:{edge};}')
CARD = 'QFrame#themeCard{background:{paper};border:1px solid {line};border-radius:8px;}'
FIELD = 'padding:5px 10px;background:{pane};border:1px solid {line};border-radius:5px;color:{ink};'
CAPTION = 'color:{sub};font-weight:600;'
CHIP = 'background:{paper};color:{ac};border-radius:9px;padding:2px 10px;font-weight:700;'
TOGGLE = ('QPushButton{background:{paper};color:{sub};border:1px solid {line};border-radius:5px;padding:4px 12px;}'
          'QPushButton:hover{background:{sel};}'
          'QPushButton:checked{background:{sel};color:{ac};border:1px solid {ac};font-weight:bold;}'
          'QPushButton:disabled{background:{pane};color:{edge};border:1px solid {line};}')

APP_CSS = """
QWidget{font-size:13px;color:{ink};}
QMainWindow,QWidget#themeRoot{background:{bg};} QDialog{background:{paper};}
QFrame[settingsCard="true"] QWidget{font-size:12px;}
QToolTip{background:{paper};color:{ink};border:1px solid {edge};padding:4px;}
QMenu{background:{paper};border:1px solid {line};padding:4px;} QMenu::item{padding:6px 24px 6px 12px;border-radius:4px;}
QMenu::item:selected{background:{sel};} QMenu::item:disabled{color:{edge};} QMenu::separator{height:1px;background:{line};margin:4px;}
QPushButton{background:{paper};border:1px solid {edge};border-radius:5px;padding:5px 10px;}
QPushButton:hover{background:{sel};} QPushButton:pressed{background:{line};} QPushButton:focus{border-color:{ac};}
QPushButton:default{background:{ac};color:{on};border-color:{ac};font-weight:600;}
QPushButton:disabled{background:{pane};color:{edge};border-color:{line};}
QPushButton[bottomBar="true"]{padding:3px 8px;}
QPushButton#mainStart{padding:3px 14px;font-weight:700;}
QPushButton#mainStart[role="go"]{background:{ac};color:{on};border-color:{ac};} QPushButton#mainStart[role="go"]:hover{border-color:{ink};}
QPushButton#mainStart[role="stop"]{color:{bad};border-color:{bad};}
QPushButton#mainStart[role="other"]{color:{ac};border-color:{ac};}
QPushButton#mainStart:disabled{background:{line};color:{sub};border-color:{line};}
QPushButton#mainStart[analysisBusy="true"]:disabled{color:{ac};background:{sel};border:1px solid {ac};}
QComboBox,QLineEdit{background:{paper};border:1px solid {edge};border-radius:5px;padding:4px 8px;selection-background-color:{ac};selection-color:{on};}
QComboBox{min-width:90px;padding:4px 6px 4px 8px;} QComboBox:focus,QLineEdit:focus{border-color:{ac};}
QComboBox:disabled,QLineEdit:disabled{background:{pane};color:{edge};border-color:{line};}
QComboBox QLineEdit,QAbstractSpinBox QLineEdit,QTableWidget QLineEdit{border:0;padding:0;}
QComboBox::drop-down{border:0;width:20px;} QComboBox::down-arrow{image:url("@ui@/arrow_{arrow}.png");width:12px;height:12px;}
QComboBox QAbstractItemView{background:{paper};border:1px solid {edge};selection-background-color:{sel};selection-color:{ink};outline:0;}
QPlainTextEdit,QTextEdit{background:{paper};border:1px solid {line};border-radius:6px;padding:5px;selection-background-color:{ac};selection-color:{on};}
QCheckBox{spacing:6px;} QCheckBox:disabled{color:{edge};}
QCheckBox::indicator,QListWidget::indicator,QTableWidget::indicator{width:14px;height:14px;border:1px solid {edge};border-radius:3px;background:{paper};}
QCheckBox::indicator:checked,QListWidget::indicator:checked,QTableWidget::indicator:checked{background:{ac};border-color:{ac};image:url("@ui@/check_{checkmark}.png");}
QCheckBox::indicator:disabled{background:{pane};border-color:{line};} QCheckBox::indicator:checked:disabled{background:{edge};}
QGroupBox{border:1px solid {line};border-radius:7px;margin-top:9px;background:{paper};} QGroupBox::title{subcontrol-origin:margin;left:10px;padding:0 4px;color:{sub};}
QTabWidget::pane{background:{paper};border:1px solid {line};border-radius:8px;}
QTabWidget>QStackedWidget>QWidget{background:{paper};border-radius:7px;}
QTabBar::tab{background:transparent;color:{sub};padding:7px 12px 6px;border:0;border-bottom:3px solid transparent;}
QTabBar::tab:selected{color:{ink};border-bottom-color:{ac};font-weight:bold;} QTabBar::tab:hover:!selected{background:{sel};border-radius:5px;}
QTableWidget{background:{paper};border:1px solid {line};border-radius:6px;selection-background-color:{sel};selection-color:{ink};outline:0;}
QTableWidget QPushButton{border:0;border-radius:4px;background:transparent;color:{bad};padding:0 9px;} QTableWidget QPushButton:hover{background:{sel};}
QTableWidget QComboBox{border:0;border-radius:0;background:transparent;padding:0 4px 0 9px;} QTableWidget QComboBox:hover,QTableWidget QComboBox:focus{background:{sel};}
QTableWidget QComboBox[plainLock="true"]:disabled{background:transparent;color:{ink};} QComboBox[plainLock="true"]::down-arrow:disabled{image:none;}
QHeaderView,QHeaderView::section{background:{pane};}
QListWidget::item{padding:3px 5px;} QListWidget{background:{paper};border:1px solid {line};border-radius:6px;selection-background-color:{sel};selection-color:{ink};}
QProgressBar{border:0;border-radius:5px;background:{sel};text-align:center;color:{ink};} QProgressBar::chunk{background:@green@;border-radius:5px;}
QScrollBar:vertical{background:transparent;width:12px;} QScrollBar::handle:vertical{background:{line};border-radius:4px;min-height:32px;margin:1px 2px;} QScrollBar::handle:vertical:hover{background:{edge};}
QScrollBar:horizontal{background:transparent;height:12px;} QScrollBar::handle:horizontal{background:{line};border-radius:4px;min-width:32px;margin:2px 1px;} QScrollBar::handle:horizontal:hover{background:{edge};}
QScrollBar::add-line,QScrollBar::sub-line{width:0;height:0;} QScrollBar::add-page,QScrollBar::sub-page{background:transparent;}
QWidget#topBar{background:{bg};border-bottom:1px solid {line};} QWidget#sideMenu{background:{bg};border-right:1px solid {line};}
QToolButton#sideItem{border:0;border-left:3px solid transparent;border-radius:8px;padding:6px 0 5px;background:transparent;font-size:12px;}
QToolButton#sideItem:hover{background:{sel};} QToolButton#sideItem:focus:!checked{color:{ac};}
QToolButton#sideItem:checked{background:{paper};border-left-color:{ac};font-weight:700;}
"""


class RowDelegate(QStyledItemDelegate):
    """Cells with room beside the words and one soft line under each row. A cell's own background
    (a marked word) fills it whole; a style sheet for ::item would drop that background."""
    ROOM = 6

    def paint(self, painter, option, index):
        t = THEMES[_current]; brush = index.data(Qt.BackgroundRole); r = option.rect
        if option.state & QStyle.State_Selected: painter.fillRect(r, QColor(t['sel']))
        elif brush is not None: painter.fillRect(r, brush)
        inner = QStyleOptionViewItem(option); inner.rect = r.adjusted(self.ROOM, 0, -self.ROOM, -1)
        inner.state &= ~QStyle.State_HasFocus
        super().paint(painter, inner, index)
        painter.fillRect(r.left(), r.bottom(), r.width(), 1, QColor(t['line']))

    def editorEvent(self, event, model, option, index):
        inner = QStyleOptionViewItem(option); inner.rect = option.rect.adjusted(self.ROOM, 0, -self.ROOM, -1)   # a tick box takes the click where it is drawn
        return super().editorEvent(event, model, inner, index)

    def sizeHint(self, option, index):
        s = super().sizeHint(option, index); s.setWidth(s.width() + 2 * self.ROOM); return s


def table(widget, icon: str = 'doc'):
    """One look for every table: a head washed in the page's icon colour, its words above the
    cells' words, soft lines between the rows only."""
    head = widget.horizontalHeader(); head.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    head.setHighlightSections(False); head.setMinimumHeight(32)
    if not isinstance(widget.itemDelegate(), RowDelegate): widget.setItemDelegate(RowDelegate(widget))
    widget.setShowGrid(False); widget.verticalHeader().setDefaultSectionSize(31)
    style(head, 'QHeaderView{background:{paper};border:0;border-top-left-radius:5px;border-top-right-radius:5px;}'
                'QHeaderView::section{background:{wash:%s};color:{ink};border:0;border-bottom:1px solid {line};padding:6px 9px;font-weight:700;}'
                'QHeaderView::section:first,QHeaderView::section:only-one{border-top-left-radius:5px;}'
                'QHeaderView::section:last,QHeaderView::section:only-one{border-top-right-radius:5px;}' % icon)
    return widget


def app_css() -> str:
    from .config import CONFIG_DIR, RESOURCE_ROOT
    folder = CONFIG_DIR / 'ui'
    if not folder.is_dir():
        folder = RESOURCE_ROOT / 'config' / 'ui'
    css = APP_CSS.replace('@ui@', folder.as_posix()).replace('@green@', BAR_GREEN)
    return fill(css.replace('{arrow}', _current).replace('{checkmark}', 'dark' if _current == 'dark' else 'light'))


def palette() -> QPalette:
    t = THEMES[_current]; pal = QPalette()
    for role, key in ((QPalette.Window, 'bg'), (QPalette.WindowText, 'ink'), (QPalette.Base, 'paper'), (QPalette.AlternateBase, 'pane'),
                      (QPalette.Text, 'ink'), (QPalette.PlaceholderText, 'sub'), (QPalette.Button, 'pane'), (QPalette.ButtonText, 'ink'),
                      (QPalette.BrightText, 'on'), (QPalette.Light, 'paper'), (QPalette.Midlight, 'pane'), (QPalette.Mid, 'line'),
                      (QPalette.Dark, 'edge'), (QPalette.Shadow, 'edge'), (QPalette.Highlight, 'ac'), (QPalette.HighlightedText, 'on'),
                      (QPalette.Link, 'ac'), (QPalette.LinkVisited, 'ac'), (QPalette.ToolTipBase, 'paper'), (QPalette.ToolTipText, 'ink')):
        pal.setColor(QPalette.All, role, QColor(t[key]))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        pal.setColor(QPalette.Disabled, role, QColor(t['edge']))
    for role in (QPalette.Base, QPalette.Button):
        pal.setColor(QPalette.Disabled, role, QColor(t['pane']))
    return pal


def _set_title_bar(hwnd: int, colour: QColor) -> bool:
    """Windows 11 draws the title bar in our colour with white text; Windows 10 keeps its own."""
    import ctypes
    from ctypes import wintypes
    put = ctypes.WinDLL('dwmapi').DwmSetWindowAttribute
    put.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD); put.restype = ctypes.c_long
    def attribute(number, value):
        v = wintypes.DWORD(value); return put(hwnd, number, ctypes.byref(v), ctypes.sizeof(v)) == 0
    ref = lambda c: c.red() | c.green() << 8 | c.blue() << 16        # COLORREF is 0x00BBGGRR
    if not attribute(35, ref(colour)):                               # DWMWA_CAPTION_COLOR
        return False
    attribute(34, ref(colour)); attribute(36, 0xFFFFFF)              # border, title text
    attribute(20, 1)                                                 # white minimise / close signs
    return True


def paint_title_bar(window) -> None:
    """Head of a window in the colour set's own dark tone, over a light body."""
    if sys.platform != 'win32' or QGuiApplication.platformName() != 'windows':
        return
    try:
        if window.isWindow() and window.windowType() in (Qt.Window, Qt.Dialog, Qt.Sheet, Qt.Tool) and not window.windowFlags() & Qt.FramelessWindowHint:
            _set_title_bar(int(window.winId()), QColor(THEMES[_current]['bar']))
    except Exception:
        pass                                                         # only a colour: never in the way of a window


class _TitleBars(QObject):
    def eventFilter(self, obj, event):
        if event.type() == QEvent.Show and isinstance(obj, QWidget) and obj.isWindow():
            paint_title_bar(obj)
        return False


def _watch_windows(app) -> None:
    """Every window from here on gets its title bar when it opens; those already open, now."""
    if getattr(app, '_title_bars', None) is None:
        app._title_bars = _TitleBars(app); app.installEventFilter(app._title_bars)
    for w in app.topLevelWidgets():
        if w.isVisible(): paint_title_bar(w)


def apply(app, name=None) -> None:
    """Put a colour set on the whole app; windows already open change at once."""
    global _current, _applied
    _current = canonical(name if name is not None else saved_theme())
    if app is None or _applied == (id(app), _current):
        return
    if _applied is None:
        app.setStyle('Fusion')            # the same drawing on Windows 10 and 11, and in the tests
        try:
            hints = app.styleHints()
            if hasattr(hints, 'setColorScheme'):      # Qt 6.8+
                hints.setColorScheme(Qt.ColorScheme.Light)
        except Exception:
            pass
    _applied = (id(app), _current)
    app.setPalette(palette()); app.setStyleSheet(app_css()); _watch_windows(app)
    for w in app.allWidgets():
        css = w.property('themeCss')
        if css:
            style(w, css)
        if w.property('themeIcon'):
            set_icon(w, w.property('themeIcon'))


def force_light(app) -> None:
    """Program start: the saved colour set, whatever the Windows dark-mode setting."""
    global _applied
    if _applied: _applied = (0, '')         # put the colours on again even if nothing changed
    apply(app)


_QT_TRANSLATORS: list = []   # kept alive for the whole run (Qt does not own them)


def install_korean_qt(app) -> bool:
    """Qt's own Korean texts for its standard buttons and menus: 예/아니요/확인/취소/저장
    instead of Yes/No/OK/Cancel/Save, and the right-click menu of text boxes
    (실행 취소·잘라내기·복사·붙여넣기…). Without it those stayed English while the app's own
    texts are Korean. qtbase_ko.qm ships with PySide6 and is bundled by PyInstaller."""
    from pathlib import Path
    from PySide6.QtCore import QTranslator, QLibraryInfo
    dirs = []
    try:
        dirs.append(QLibraryInfo.path(QLibraryInfo.TranslationsPath))
    except Exception:
        pass
    try:
        import PySide6
        base = Path(PySide6.__file__).resolve().parent
        dirs += [str(base / 'Qt' / 'translations'), str(base / 'translations')]
    except Exception:
        pass
    if getattr(sys, '_MEIPASS', None):
        dirs.append(os.path.join(sys._MEIPASS, 'PySide6', 'Qt', 'translations'))
    for d in dirs:
        tr = QTranslator(app)
        if d and tr.load('qtbase_ko', d):
            app.installTranslator(tr)
            _QT_TRANSLATORS.append(tr)
            return True
    return False
