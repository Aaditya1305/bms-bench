"""Visual tokens (PinguIn :root, plus a dark set) applied to Qt and pyqtgraph."""
from __future__ import annotations

import pyqtgraph as pg
from PySide6 import QtGui, QtWidgets

TOKENS = {
    "light": {
        "bg": "#eef2f7", "panel": "#ffffff", "panel2": "#f1f5f9", "line": "#d3dce8",
        "text": "#142033", "muted": "#52627a", "faint": "#66768e", "accent": "#0a74b9",
        "on_accent": "#ffffff", "ok": "#15803d", "warn": "#b45309", "bad": "#dc2626", "info": "#6d28d9",
        "ok_bg": "#dcfce7", "warn_bg": "#fef3c7", "bad_bg": "#fee2e2", "info_bg": "#ede9fe",
        "b1": "#1f6fe0", "b2": "#d9480f", "soc": "#16a34a", "temp": "#475569",
        "grid": (60, 80, 110, 36), "tooltip_bg": "#172033", "tooltip_text": "#ffffff",
    },
    "dark": {
        "bg": "#0f1720", "panel": "#16202b", "panel2": "#1d2935", "line": "#2b3a4a",
        "text": "#e6edf5", "muted": "#a3b1c2", "faint": "#8394a8", "accent": "#4aa8e8",
        "on_accent": "#0f1720", "ok": "#4ade80", "warn": "#fbbf24", "bad": "#f87171", "info": "#a78bfa",
        "ok_bg": "#14331f", "warn_bg": "#3a2a0a", "bad_bg": "#3b1515", "info_bg": "#2a1f45",
        "b1": "#5b9dff", "b2": "#ff7a3d", "soc": "#22c55e", "temp": "#94a3b8",
        "grid": (200, 215, 235, 30), "tooltip_bg": "#0b1118", "tooltip_text": "#e6edf5",
    },
}

_current = dict(TOKENS["light"])
_name = "light"


def tok(key: str):
    return _current[key]


def theme_name() -> str:
    return _name


def battery_colour(b: int) -> str:
    return _current["b1" if b == 1 else "b2"]


def level_colours(level: str) -> tuple[str, str]:
    """(foreground, background) for a status level: ok, warn, bad, info, ''."""
    if level in ("ok", "warn", "bad", "info"):
        return _current[level], _current[level + "_bg"]
    return _current["muted"], _current["panel2"]


def qss() -> str:
    t = _current
    return f"""
    QWidget {{ color: {t['text']}; font-family: "Segoe UI"; font-size: 10pt; }}
    QMainWindow, QDialog {{ background: {t['bg']}; }}
    QFrame#card {{ background: {t['panel']}; border: 1px solid {t['line']}; border-radius: 12px; }}
    QFrame#toolbar, QFrame#statusrow {{ background: {t['panel']}; border-bottom: 1px solid {t['line']}; }}
    QLabel#muted, QLabel.muted {{ color: {t['muted']}; }}
    QLabel#cardtitle {{ color: {t['muted']}; font-size: 8pt; font-weight: 700; letter-spacing: 1px; }}
    QLabel#big {{ font-size: 18pt; font-weight: 600; }}
    QLabel#mono {{ font-family: "Cascadia Mono", Consolas, monospace; }}
    QTabWidget::pane {{ border: 1px solid {t['line']}; border-radius: 10px; background: {t['panel']}; top: -1px; }}
    QTabBar::tab {{ background: {t['panel2']}; color: {t['muted']}; padding: 7px 16px; border: 1px solid {t['line']};
                   border-bottom: none; border-top-left-radius: 8px; border-top-right-radius: 8px; margin-right: 2px;
                   font-weight: 600; }}
    QTabBar::tab:selected {{ background: {t['panel']}; color: {t['accent']}; }}
    QPushButton {{ background: {t['panel2']}; border: 1px solid {t['line']}; border-radius: 8px; padding: 5px 12px; }}
    QPushButton:hover {{ border-color: {t['accent']}; }}
    QPushButton:checked {{ background: {t['accent']}; color: {t['on_accent']}; border-color: {t['accent']}; }}
    QPushButton#accent {{ background: {t['accent']}; color: {t['on_accent']}; border-color: {t['accent']}; font-weight: 700; }}
    QPushButton#danger {{ background: {t['bad_bg']}; color: {t['bad']}; border-color: {t['bad']}; font-weight: 700; }}
    QPushButton:disabled {{ color: {t['faint']}; }}
    QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox, QDateTimeEdit {{ background: {t['panel2']};
                   border: 1px solid {t['line']}; border-radius: 8px; padding: 4px 8px; }}
    QTableView, QListWidget, QTreeWidget, QPlainTextEdit, QTextBrowser {{ background: {t['panel']};
                   alternate-background-color: {t['panel2']}; border: 1px solid {t['line']}; border-radius: 8px;
                   gridline-color: {t['line']}; selection-background-color: {t['accent']};
                   selection-color: {t['on_accent']}; }}
    QHeaderView::section {{ background: {t['panel2']}; color: {t['muted']}; border: none;
                   border-bottom: 1px solid {t['line']}; padding: 5px 8px; font-weight: 700; }}
    QToolTip {{ background: {t['tooltip_bg']}; color: {t['tooltip_text']}; border: 1px solid {t['line']}; }}
    QProgressBar {{ background: {t['panel2']}; border: 1px solid {t['line']}; border-radius: 6px; height: 10px;
                   text-align: center; }}
    QProgressBar::chunk {{ background: {t['accent']}; border-radius: 6px; }}
    """


def apply_theme(app: QtWidgets.QApplication, name: str) -> None:
    global _name
    _name = name if name in TOKENS else "light"
    _current.clear()
    _current.update(TOKENS[_name])
    pal = app.palette()
    for role, key in ((QtGui.QPalette.Window, "bg"), (QtGui.QPalette.Base, "panel"),
                      (QtGui.QPalette.AlternateBase, "panel2"), (QtGui.QPalette.Text, "text"),
                      (QtGui.QPalette.WindowText, "text"), (QtGui.QPalette.Button, "panel2"),
                      (QtGui.QPalette.ButtonText, "text"), (QtGui.QPalette.Highlight, "accent"),
                      (QtGui.QPalette.HighlightedText, "on_accent")):
        pal.setColor(role, QtGui.QColor(_current[key]))
    app.setPalette(pal)
    app.setStyleSheet(qss())
    pg.setConfigOptions(antialias=True, background=_current["panel"], foreground=_current["muted"])
