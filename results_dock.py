# -*- coding: utf-8 -*-
"""Results dock in the Power EZiUDP style: protocol pills, a card list with service chips,
a details panel for the selected card and a Settings tab."""

import html

from qgis.PyQt.QtCore import (
    Qt, QAbstractListModel, QEvent, QModelIndex, QRect, QSize, QSortFilterProxyModel,
    QTimer, QUrl, pyqtSignal,
)
from qgis.PyQt.QtGui import QColor, QDesktopServices, QFont, QFontMetrics, QPainter, QPen, QPalette
from qgis.PyQt.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDockWidget, QFormLayout, QFrame,
    QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListView, QMenu, QPushButton,
    QScrollArea, QSizePolicy, QSpinBox, QSplitter, QStyle, QStyledItemDelegate, QTabWidget,
    QToolButton, QVBoxLayout, QWidget,
)
from qgis.core import QgsApplication
from qgis.gui import QgsAuthConfigSelect, QgsFileWidget

from . import settings as S
from . import theme
from .capabilities_parser import (
    ATOM, CSW, PG, PROTOCOLS, PROTOCOL_LABELS, RASTER_PROTOCOLS,
    WMS, WMTS, WCS, WFS, OAPIF, OAPIT, OAPIM, OAPIC, XYZ, VT, merge_key,
)
from .i18n import tr
from .prober import ATOM_P, CSW_P, OAPI, PG_P, RAW, TILES
from .service_tab import SAVEABLE, ServiceTab
from .widgets import FlowLayout, badge, separator

ROLE_ROW = Qt.ItemDataRole.UserRole + 1
CHIP_HEIGHT = 20
DEFAULT_ORDER = (WMS, WMTS, WFS, OAPIF, OAPIT, VT, XYZ, OAPIM, PG, WCS, OAPIC, ATOM, CSW)
# CSW link kind -> toolbar mode used when the link is opened in Power OGC
LINK_MODES = {"WMS": "WMS", "WMTS": "WMTS", "WFS": "WFS", "WCS": "WCS", "CSW": CSW_P,
              "ATOM": ATOM_P, "OGC API": OAPI, "XYZ": TILES}
LINK_COLORS = {"OGC API": "OAPIF"}


def _kind(proto, layer=None):
    if proto == ATOM:
        return tr("files")
    if proto == CSW:
        return tr("metadata")
    if proto == PG and layer is not None and layer.links.get("kind") == "table":
        return tr("table")
    return tr("raster") if proto in RASTER_PROTOCOLS or (
        proto == PG and layer is not None and layer.links.get("kind") == "raster") else tr("vector")


def _probe_label(key):
    return {OAPI: "OGC API", RAW: tr("Address"), TILES: tr("Tiles"), PG_P: "PostgreSQL",
            ATOM_P: "ATOM", CSW_P: "CSW"}.get(key, PROTOCOL_LABELS.get(key, key))


def _icon(name):
    return QgsApplication.getThemeIcon(name)


def _pos(event):
    return event.position().toPoint() if hasattr(event, "position") else event.pos()


def _open(url):
    QDesktopServices.openUrl(QUrl(url))


def _short(url, limit=70):
    u = url.split("://", 1)[-1]
    return u if len(u) <= limit else u[:limit - 1] + "…"


# =========================================================================== model

class Row:
    __slots__ = ("key", "title", "name", "abstract", "layers", "order")

    def __init__(self, key, layer, order):
        self.key, self.title, self.name = key, layer.title or layer.name, layer.name
        self.abstract, self.layers, self.order = layer.abstract, {}, order

    @property
    def protocols(self):
        return [p for p in PROTOCOLS if p in self.layers]

    def chips(self):
        """[(chip id, label, colour kind, filled)] – CSW records show their service links (outlined)."""
        out = [(p, p, p, True) for p in self.protocols if p != CSW]
        rec = self.layers.get(CSW)
        if rec is not None:
            out.append((CSW, "CSW", CSW, True))
            for i, (kind, _url, _n) in enumerate(rec.links.get("services", [])):
                if kind != "WWW":
                    out.append((f"link:{i}", kind, LINK_COLORS.get(kind, kind), False))
        return out


class RowModel(QAbstractListModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = []
        self.by_key = {}
        self.short_index = {}

    def clear(self):
        self.beginResetModel()
        self.rows, self.by_key, self.short_index = [], {}, {}
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self.rows):
            return None
        row = self.rows[index.row()]
        if role == ROLE_ROW:
            return row
        if role == Qt.ItemDataRole.DisplayRole:
            return row.title
        if role == Qt.ItemDataRole.ToolTipRole:
            return "\n".join(x for x in (row.title, row.name, (row.abstract or "")[:300]) if x)
        return None

    def _find(self, name, protocol):
        """Exact name first ('ws:roads'), then the short name ('roads'); CSW records never merge."""
        if protocol == CSW:
            return None
        exact = name.lower()
        if exact in self.by_key and protocol not in self.by_key[exact].layers:
            return self.by_key[exact]
        for key in self.short_index.get(merge_key(name), []):
            row = self.by_key[key]
            if protocol not in row.layers and CSW not in row.layers:
                return row
        return None

    def add_result(self, result):
        changed, new = [], []
        for layer in result.layers:
            row = self._find(layer.name, result.protocol)
            if row is None:
                key = layer.name.lower() if result.protocol != CSW else f"csw:{layer.name}"
                if key in self.by_key:
                    key = f"{key}#{result.protocol}#{len(self.by_key)}"
                row = Row(key, layer, len(self.rows) + len(new))
                self.by_key[key] = row
                self.short_index.setdefault(merge_key(layer.name), []).append(key)
                new.append(row)
            else:
                changed.append(row)
            row.layers[result.protocol] = layer
        if new:
            self.beginInsertRows(QModelIndex(), len(self.rows), len(self.rows) + len(new) - 1)
            self.rows.extend(new)
            self.endInsertRows()
        for row in changed:
            i = self.index(self.rows.index(row))
            self.dataChanged.emit(i, i)

    def remove_protocol(self, protocol):
        self.beginResetModel()
        for row in self.rows:
            row.layers.pop(protocol, None)
        self.rows = [r for r in self.rows if r.layers]
        self.by_key = {r.key: r for r in self.rows}
        self.short_index = {}
        for r in self.rows:
            self.short_index.setdefault(merge_key(r.name), []).append(r.key)
        self.endResetModel()


