# -*- coding: utf-8 -*-
"""Small widgets shared by the results dock and the service tab."""

from qgis.PyQt.QtCore import QPoint, QRect, QSize
from qgis.PyQt.QtWidgets import QLabel, QFrame, QLayout, QWidgetItem

from . import theme


class FlowLayout(QLayout):
    """Wraps widgets into new lines (Qt 'Flow Layout' example, as in Power EZiUDP)."""

    def __init__(self, parent=None, spacing=6):
        super().__init__(parent)
        self._items = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def insertWidget(self, index, widget):
        self.addChildWidget(widget)
        self._items.insert(index, QWidgetItem(widget))
        self.invalidate()

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self):
        hints = [i.sizeHint() for i in self._visible()]
        if not hints:
            return QSize(0, 0)
        return QSize(sum(h.width() for h in hints) + self._spacing * (len(hints) - 1),
                     max(h.height() for h in hints))

    def minimumSize(self):
        size = QSize()
        for item in self._visible():
            size = size.expandedTo(item.minimumSize())
        return size

    def _visible(self):
        return [i for i in self._items if i.widget() is None or not i.widget().isHidden()]

    def _do_layout(self, rect, test_only):
        x, y, line_h = rect.x(), rect.y(), 0
        for item in self._visible():
            hint = item.sizeHint()
            if x + hint.width() > rect.right() + 1 and line_h > 0:
                x, y, line_h = rect.x(), y + line_h + self._spacing, 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._spacing
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y()


def badge(kind, text=None):
    label = QLabel(text or kind)
    label.setStyleSheet(f"QLabel {{ background: {theme.kind_color(kind)}; color: white; border-radius: 8px;"
                        " padding: 1px 8px; font-weight: bold; }")
    label.setFixedHeight(18)
    return label


def separator():
    line = QFrame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setStyleSheet("color: rgba(128,128,128,80);")
    return line
