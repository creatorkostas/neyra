"""Light and dark dashboard palettes, preserving Neyra's blue actions."""
import re
from PySide6.QtWidgets import QApplication

# Existing light stylesheet colors grouped by their semantic role.
DARK_COLORS = {}
for colors, target in [
    ('#f5f6f9', '#151922'),
    ('#ffffff #fffdf9', '#24262c'),
    ('#fafbff', '#1b1d22'),
    ('#f2f4fb', '#151922'),
    ('#f0f3fc', '#222b3c'),
    ('#bfd4ff', '#395d9a'),
    ('#dceaff', '#243f65'),
    ('#005bbc', '#78b8ff'),
    ('#176ddd', '#75baff'),
    ('#f3f4f7 #f0f2f7 #f6f7f9 #eff0f4', '#232a37'),
    ('#ebecf0 #eeeff2 #ede9e2 #e3e5eb', '#2d3544'),
    ('#dde0e8 #e7e9ee #f1f2f6 #dee2ed #eeeae2 #f0ece4 #dbdfea #ccd2e4', '#364359'),
    ('#ced3e1 #c5cbde', '#43516b'),
    ('#dde0e7 #d3d6e0 #eae6de #eeeae3 #e9eaee #bcc4d9 #dbdee7 #dde0ea', '#46536a'),
    ('#171c2d #1b233c #19223d #19223c #263256 #252323', '#e9edf5'),
    ('#565a6a #686057 #394464 #454c60 #68635d #6c665f #706875', '#bdc8dc'),
    ('#979087 #888078 #646878', '#9aa8bf'),
    ('#d8d3cb #b9b1a6', '#63728b'),
    ('#a23940', '#ffb9bf'), ('#faeaea #f5d9db', '#562e39'),
]:
    DARK_COLORS.update(dict.fromkeys(colors.split(), target))


def current_theme():
    app = QApplication.instance()
    return app.property('neyra_theme') or 'light' if app else 'light'


def color(value):
    return DARK_COLORS.get(value, value) if current_theme() == 'dark' else value


def stylesheet(theme=None):
    if (theme or current_theme()) != 'dark':
        return THEME
    return re.sub(r'#[0-9a-fA-F]{6}', lambda m: DARK_COLORS.get(m[0], m[0]), THEME)


def apply_theme(window, theme):
    theme = 'dark' if theme == 'dark' else 'light'
    QApplication.instance().setProperty('neyra_theme', theme)
    sheet = stylesheet(theme)
    if window.styleSheet() != sheet:  # setting it again would restyle every widget
        window.setStyleSheet(sheet)
    from .ui import icon
    from PySide6.QtWidgets import QPushButton, QLabel, QToolButton
    for widget in window.findChildren(QPushButton):
        name = widget.property('neyra_icon')
        if name:
            tint = "white" if widget.objectName() == "round" else None
            if widget.objectName() == "nav" and widget.isChecked():
                tint = color("#005bbc")
            widget.setIcon(icon(name, color=tint))
    for widget in window.findChildren(QToolButton):
        name = widget.property("neyra_icon")
        if name:
            widget.setIcon(icon(name, 28))
    symbols = {}
    for widget in window.findChildren(QLabel):
        symbol = widget.property("symbol")
        if symbol:
            if symbol not in symbols:
                symbols[symbol] = icon(symbol, 22).pixmap(22, 22)
            widget.setPixmap(symbols[symbol])
        if widget.openExternalLinks():
            # Rich-text anchors use Qt's default blue even on a dark surface.
            template = widget.property("link_template") or widget.text()
            widget.setProperty("link_template", template)
            widget.setText(template.replace("<a ", f'<a style="color: {color("#005bbc")}" '))
    window.update()