class RowFilter(QSortFilterProxyModel):
    SORT_KEYS = ("order", "title", "name")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.tokens = []
        self.protocols = set(PROTOCOLS)
        self.sort_key = "order"

    def set_text(self, text):
        self.tokens = [t for t in text.lower().split() if t]
        self.invalidateFilter()

    def set_protocols(self, protocols):
        self.protocols = set(protocols)
        self.invalidateFilter()

    def set_sort_key(self, key):
        self.sort_key = key
        self.invalidate()
        self.sort(0, Qt.SortOrder.AscendingOrder)

    def filterAcceptsRow(self, source_row, parent):
        row = self.sourceModel().rows[source_row]
        if not set(row.layers) & self.protocols:
            return False
        if not self.tokens:
            return True
        hay = " ".join((row.title, row.name, row.abstract or "")).lower()
        return all(t in hay for t in self.tokens)

    def lessThan(self, left, right):
        a = self.sourceModel().rows[left.row()]
        b = self.sourceModel().rows[right.row()]
        if self.sort_key == "order":
            return a.order < b.order
        return getattr(a, self.sort_key).lower() < getattr(b, self.sort_key).lower()


# =========================================================================== card delegate

class CardDelegate(QStyledItemDelegate):
    """Card like in Power EZiUDP: bold title, muted second line, coloured service chips."""
    chipClicked = pyqtSignal(QModelIndex, str)

    def __init__(self, view):
        super().__init__(view)
        self.view = view

    @staticmethod
    def _inner(rect):
        return rect.adjusted(6, 3, -6, -3)

    @staticmethod
    def _chip_font(base):
        f = QFont(base)
        f.setPointSizeF(max(7.0, base.pointSizeF() - 1))
        f.setBold(True)
        return f

    def _layout(self, option):
        bold = QFont(option.font)
        bold.setBold(True)
        line_h = QFontMetrics(bold).height()
        fm_h = QFontMetrics(option.font).height()
        top = self._inner(option.rect).top() + 7
        y2 = top + line_h + 2
        return {"top": top, "y2": y2, "chip_y": y2 + fm_h + 5,
                "height": 3 + 7 + line_h + 2 + fm_h + 5 + CHIP_HEIGHT + 7 + 3}

    def sizeHint(self, option, index):
        return QSize(120, self._layout(option)["height"])

    def _chips(self, option, index):
        row = index.data(ROLE_ROW)
        if row is None:
            return []
        fm = QFontMetrics(self._chip_font(option.font))
        inner = self._inner(option.rect)
        x, y = inner.left() + 10, self._layout(option)["chip_y"]
        out = []
        for cid, label, color_kind, filled in row.chips():
            w = fm.horizontalAdvance(label) + 16
            if x + w > inner.right() - 8:
                break
            out.append((QRect(x, y, w, CHIP_HEIGHT), cid, label, color_kind, filled))
            x += w + 6
        return out

    def paint(self, painter, option, index):
        row = index.data(ROLE_ROW)
        if row is None:
            return
        pal = option.palette
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        inner = self._inner(option.rect)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        hl = QColor(theme.ACCENT)
        if selected:
            fill = QColor(hl)
            fill.setAlpha(40)
            border = hl
        else:
            fill = pal.color(QPalette.ColorRole.AlternateBase) if hover else pal.color(QPalette.ColorRole.Base)
            border = pal.color(QPalette.ColorRole.Mid)
        painter.setPen(QPen(border, 1.5 if selected else 1))
        painter.setBrush(fill)
        painter.drawRoundedRect(inner, 6, 6)

        text_color = pal.color(QPalette.ColorRole.Text)
        muted = QColor(text_color)
        muted.setAlpha(150)
        geo = self._layout(option)
        top, x = geo["top"], inner.left() + 10

        small = QFont(option.font)
        small.setPointSizeF(max(7.0, option.font.pointSizeF() - 1))
        fm_small = QFontMetrics(small)
        ident = row.name if row.name.lower() != row.title.lower() and CSW not in row.layers else ""
        ident = fm_small.elidedText(ident, Qt.TextElideMode.ElideMiddle, max(60, inner.width() // 3))
        id_w = fm_small.horizontalAdvance(ident) if ident else 0
        bold = QFont(option.font)
        bold.setBold(True)
        fm_bold = QFontMetrics(bold)
        line_h = fm_bold.height()
        if ident:
            painter.setFont(small)
            painter.setPen(muted)
            painter.drawText(QRect(inner.right() - 10 - id_w, top, id_w, line_h),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, ident)

        painter.setFont(bold)
        painter.setPen(text_color)
        name_w = max(20, inner.right() - 18 - id_w - x)
        painter.drawText(QRect(x, top, name_w, line_h), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         fm_bold.elidedText(row.title, Qt.TextElideMode.ElideRight, name_w))

        painter.setFont(option.font)
        painter.setPen(muted)
        fm = QFontMetrics(option.font)
        second = self._second_line(row)
        w2 = inner.width() - 20
        painter.drawText(QRect(inner.left() + 10, geo["y2"], w2, fm.height()),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         fm.elidedText(second, Qt.TextElideMode.ElideRight, w2))

        painter.setFont(self._chip_font(option.font))
        for rect, _cid, label, color_kind, filled in self._chips(option, index):
            color = QColor(theme.kind_color(color_kind))
            painter.setPen(QPen(color, 1))
            painter.setBrush(color if filled else pal.color(QPalette.ColorRole.Base))
            painter.drawRoundedRect(rect, CHIP_HEIGHT // 2, CHIP_HEIGHT // 2)
            painter.setPen(QColor("#ffffff") if filled else color)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)
        painter.restore()

    @staticmethod
    def _second_line(row):
        rec = row.layers.get(CSW)
        if rec is not None:
            return " · ".join(x for x in (rec.meta.get("organisation"), rec.meta.get("type")) if x)
        pgl = row.layers.get(PG)
        if pgl is not None:
            return " · ".join(x for x in (pgl.meta.get("geometry"), pgl.abstract) if x)
        return " ".join((row.abstract or "").split())[:300]

    def editorEvent(self, event, model, option, index):
        etype = event.type()
        if etype in (QEvent.Type.MouseButtonRelease, QEvent.Type.MouseMove):
            pos = _pos(event)
            hit = next((cid for rect, cid, *_ in self._chips(option, index) if rect.contains(pos)), None)
            if etype == QEvent.Type.MouseMove:
                self.view.viewport().setCursor(
                    Qt.CursorShape.PointingHandCursor if hit else Qt.CursorShape.ArrowCursor)
                return False
            if hit and event.button() == Qt.MouseButton.LeftButton:
                self.chipClicked.emit(index, hit)
                return True
        return super().editorEvent(event, model, option, index)


# =========================================================================== details panel

def row_bbox(row):
    """WGS84 extent (W, S, E, N) of a card – the first valid one among its services."""
    for p in DEFAULT_ORDER:
        layer = row.layers.get(p)
        b = layer.wgs84_bbox if layer is not None else None
        if b and len(b) == 4 and b[0] < b[2] and b[1] < b[3] and -181 <= b[0] and b[2] <= 181:
            return tuple(b)
    return None


class DetailsPanel(QScrollArea):
    def __init__(self, dock):
        super().__init__(dock)
        self.dock = dock
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setObjectName("powerOgcDetails")
        self.setMinimumWidth(260)
        self._sections = {}
        self.row = None
        self.show_empty()

    def show_empty(self, text=None):
        self.row = None
        self._sections = {}
        label = QLabel(text or tr("Select a layer to see its services and details."))
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setWordWrap(True)
        label.setObjectName("mutedLabel")
        label.setStyleSheet("padding: 24px;")
        self.setWidget(label)

    def set_row(self, row):
        self.row = row
        self._sections = {}
        content = QWidget()
        content.setObjectName("powerOgcDetailsContent")
        lay = QVBoxLayout(content)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(6)

        title = QLabel(f"<span style='font-size:11pt; font-weight:600'>{html.escape(row.title)}</span>")
        title.setWordWrap(True)
        title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(title)
        head = QHBoxLayout()
        if row.name and row.name != row.title and CSW not in row.layers:
            ident = QLabel(f"<code>{html.escape(row.name)}</code>")
            ident.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            head.addWidget(ident)
        bbox = row_bbox(row)
        if bbox:
            zoom = QPushButton(_icon("/mActionZoomToLayer.svg"), tr("Zoom to extent"))
            zoom.setToolTip(tr("Zoom the map to the extent declared by the service:\n{bbox}").format(
                bbox=", ".join(f"{v:.4f}" for v in bbox)))
            zoom.clicked.connect(lambda _=False, b=bbox: self.dock.zoomRequested.emit(b))
            head.addWidget(zoom)
        head.addStretch()
        lay.addLayout(head)
        if row.abstract:
            ab = QLabel(html.escape(row.abstract[:1200]).replace("\n", "<br>"))
            ab.setWordWrap(True)
            ab.setObjectName("mutedLabel")
            ab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            lay.addWidget(ab)

        for proto in row.protocols:
            lay.addWidget(separator())
            if proto == CSW:
                self._csw_section(lay, row.layers[CSW])
            else:
                self._service_section(lay, proto, row.layers[proto])
        lay.addWidget(separator())
        lay.addWidget(self._metadata(row))
        lay.addStretch()
        self.setWidget(content)

    def _service_section(self, lay, proto, layer):
        service = self.dock.services.get(proto)
        header = QLabel(f"<b>{html.escape(PROTOCOL_LABELS[proto])}</b> "
                        f"<span style='color:gray'>({_kind(proto, layer)})</span>")
        lay.addWidget(header)
        self._sections[proto] = header
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(14, 0, 0, 0)
        h.addWidget(badge(proto))
        info = service.url if service else ""
        if proto == PG:
            info = layer.meta.get("geometry", "")
        url_label = QLabel(html.escape(_short(info, 70)))
        url_label.setToolTip(info)
        url_label.setMinimumWidth(40)
        url_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        url_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        h.addWidget(url_label, 1)
        if proto == ATOM:
            b = QPushButton(tr("Files…"))
            b.setToolTip(tr("Browse, download and add the files of this data set"))
            b.clicked.connect(lambda _=False, k=self.row.key: self.dock.atomRequested.emit(k))
        else:
            b = QPushButton(tr("Add"))
            b.setToolTip(tr("Add „{name}” as {proto}").format(name=layer.name, proto=PROTOCOL_LABELS[proto]))
            b.clicked.connect(lambda _=False, p=proto, k=self.row.key: self.dock.addRequested.emit(p, [k]))
        h.addWidget(b)
        more = QToolButton()
        more.setText("⋯")
        more.setToolTip(tr("More: copy addresses, open in the browser…"))
        more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(more)
        if service:
            menu.addAction(tr("Service parameters"), lambda p=proto: self.dock.show_service(p))
            if proto in SAVEABLE:
                menu.addAction(tr("Save in QGIS…"), lambda p=proto: self.dock.saveRequested.emit(p))
        menu.addAction(tr("Copy layer name"), lambda n=layer.name: QApplication.clipboard().setText(n))
        if service and proto != PG:
            menu.addAction(tr("Copy service address"), lambda u=service.url: QApplication.clipboard().setText(u))
            menu.addAction(tr("Open GetCapabilities / description in the browser"),
                           lambda u=service.capabilities_url: _open(u))
        more.setMenu(menu)
        h.addWidget(more)
        lay.addWidget(row)

    def _csw_section(self, lay, rec):
        header = QLabel(f"<b>{tr('Services from the catalogue')}</b>")
        lay.addWidget(header)
        self._sections[CSW] = header
        services = rec.links.get("services", [])
        if not services:
            none = QLabel(tr("The record has no service addresses."))
            none.setObjectName("mutedLabel")
            lay.addWidget(none)
        for i, (kind, url, _name) in enumerate(services):
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(14, 0, 0, 0)
            h.addWidget(badge(LINK_COLORS.get(kind, kind), kind))
            ul = QLabel(html.escape(_short(url, 70)))
            ul.setToolTip(url)
            ul.setMinimumWidth(40)
            ul.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            ul.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            h.addWidget(ul, 1)
            if kind == "WWW":
                b = QPushButton(tr("Open"))
                b.clicked.connect(lambda _=False, u=url: _open(u))
            else:
                b = QPushButton(tr("Load in Power OGC"))
                b.setToolTip(tr("Probe this service and list its layers"))
                b.clicked.connect(lambda _=False, u=url, k=kind: self.dock.openRequested.emit(u, LINK_MODES.get(k) or ""))
            h.addWidget(b)
            self._sections[f"link:{i}"] = row
            lay.addWidget(row)
        fid = rec.meta.get("file_id")
        if fid and self.dock.services.get(CSW):
            from .sources import csw_record_url
            link = QPushButton(tr("Full metadata record (XML)"))
            link.setObjectName("linkButton")
            link.clicked.connect(lambda _=False, u=csw_record_url(self.dock.services[CSW].url, fid): _open(u))
            lay.addWidget(link)

    def _metadata(self, row):
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        toggle = QToolButton()
        toggle.setCheckable(True)
        toggle.setObjectName("sectionToggle")
        body = QWidget()
        grid = QGridLayout(body)
        grid.setContentsMargins(14, 2, 0, 2)
        crs, bbox, meta = [], None, {}
        for layer in row.layers.values():
            crs += [c for c in layer.crs if c not in crs]
            bbox = bbox or layer.wgs84_bbox
            meta.update({k: v for k, v in layer.meta.items() if v})
        rows = [
            (tr("Name"), row.name),
            (tr("Coordinate systems"), ", ".join(crs[:12]) + (" …" if len(crs) > 12 else "")),
            (tr("Extent (W, S, E, N)"), ", ".join(f"{v:.4f}" for v in bbox) if bbox else ""),
            (tr("Organisation"), meta.get("organisation", "")),
            (tr("E-mail"), meta.get("email", "")),
            (tr("Type"), " / ".join(x for x in (meta.get("type"), meta.get("service_type")) if x)),
            (tr("Date"), meta.get("date") or meta.get("updated", "")),
            (tr("Keywords"), ", ".join(meta.get("keywords", []))),
            (tr("Vector tile layers"), ", ".join(x for x in meta.get("layers", []) if x)),
            (tr("Geometry"), meta.get("geometry", "") if PG in row.layers else ""),
            (tr("Primary key"), meta.get("pk", "")),
            (tr("Data set namespace"), meta.get("namespace", "")),
        ]
        r = 0
        for label, value in rows:
            if not value:
                continue
            key = QLabel(f"<span style='color:gray'>{html.escape(label)}:</span>")
            key.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            val = QLabel(html.escape(str(value)))
            val.setWordWrap(True)
            val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(key, r, 0)
            grid.addWidget(val, r, 1)
            r += 1
        grid.setColumnStretch(1, 1)

        def apply(checked):
            toggle.setText(("▾ " if checked else "▸ ") + tr("Details"))
            body.setVisible(checked)
            S.set("details_expanded", checked) if "details_expanded" in S.DEFAULTS else None

        toggle.toggled.connect(apply)
        expanded = bool(S.get("details_expanded")) if "details_expanded" in S.DEFAULTS else True
        toggle.setChecked(expanded)
        apply(expanded)
        v.addWidget(toggle)
        v.addWidget(body)
        return box

    def scroll_to(self, section):
        widget = self._sections.get(section)
        if widget is not None:
            QTimer.singleShot(0, lambda: self.ensureWidgetVisible(widget, 0, 30))


# =========================================================================== settings tab

class SettingsTab(QScrollArea):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("powerOgcSettings")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        w = QWidget()
        w.setObjectName("powerOgcSettingsContent")
        v = QVBoxLayout(w)
        v.setContentsMargins(8, 8, 8, 8)

        g = self._group(v, tr("Connection"))
        self.auth = QgsAuthConfigSelect(w)
        self.auth.setConfigId(S.get("authcfg"))
        self.auth.selectedConfigIdChanged.connect(lambda cid: S.set("authcfg", cid))
        g.addRow(tr("Authentication:"), self.auth)
        g.addRow(tr("Probe timeout:"), self._spin("timeout", 2, 120, " s"))

        g = self._group(v, tr("WFS / OGC API Features"))
        paging = QComboBox(w)
        for label, value in ((tr("As in GetCapabilities"), "default"), (tr("Enabled"), "on"), (tr("Disabled"), "off")):
            paging.addItem(label, value)
        paging.setCurrentIndex(max(0, paging.findData(S.get("wfs_paging"))))
        paging.currentIndexChanged.connect(lambda _i: S.set("wfs_paging", paging.currentData()))
        paging.setToolTip(tr("Paging of GetFeature requests (WFS 2.0 / OGC API). "
                             "Default follows what the server declares in GetCapabilities."))
        g.addRow(tr("Paging:"), paging)
        g.addRow(tr("Features per page:"), self._spin("wfs_page_size", 0, 100000, "", tr("server default"), 100))
        g.addRow(tr("Feature limit:"), self._spin("wfs_max_features", 0, 10000000, "", tr("no limit"), 1000))
        g.addRow(self._check("bbox_only", tr("Only the current map extent (also OGC API Coverages)")))

        g = self._group(v, tr("Axis order (WMS 1.3 / WFS / WCS)"))
        g.addRow(self._check("invert_axis", tr("Invert axis orientation"),
                             tr("For servers that publish EPSG:2180, EPSG:4326 etc. with swapped coordinates")))
        g.addRow(self._check("ignore_axis", tr("Ignore axis orientation (WMS 1.3 / WCS 1.1)"),
                             tr("Always use the x/y (east/north) order, whatever the CRS definition says")))

        g = self._group(v, "WMS")
        g.addRow(self._check("ignore_getmap_url", tr("Ignore GetMap URL from Capabilities (WMS)"),
                             tr("Helps when the server advertises a wrong or internal GetMap address")))

        g = self._group(v, "ATOM")
        folder = QgsFileWidget(w)
        folder.setStorageMode(QgsFileWidget.StorageMode.GetDirectory)
        folder.setFilePath(S.get("atom_dir"))
        folder.lineEdit().setPlaceholderText(tr("ask every time"))
        folder.fileChanged.connect(lambda p: S.set("atom_dir", p))
        g.addRow(tr("Download folder:"), folder)

        g = self._group(v, "CSW")
        g.addRow(tr("Records per search:"), self._spin("csw_max_records", 5, 500, ""))
        g.addRow(self._check("csw_services_only", tr("Search services only (type = service)")))

        note = QLabel(tr("Changes apply to layers added from now on."))
        note.setObjectName("mutedLabel")
        note.setWordWrap(True)
        v.addWidget(note)
        v.addStretch()
        self.setWidget(w)

    @staticmethod
    def _group(parent_layout, title):
        box = QGroupBox(title)
        form = QFormLayout(box)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        parent_layout.addWidget(box)
        return form

    @staticmethod
    def _spin(key, lo, hi, suffix, special="", step=1):
        sb = QSpinBox()
        sb.setRange(lo, hi)
        sb.setSingleStep(step)
        sb.setSuffix(suffix)
        if special:
            sb.setSpecialValueText(special)
        sb.setValue(int(S.get(key)))
        sb.valueChanged.connect(lambda v: S.set(key, v))
        return sb

    @staticmethod
    def _check(key, text, tip=""):
        cb = QCheckBox(text)
        cb.setChecked(bool(S.get(key)))
        cb.setToolTip(tip)
        cb.toggled.connect(lambda v: S.set(key, v))
        return cb


# =========================================================================== dock

class ResultsDock(QDockWidget):
    addRequested = pyqtSignal(str, list)      # protocol, [row keys]
    atomRequested = pyqtSignal(str)           # row key
    openRequested = pyqtSignal(str, str)      # url, toolbar mode ("" = Auto)
    cswSearchRequested = pyqtSignal(str, int)  # text, start position (1 = new search)
    connectionRequested = pyqtSignal(object)   # connections.Connection
    connectionsChanged = pyqtSignal()
    saveRequested = pyqtSignal(str)            # protocol – save the service as a QGIS connection
    zoomRequested = pyqtSignal(object)         # (W, S, E, N) in WGS84
    NARROW_WIDTH = 760

    def __init__(self, parent=None):
        super().__init__(tr("Power OGC – results"), parent)
        self.setObjectName("PowerOGCResultsDock")
        self.services = {}        # protocol -> ServiceResult
        self.pills = {}           # probe key -> [QToolButton]
        self.failed = {}          # label -> error
        self.preferred = None

        root = QWidget(self)
        root.setObjectName("powerOgcContents")
        outer = QVBoxLayout(root)
        outer.setContentsMargins(6, 6, 6, 6)
        self.tabs = QTabWidget(root)
        outer.addWidget(self.tabs)

        # ---------------------------------------------------------------- results tab
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(4, 6, 4, 4)
        lay.setSpacing(6)
        self.lbl_url = QLabel(page)
        self.lbl_url.setObjectName("urlLabel")
        self.lbl_url.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_url.setWordWrap(True)
        lay.addWidget(self.lbl_url)
        self.pill_box = QWidget(page)
        self.pill_bar = FlowLayout(self.pill_box)
        lay.addWidget(self.pill_box)
        self.fail_pill = QToolButton(self.pill_box)
        self.fail_pill.setStyleSheet(theme.pill_style("", "error"))
        self.fail_pill.clicked.connect(self._show_failures)
        self.fail_pill.hide()
        self.pill_bar.addWidget(self.fail_pill)

        # CSW search
        self.csw_bar = QWidget(page)
        cb = QHBoxLayout(self.csw_bar)
        cb.setContentsMargins(0, 0, 0, 0)
        self.ed_csw = QLineEdit(self.csw_bar)
        self.ed_csw.setPlaceholderText(tr("Search the catalogue (title, keyword, organisation)…"))
        self.ed_csw.setClearButtonEnabled(True)
        self.btn_csw = QPushButton(_icon("/search.svg"), tr("Search"), self.csw_bar)
        self.btn_csw.setObjectName("loadButton")
        self.btn_csw_more = QPushButton(self.csw_bar)
        self.btn_csw_more.setToolTip(tr("Load the next page of records from the catalogue"))
        self.btn_csw_more.clicked.connect(self._csw_more)
        self.btn_csw_more.hide()
        self._csw_text = ""
        cb.addWidget(self.ed_csw, 1)
        cb.addWidget(self.btn_csw)
        cb.addWidget(self.btn_csw_more)
        self.csw_bar.hide()
        lay.addWidget(self.csw_bar)
        self.ed_csw.returnPressed.connect(self._csw_search)
        self.btn_csw.clicked.connect(self._csw_search)

        bar = QHBoxLayout()
        self.ed_filter = QLineEdit(page)
        self.ed_filter.setPlaceholderText(tr("Filter results: title, name, description…"))
        self.ed_filter.setClearButtonEnabled(True)
        self.ed_filter.setMinimumWidth(120)
        self.cmb_sort = QComboBox(page)
        for label in (tr("Service order"), tr("Title"), tr("Name")):
            self.cmb_sort.addItem(label)
        self.cmb_sort.setToolTip(tr("Sort the list"))
        self.cmb_sort.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_sort.setMinimumContentsLength(9)
        self.lbl_count = QLabel("", page)
        self.lbl_count.setObjectName("mutedLabel")
        bar.addWidget(self.ed_filter, 1)
        bar.addWidget(self.cmb_sort)
        bar.addWidget(self.lbl_count)
        lay.addLayout(bar)

        self.model = RowModel(self)
        self.proxy = RowFilter(self)
        self.proxy.setSourceModel(self.model)
        self.proxy.setDynamicSortFilter(False)
        self.list_view = QListView(page)
        self.list_view.setModel(self.proxy)
        self.delegate = CardDelegate(self.list_view)
        self.list_view.setItemDelegate(self.delegate)
        self.list_view.setUniformItemSizes(True)
        self.list_view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list_view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list_view.setMouseTracking(True)
        self.list_view.setFrameShape(QFrame.Shape.NoFrame)
        self.list_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list_view.setMinimumWidth(240)
        self.list_view.setObjectName("cardList")
        self.details = DetailsPanel(self)
        self.splitter = QSplitter(Qt.Orientation.Horizontal, page)
        self.splitter.addWidget(self.list_view)
        self.splitter.addWidget(self.details)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 1)
        lay.addWidget(self.splitter, 1)

        # several cards at once: Ctrl/Shift + click, then "Add as …"
        self.sel_box = QWidget(page)
        self.sel_bar = FlowLayout(self.sel_box)
        self.lbl_sel = QLabel(self.sel_box)
        self.lbl_sel.setObjectName("mutedLabel")
        self.sel_bar.addWidget(self.lbl_sel)
        self.sel_buttons = {}
        for p in PROTOCOLS:
            if p in (ATOM, CSW):
                continue
            b = QPushButton(p, self.sel_box)
            b.setToolTip(tr("Add the selected layers as {proto}").format(proto=PROTOCOL_LABELS[p]))
            b.clicked.connect(lambda _=False, proto=p: self._add_selected(proto))
            b.hide()
            self.sel_buttons[p] = b
            self.sel_bar.addWidget(b)
        self.btn_zoom_sel = QPushButton(_icon("/mActionZoomToLayer.svg"), tr("Zoom"), self.sel_box)
        self.btn_zoom_sel.setToolTip(tr("Zoom to the common extent of the selected layers"))
        self.btn_zoom_sel.clicked.connect(self._zoom_selected)
        self.sel_bar.addWidget(self.btn_zoom_sel)
        self.btn_sel_all = QPushButton(tr("Select all"), self.sel_box)
        self.btn_sel_all.setToolTip(tr("Select all visible cards (Ctrl+A)"))
        self.btn_sel_all.clicked.connect(self._select_all)
        self.sel_bar.addWidget(self.btn_sel_all)
        lay.addWidget(self.sel_box)

        self.lbl_status = QLabel(page)
        self.lbl_status.setObjectName("statusLabel")
        self.lbl_status.setWordWrap(True)
        lay.addWidget(self.lbl_status)
        self.tabs.addTab(page, tr("Results"))

        # ---------------------------------------------------------------- service tab
        self.service_tab = ServiceTab(self)
        self.service_tab.settingsRequested.connect(self.show_settings)
        self.service_tab.saveRequested.connect(self.saveRequested.emit)
        self.tabs.addTab(self.service_tab, tr("Service"))

        # ---------------------------------------------------------------- connections tab
        from .connections_tab import ConnectionsTab   # imports the cards from this module
        self.connections_tab = ConnectionsTab(self)
        self.connections_tab.loadRequested.connect(self.connectionRequested.emit)
        self.connections_tab.changed.connect(self.connectionsChanged.emit)
        self.tabs.addTab(self.connections_tab, tr("Connections"))
        self.tabs.currentChanged.connect(self._on_tab)

        # ---------------------------------------------------------------- settings tab
        self.settings_tab = SettingsTab(self)
        self.tabs.addTab(self.settings_tab, tr("Settings"))

        self.setWidget(root)
        theme.apply(root)
        theme.add_shadow(self.ed_filter)

        self.ed_filter.textChanged.connect(self._on_filter)
        self.cmb_sort.currentIndexChanged.connect(lambda i: self.proxy.set_sort_key(RowFilter.SORT_KEYS[i]))
        self.list_view.selectionModel().currentChanged.connect(self._on_current)
        self.list_view.selectionModel().selectionChanged.connect(self._update_selection)
        self.list_view.doubleClicked.connect(self._on_double_clicked)
        self.list_view.customContextMenuRequested.connect(self._context_menu)
        self.delegate.chipClicked.connect(self._on_chip)
        self.splitter.splitterMoved.connect(lambda *_: S.set("splitter", self.splitter.saveState()))
        state = S.get("splitter")
        if state is None or not self.splitter.restoreState(state):
            self.splitter.setSizes([500, 500])

    # ------------------------------------------------------------------ public
    def show_settings(self):
        self.tabs.setCurrentWidget(self.settings_tab)

    def _on_tab(self, _index):
        if self.tabs.currentWidget() is self.connections_tab:
            self.connections_tab.refresh()
        self._refresh_service_tab()

    def show_connections(self):
        self.tabs.setCurrentWidget(self.connections_tab)
        self.connections_tab.refresh()

    def show_service(self, proto):
        """The "Service" tab with the parameters of one protocol."""
        self.service_tab.select(proto)
        self.tabs.setCurrentWidget(self.service_tab)
        self._refresh_service_tab()

    def _refresh_service_tab(self):
        if self.tabs.currentWidget() is self.service_tab:
            self.service_tab.refresh(self.services)

    def begin(self, url, preferred=None):
        self.services.clear()
        self.service_tab.clear()
        self.failed.clear()
        self.model.clear()
        for pills in self.pills.values():
            for pill in pills:
                self.pill_bar.removeWidget(pill)
                pill.deleteLater()
        self.pills.clear()
        self.fail_pill.hide()
        self.csw_bar.hide()
        self.preferred = preferred
        self.lbl_url.setText(url)
        self.lbl_status.setText(tr("Probing…"))
        self.ed_filter.clear()
        self.details.show_empty()
        self.tabs.setCurrentIndex(0)
        self.btn_csw_more.hide()
        self._csw_text = ""
        self._update_count()
        self._update_selection()

    def add_pending(self, key):
        pill = QToolButton(self.pill_box)
        pill.setText(f"{_probe_label(key)} …")
        pill.setStyleSheet(theme.pill_style(key, "pending"))
        pill.setEnabled(False)
        self.pill_bar.insertWidget(self.pill_bar.count() - 1, pill)
        self.pills[key] = [pill]

    def set_result(self, key, results, error):
        old = self.pills.pop(key, [])
        index = self.pill_bar.indexOf(old[0]) if old else self.pill_bar.count() - 1
        for pill in old:
            self.pill_bar.removeWidget(pill)
            pill.deleteLater()
        self.pills[key] = []
        if not results:
            if error:
                self.failed[_probe_label(key)] = error
                self._update_fail_pill()
            return
        for result in results:
            pill = QToolButton(self.pill_box)
            self.pill_bar.insertWidget(index, pill)
            index += 1
            self.pills[key].append(pill)
            if result.protocol in self.services:
                pill.setText(f"{result.label} ({tr('duplicate')})")
                pill.setStyleSheet(theme.pill_style(key, "pending"))
                continue
            self.services[result.protocol] = result
            pill.setText(result.label)
            tip = [t for t in (result.title, result.note, tr("Click to show/hide the layers of this service")) if t]
            pill.setToolTip("\n".join(tip))
            pill.setStyleSheet(theme.pill_style(result.protocol, "ok"))
            pill.setCheckable(True)
            pill.setChecked(True)
            pill.setProperty("protocol", result.protocol)
            pill.toggled.connect(self._on_pills_changed)
            self.model.add_result(result)
            if result.protocol == CSW:
                self.csw_bar.show()
        self.proxy.set_sort_key(self.proxy.sort_key)
        self._update_count()
        self._refresh_service_tab()
        if self.proxy.rowCount() == 1 and not self.list_view.currentIndex().isValid():
            self.list_view.setCurrentIndex(self.proxy.index(0, 0))

    def append_service(self, result):
        """Next page of CSW records."""
        current = self.services.get(result.protocol)
        if current is None:
            return self.replace_service(result)
        current.layers.extend(result.layers)
        current.next_start, current.total = result.next_start, result.total or current.total
        self.model.add_result(result)
        self._update_service_pill(current)
        self.proxy.set_sort_key(self.proxy.sort_key)
        self._update_count()
        self._csw_status(current)

    def _update_service_pill(self, result):
        for pills in self.pills.values():
            for pill in pills:
                if pill.property("protocol") == result.protocol:
                    pill.setText(result.label)

    def replace_service(self, result):
        """New CSW search results replace the previous ones."""
        self.model.remove_protocol(result.protocol)
        self.services[result.protocol] = result
        self.model.add_result(result)
        self._update_service_pill(result)
        self.details.show_empty()
        self.proxy.set_sort_key(self.proxy.sort_key)
        self._update_count()
        self._csw_status(result)

    def end(self, cancelled=False):
        n = self.model.rowCount()
        if cancelled:
            self.lbl_status.setText(tr("Stopped – {n} items").format(n=n))
        elif not self.services:
            self.lbl_status.setText(tr("No service answered correctly (details in the pill tooltips)"))
        else:
            self.lbl_status.setText("")
            if CSW in self.services:
                self._csw_status(self.services[CSW])

    def row(self, key):
        return self.model.by_key.get(key)

    def layer_for(self, proto, key):
        return self.services[proto], self.model.by_key[key].layers[proto]

    # ------------------------------------------------------------------ internals
    def _csw_status(self, result):
        loaded = len(result.layers)
        more = bool(result.next_start) and loaded < result.total
        self.btn_csw_more.setVisible(more)
        self.btn_csw_more.setEnabled(True)
        if more:
            self.btn_csw_more.setText(tr("Load more ({n} of {total})").format(n=loaded, total=result.total))
        if result.total:
            self.lbl_status.setText(tr("Catalogue: {n} matching records, showing {m}").format(
                n=result.total, m=loaded) + (f" – {result.note}" if result.note else ""))

    def _csw_search(self):
        self.btn_csw.setEnabled(False)
        self._csw_text = self.ed_csw.text().strip()
        self.lbl_status.setText(tr("Searching the catalogue…"))
        self.cswSearchRequested.emit(self._csw_text, 1)

    def _csw_more(self):
        service = self.services.get(CSW)
        if service is None or not service.next_start:
            return
        self.btn_csw_more.setEnabled(False)
        self.lbl_status.setText(tr("Loading more records…"))
        self.cswSearchRequested.emit(self._csw_text, service.next_start)

    def csw_search_done(self, result, error, append=False):
        self.btn_csw.setEnabled(True)
        self.btn_csw_more.setEnabled(True)
        if result is None:
            self.lbl_status.setText(f"CSW: {error}")
        elif append:
            self.append_service(result)
        else:
            self.replace_service(result)

    def _update_fail_pill(self):
        if not self.failed:
            self.fail_pill.hide()
            return
        self.fail_pill.setText(tr("Unavailable: {list}").format(list=", ".join(self.failed)) + " ✕")
        self.fail_pill.setToolTip("\n".join(f"{k}: {v}" for k, v in self.failed.items()))
        self.fail_pill.show()
        self.pill_bar.invalidate()

    def _show_failures(self):
        self.lbl_status.setText("\n".join(f"{k}: {v}" for k, v in self.failed.items()))

    def _active_protocols(self):
        active = []
        for pills in self.pills.values():
            for pill in pills:
                p = pill.property("protocol")
                if p and pill.isChecked():
                    active.append(p)
        return active

    def _on_pills_changed(self, *_):
        self.proxy.set_protocols(self._active_protocols())
        self._update_count()

    def _on_filter(self, text):
        self.proxy.set_text(text)
        self._update_count()

    def _update_count(self):
        shown, total = self.proxy.rowCount(), self.model.rowCount()
        self.lbl_count.setText(f"{shown}" if shown == total else f"{shown} / {total}")
        self._update_selection()

    def _on_current(self, current, _previous):
        row = current.data(ROLE_ROW) if current.isValid() else None
        if row is None:
            self.details.show_empty()
        else:
            self.details.set_row(row)

    def _default_protocol(self, row):
        active = self._active_protocols()
        if self.preferred in row.layers and self.preferred in active:
            return self.preferred
        return next((p for p in DEFAULT_ORDER if p in row.layers and p in active), None)

    def _activate(self, row, proto):
        if proto == ATOM:
            self.atomRequested.emit(row.key)
        elif proto == CSW:
            services = [s for s in row.layers[CSW].links.get("services", []) if s[0] != "WWW"]
            if services:
                self.openRequested.emit(services[0][1], LINK_MODES.get(services[0][0]) or "")
        else:
            self.addRequested.emit(proto, [row.key])

    def _on_chip(self, index, chip):
        row = index.data(ROLE_ROW)
        if row is None:
            return
        if chip.startswith("link:"):
            kind, url, _n = row.layers[CSW].links["services"][int(chip[5:])]
            self.openRequested.emit(url, LINK_MODES.get(kind) or "")
            return
        self._activate(row, chip)

    def _on_double_clicked(self, index):
        row = index.data(ROLE_ROW)
        p = self._default_protocol(row) if row else None
        if p:
            self._activate(row, p)

    def _update_selection(self, *_):
        rows = self._selected_rows()
        n = len(rows)
        self.lbl_sel.setText(tr("Selected: {n} · add as:").format(n=n) if n
                             else tr("Ctrl/Shift + click selects several layers"))
        for p, b in self.sel_buttons.items():
            k = sum(1 for r in rows if p in r.layers)
            b.setVisible(k > 0)
            b.setText(f"{p} ×{k}" if k > 1 else p)
        self.btn_zoom_sel.setVisible(any(row_bbox(r) for r in rows))
        self.btn_sel_all.setVisible(self.proxy.rowCount() > 1)
        self.sel_bar.invalidate()

    def _add_selected(self, proto):
        keys = [r.key for r in self._selected_rows() if proto in r.layers]
        if keys:
            self.addRequested.emit(proto, keys)

    def _select_all(self):
        self.list_view.selectAll()

    def _zoom_selected(self):
        boxes = [b for b in (row_bbox(r) for r in self._selected_rows()) if b]
        if boxes:
            self.zoomRequested.emit((min(b[0] for b in boxes), min(b[1] for b in boxes),
                                     max(b[2] for b in boxes), max(b[3] for b in boxes)))

    def _selected_rows(self):
        return [i.data(ROLE_ROW) for i in self.list_view.selectionModel().selectedIndexes() if i.data(ROLE_ROW)]

    def _context_menu(self, pos):
        index = self.list_view.indexAt(pos)
        if not index.isValid():
            return
        rows = self._selected_rows() or [index.data(ROLE_ROW)]
        menu = QMenu(self)
        for p in PROTOCOLS:
            if p in (ATOM, CSW):
                continue
            keys = [r.key for r in rows if p in r.layers]
            if keys:
                act = menu.addAction(tr("Add as {proto} ({kind})").format(proto=PROTOCOL_LABELS[p], kind=_kind(p))
                                     + (f" – {len(keys)}" if len(rows) > 1 else ""))
                act.triggered.connect(lambda _=False, proto=p, k=keys: self.addRequested.emit(proto, k))
        if len(rows) == 1 and ATOM in rows[0].layers:
            menu.addAction(tr("Files…"), lambda r=rows[0]: self.atomRequested.emit(r.key))
        menu.addSeparator()
        if any(row_bbox(r) for r in rows):
            menu.addAction(_icon("/mActionZoomToLayer.svg"), tr("Zoom to extent"), self._zoom_selected if len(rows) > 1
                           else (lambda b=row_bbox(rows[0]): self.zoomRequested.emit(b)))
        names = "\n".join(sorted({r.name for r in rows}))
        menu.addAction(tr("Copy layer name"), lambda: QApplication.clipboard().setText(names))
        menu.exec(self.list_view.viewport().mapToGlobal(pos))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        orientation = Qt.Orientation.Vertical if self.width() < self.NARROW_WIDTH else Qt.Orientation.Horizontal
        if self.splitter.orientation() != orientation:
            self.splitter.setOrientation(orientation)
