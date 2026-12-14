# -*- coding: utf-8 -*-
"""Look shared with Power EZiUDP: the same theme tokens, service colours and shadows."""

import os

from qgis.PyQt.QtGui import QColor, QPalette
from qgis.PyQt.QtWidgets import QApplication, QGraphicsDropShadowEffect

PLUGIN_DIR = os.path.dirname(__file__)
ACCENT = "#0052a5"

# Service colours – WMS/WMTS/WFS/WCS/ATOM/CSW identical to KIND_COLORS in Power EZiUDP (results_view.py);
# the other kinds do not exist in EZiUDP and got their own colours (coverages purple, tiles blue).
KIND_COLORS = {
    "WMS": "#2e7d32", "WMTS": "#00897b", "WCS": "#5e35b1", "WFS": "#1565c0",
    "ATOM": "#e65100", "CSW": "#6d4c41",
    "OAPIF": "#ad1457", "OAPIT": "#0277bd", "OAPIM": "#827717", "OAPIC": "#8e24aa",
    "XYZ": "#455a64", "VT": "#283593", "PG": "#336791",
}
FALLBACK_KIND_COLOR = "#607d8b"
ERROR_COLOR = "#c62828"

_LIGHT = {
    "@bg_color": "#f8f9fb", "@text_color": "#1f1f1f",
    "@button_bg": "#ffffff", "@button_hover_bg": "#f1f3f6",
    "@button_pressed_bg": "#e8eaed", "@border_color": "#d0d5dd",
    "@input_bg": "#ffffff", "@input_disabled_bg": "#f0f0f0",
    "@selection_bg": "#e1f0ff", "@selection_text": "#0052a5",
    "@header_bg": "#f8f9fb", "@scrollbar_handle": "#cdcdcd",
    "@alt_row_bg": "#f8f9fb", "@muted_color": "#6b7280",
}
_DARK = {
    "@bg_color": "#1e1f22", "@text_color": "#e8eaed",
    "@button_bg": "#1e1f22", "@button_hover_bg": "#34363b",
    "@button_pressed_bg": "#3b3e44", "@border_color": "#44474f",
    "@input_bg": "#2b2d31", "@input_disabled_bg": "#3c3f41",
    "@selection_bg": "#0052a5", "@selection_text": "#ffffff",
    "@header_bg": "#2b2d31", "@scrollbar_handle": "#4e5254",
    "@alt_row_bg": "#26282c", "@muted_color": "#9aa0a6",
}


def is_dark():
    return QApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128


def tokens():
    dark = is_dark()
    t = dict(_DARK if dark else _LIGHT)
    plugin_dir = PLUGIN_DIR.replace("\\", "/")
    t["@arrow_icon"] = f"{plugin_dir}/icons/chevron_{'light' if dark else 'dark'}.svg"
    t["@arrow_up_icon"] = f"{plugin_dir}/icons/chevron_up_{'light' if dark else 'dark'}.svg"
    t["@link_color"] = "#7fb3ff" if dark else "#1f5fbf"
    return t


def stylesheet():
    with open(os.path.join(PLUGIN_DIR, "style.qss"), encoding="utf-8") as f:
        qss = f.read()
    # longer tokens first, so that e.g. @button_bg does not eat @button_bg_hover
    for key, value in sorted(tokens().items(), key=lambda kv: -len(kv[0])):
        qss = qss.replace(key, value)
    return qss


def apply(widget):
    widget.setStyleSheet(stylesheet())


def add_shadow(widget):
    """Subtle drop shadow, as in Power EZiUDP."""
    shadow = QGraphicsDropShadowEffect(widget)
    shadow.setBlurRadius(15)
    shadow.setXOffset(0)
    shadow.setYOffset(4)
    shadow.setColor(QColor(0, 0, 0, 40))
    widget.setGraphicsEffect(shadow)


def kind_color(kind):
    return KIND_COLORS.get(kind, FALLBACK_KIND_COLOR)


def pill_style(kind, state):
    """Protocol pills styled like the EZiUDP chips (rounded, bold white text)."""
    t = tokens()
    base = "QToolButton{border-radius:9px;padding:2px 10px;font-weight:bold;font-size:11px;"
    if state == "ok":
        c = kind_color(kind)
        return (base + f"background:{t['@input_bg']};color:{c};border:1px solid {c};}}"
                f"QToolButton:checked{{background:{c};color:white;border:1px solid {c};}}"
                f"QToolButton:hover{{border:1px solid {ACCENT};}}")
    if state == "error":
        return (base + f"background:transparent;color:{ERROR_COLOR};"
                f"border:1px dashed {ERROR_COLOR};font-weight:normal;}}")
    return (base + f"background:transparent;color:{t['@muted_color']};"
            f"border:1px dashed {t['@border_color']};font-weight:normal;}}")