THEME = """
QDialog { background: #f5f6f9; color: #171c2d; font-size: 14px; }
QDialog#dashboard { background: transparent; }
QWidget { color: #171c2d; font-size: 14px; }
QLabel { background: transparent; border: none; }
QFrame#surface { background: #fafbff; border: none; border-radius: 16px; }
QFrame#sidebar, QWidget#windowBar { background: transparent; border: none; }
QLabel#heading { font-size: 30px; font-weight: 600; }
QLabel#brand { font-size: 21px; font-weight: 700; color: #1b233c; }
QLabel#muted { color: #565a6a; font-size: 14px; }
QLabel#dateLabel { color: #565a6a; font-size: 12px; letter-spacing: 1px; padding: 14px 0; }
QPushButton { color: #171c2d; background: #ffffff; border: 1px solid #dde0e7; border-radius: 9px; padding: 7px 12px; }
QPushButton:hover { background: #dde0e8; }
QPushButton:pressed { background: #ced3e1; }
QPushButton:disabled { color: #646878; background: #eeeff2; }
QPushButton:focus { border-color: #176ddd; }
QPushButton#nav { border-radius: 20px; background: transparent; border-color: transparent; text-align: left; padding: 12px 18px; font-size: 17px; }
QPushButton#nav:hover, QPushButton#segment:hover, QPushButton#textButton:hover { background: #dde0e8; }
QPushButton#nav:checked { background: #dceaff; color: #005bbc; font-weight: 600; }
QPushButton#segment { background: #f0f3fc; border-color: transparent; border-radius: 19px; padding: 9px 24px; }
QPushButton#segment:checked { background: #dceaff; border-color: transparent; color: #005bbc; }
QPushButton#nav:pressed, QPushButton#segment:pressed, QPushButton#textButton:pressed { background: #ced3e1; }
QPushButton#primary { background: #0067d6; border-color: transparent; color: white; }
QPushButton#primary:hover { background: #0059bd; }
QPushButton#primary:pressed { background: #004899; }
QPushButton#primary:disabled { color: #646878; background: #e3e5eb; }
QPushButton#iconButton { background: transparent; border-color: transparent; padding: 4px; border-radius: 5px; }
QPushButton#iconButton:hover { background: #e7e9ee; }
QPushButton#iconButton:pressed { background: #ced3e1; }
QPushButton::menu-indicator { image: none; width: 0; }
QFrame#summaryCard, QFrame#promoCard { background: #f3f4f7; border: 1px solid #dde0e7; border-radius: 10px; }
QFrame#promoCard { background: #fffdf9; border-radius: 12px; }
QFrame#transcriptRow { background: #ffffff; border: 1px solid #dde0e7; border-radius: 12px; }
QFrame#transcriptRow:hover { background: #f1f2f6; }
QFrame#divider { background: #dde0e7; border: none; }
QFrame#meetingOverview, QFrame#meetingCard, QFrame#meetingEmpty { background: #ffffff; border: 1px solid #dde0e7; border-radius: 16px; }
QFrame#meetingIntro { background: #f0f2f7; border: 1px solid #bcc4d9; border-radius: 12px; }
QPushButton#meetingStart { background: #dee2ed; color: #19223d; padding: 9px 14px; }
QPushButton#meetingStart:hover { background: #c5cbde; }
QPushButton#meetingStart:disabled { background: #eeeff2; color: #646878; }
QPushButton#textButton { background: transparent; color: #005bbc; border-color: transparent; padding: 7px; }
QTabWidget::pane { border: 1px solid #dde0e7; border-radius: 8px; background: #ffffff; }
QTabBar::tab { background: transparent; padding: 9px 10px; border-bottom: 2px solid transparent; }
QTabBar::tab:hover { background: #ebecf0; }
QTabBar::tab:selected { color: #005bbc; border-bottom-color: #0067d6; }
QTabBar::tab:focus { background: #dee2ed; }
QScrollArea, QScrollArea > QWidget > QWidget, QStackedWidget { background: transparent; border: none; }
QScrollBar:vertical { width: 7px; background: transparent; margin: 2px; }
QScrollBar::handle:vertical { background: #d8d3cb; border-radius: 3px; min-height: 35px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QLineEdit, QTextEdit, QPlainTextEdit, QComboBox { background: #ffffff; color: #171c2d; border: 1px solid #d3d6e0; border-radius: 8px; padding: 7px 10px; selection-background-color: #ccd2e4; selection-color: #171c2d; }
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QListWidget:focus, QTableWidget:focus { border-color: #176ddd; }
QTextEdit:read-only { background: #f6f7f9; }
QDateTimeEdit { background: #ffffff; color: #171c2d; border: 1px solid #d3d6e0; border-radius: 8px; padding: 8px; min-height: 22px; }
QDateTimeEdit:focus { border-color: #176ddd; }
QDateTimeEdit { padding-right: 38px; }
QDateTimeEdit::drop-down { subcontrol-origin: padding; subcontrol-position: top right; width: 34px; border: none; background: transparent; }
QDateTimeEdit::down-arrow { image: none; width: 0; height: 0; border: none; }
QComboBox { padding-right: 38px; min-height: 22px; }
QComboBox:hover { border-color: #b9b1a6; }
QComboBox:focus, QComboBox:on { border-color: #176ddd; }
QComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: top right; width: 34px; border: none; background: transparent; }
QComboBox::down-arrow { image: none; width: 0; height: 0; border: none; }
QComboBox QAbstractItemView { background: #ffffff; color: #171c2d; border: 1px solid #d3d6e0; border-radius: 8px; padding: 5px; outline: 0; selection-background-color: #dee2ed; selection-color: #171c2d; }
QComboBox QAbstractItemView::item { min-height: 30px; padding: 3px 8px; border: none; border-radius: 4px; }
QListWidget, QTableWidget { background: #ffffff; color: #171c2d; border: 1px solid #eae6de; border-radius: 9px; outline: 0; }
QListWidget::item { padding: 14px; border-bottom: 1px solid #eeeae3; }
QListWidget::item:selected { background: #dceaff; color: #171c2d; }
QHeaderView::section { color: #565a6a; background: #eff0f4; border: 0; padding: 10px; }
QProgressBar { background: #dbdee7; border: 0; border-radius: 3px; max-height: 6px; min-height: 6px; }
QProgressBar::chunk { background: #0067d6; border-radius: 3px; }
QMenu { background: #ffffff; color: #171c2d; border: 1px solid #dde0e7; padding: 5px; }
QMenu::item { padding: 7px 18px; }
QMenu::item:selected { background: #dceaff; }
QLabel#greeting { font-size: 33px; font-weight: 700; }
QLabel#captureTitle { font-size: 21px; }
QLabel#questionTitle { font-size: 26px; font-weight: 600; }
QLabel#rowTitle, QLabel#homeEntry { font-size: 17px; font-weight: 600; }
QLabel#chartTitle { padding: 12px; color: #565a6a; }
QToolButton { padding: 18px 3px 10px 3px; background: #ffffff; color: #171c2d; border: 1px solid #dde0e7; border-radius: 16px; font-size: 15px; }
QToolButton:hover, QPushButton#settingRow:hover { background: #f0f3fc; }
QToolButton:pressed, QPushButton#settingRow:pressed { background: #dceaff; }
QToolButton#recordButton, QPushButton#round, QPushButton#startMeeting { background: #306df6; color: white; border: 1px solid transparent; }
QPushButton#round:disabled { background: #bfd4ff; }
QPushButton#round { padding: 0; border-radius: 20px; }
QLabel#soundMark { padding: 14px; border-radius: 32px; background: #dceaff; }
QPushButton#startMeeting { padding: 14px 42px; border-radius: 25px; font-size: 16px; }
QToolButton#recordButton:hover, QPushButton#round:hover, QPushButton#startMeeting:hover { background: #215ee1; }
QToolButton#recordButton:pressed, QPushButton#round:pressed, QPushButton#startMeeting:pressed { background: #1043b2; }
QToolButton#recordButton[recording="true"] { background: #bf3035; }
QToolButton#recordButton:disabled { background: #565a6a; }
QPushButton#chip { padding: 13px 10px; border-radius: 15px; font-size: 15px; }
QPushButton#settingRow { min-height: 56px; padding: 0; border: 1px solid transparent; background: transparent; }
QPushButton#settingRow[divider="true"] { border-top-color: #e7e9ee; }
QPushButton#breadcrumb { border: 1px solid transparent; background: transparent; text-align: left; padding: 2px; color: #565a6a; }
QPushButton#breadcrumb:hover { color: #005bbc; }
QToolButton:focus, QPushButton#settingRow:focus, QPushButton#breadcrumb:focus { border-color: #176ddd; }
QToolButton#recordButton:focus, QPushButton#round:focus, QPushButton#startMeeting:focus { border-color: #90ccff; }
QFrame#meetingHero { background: #f0f3fc; border-radius: 22px; }
QFrame#askBar { background: #ffffff; border: 1px solid #d3d6e0; border-radius: 28px; }
QLineEdit#ask { font-size: 16px; border: 1px solid transparent; }
QLineEdit#ask:focus { border-color: #176ddd; }
QProgressBar#modelProgress { background: #dde0ea; min-height: 4px; max-height: 4px; }
QProgressBar#modelProgress::chunk { background: #0067d6; }
QFrame#settingsCard { background: #ffffff; border: 1px solid #dde0e7; border-radius: 14px; }
QLabel#sectionTitle { font-size: 20px; font-weight: 600; }
QLabel#settingStatus { color: #394464; font-size: 12px; }
QPushButton#danger { color: #a23940; background: #faeaea; }
QPushButton#danger:hover { background: #f5d9db; }
QPushButton#danger:pressed { background: #a22631; color: white; }
QPushButton#meetingStart:pressed { background: #ced3e1; }
QPushButton#primary:focus { border-color: #90ccff; }
QPushButton#textButton:disabled { color: #646878; }
QPushButton#nav:focus, QPushButton#segment:focus, QPushButton#textButton:focus, QPushButton#iconButton:focus { border-color: #176ddd; }
QLabel#pastNotes { padding: 10px 0; border-bottom: 2px solid #005bbc; }
QLabel#metric { font-weight: 600; }
QLabel#pairing { background: #ffffff; border: 1px solid #dde0e7; border-radius: 16px; padding: 14px; }
QLabel#keycap { max-height: 20px; background: #dee2ed; color: #263256; border-radius: 6px; padding: 6px 9px; font-size: 12px; }
QFrame#homeCard { background: #ffffff; border: 1px solid #dde0e7; border-radius: 16px; }
QCheckBox { spacing: 9px; padding: 5px 0; border: 1px solid transparent; border-radius: 5px; }
QCheckBox:focus { border-color: #176ddd; }
QCheckBox::indicator { width: 17px; height: 17px; }
"""
