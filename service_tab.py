# -*- coding: utf-8 -*-
"""The "Service" tab: what the loaded service supports (paging, filters, formats, limits, operations, ...)."""

import html

from qgis.PyQt.QtCore import QPointF, QUrl, Qt, pyqtSignal
from qgis.PyQt.QtGui import QBrush, QColor, QDesktopServices, QPainter, QPen, QPixmap, QPolygonF
from qgis.PyQt.QtWidgets import (
    QApplication, QBoxLayout, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea,
    QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)
from qgis.core import QgsProject

from . import cors
from . import service_info as SI
from . import settings as S
from . import theme
from . import url_utils as U
from .capabilities_parser import (
    CSW, OAPIF, PG, PROTOCOLS, PROTOCOL_LABELS, VT, WCS, WFS, WMS, WMTS, XYZ, normalize_crs,
)
from .i18n import tr
from .net import Fetch
from .safexml import fromstring as xml_fromstring, ParseError as XmlParseError
from .widgets import FlowLayout, badge

SAVEABLE = (WMS, WMTS, WFS, OAPIF, WCS, XYZ, VT, CSW, PG)   # QGIS has connections of these kinds
TWO_COLUMNS = 760
VALUE_LIMIT = 220     # longer values are shortened, the full text is one click away
STATE_COLORS = {SI.YES: "#2e7d32", SI.NO: "#9aa0a6", SI.WARN: "#e65100", SI.UNKNOWN: "#9aa0a6"}
MORE_TIMEOUT = 30


def state_pixmap(state, ratio, size=16):
    """✓ / ✕ / ! / ? drawn with QPainter – does not depend on the fonts installed."""
    pm = QPixmap(int(size * ratio), int(size * ratio))
    pm.setDevicePixelRatio(ratio)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    color = QColor(STATE_COLORS[state])
    filled = state in (SI.YES, SI.WARN)
    outline = QPen(color)
    outline.setWidthF(1.2)
    p.setPen(QPen(Qt.PenStyle.NoPen) if filled else outline)
    p.setBrush(QBrush(color) if filled else QBrush())
    p.drawEllipse(1, 1, size - 2, size - 2)
    pen = QPen(QColor("white") if filled else color)
    pen.setWidthF(1.8)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    if state == SI.YES:
        p.drawPolyline(QPolygonF([QPointF(4.6, 8.3), QPointF(7.0, 10.8), QPointF(11.4, 5.6)]))
    elif state == SI.NO:
        p.drawLine(QPointF(5.5, 5.5), QPointF(10.5, 10.5))
        p.drawLine(QPointF(10.5, 5.5), QPointF(5.5, 10.5))
    elif state == SI.WARN:
        p.drawLine(QPointF(8, 4.2), QPointF(8, 8.8))
        p.drawPoint(QPointF(8, 11.8))
    else:
        p.drawLine(QPointF(5.5, 8), QPointF(10.5, 8))
    p.end()
    return pm


def _state_text(state):
    return {SI.YES: tr("supported"), SI.NO: tr("not supported"), SI.WARN: tr("note"),
            SI.UNKNOWN: tr("not declared")}[state]


class ValueLabel(QLabel):
    """Wrapping, selectable text; long values are folded with a "show all" link."""

    def __init__(self, text):
        super().__init__()
        self._text = text
        self.setWordWrap(True)
        self.setTextFormat(Qt.TextFormat.RichText)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.setMinimumWidth(60)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        self.linkActivated.connect(self._on_link)
        self._show(len(text) <= VALUE_LIMIT + 40)

    def _show(self, full):
        link = theme.tokens()["@link_color"]
        if full and self._text.lower().startswith(("http://", "https://")) and " " not in self._text:
            url = html.escape(self._text)
            short = html.escape(self._text if len(self._text) < 40 else self._text[:39] + "…")
            self.setText(f"<a style='color:{link}' href='{url}'>{short}</a>")
            self.setToolTip(self._text)
            return
        if full:
            self.setText(html.escape(self._text).replace("/", "/​").replace(",", ",​"))
            return
        cut = self._text[:VALUE_LIMIT].rsplit(" ", 1)[0].rstrip(",· ")
        self.setText(html.escape(cut) + f"… <a style='color:{link}' href='#all'>{html.escape(tr('show all'))}</a>")

    def _on_link(self, href):
        if href == "#all":
            self._show(True)
        else:
            QDesktopServices.openUrl(QUrl(href))


class ServiceTab(QWidget):
    settingsRequested = pyqtSignal()
    saveRequested = pyqtSignal(str)      # protocol

    def __init__(self, parent=None):
        super().__init__(parent)
        self._services = {}
        self._proto = None
        self._wanted = None
        self._shown = None         # (ServiceResult, number of layers, loaded?) currently on screen
        self._more = {}            # (protocol, url) -> {"sections": […] | None, "error": ""}
        self._fetches = []
        self._cors = {}            # probed URL -> {"get": (headers, status, error) | None, "options": …}
        self._columns = None
        self._stretch = [0, 0]

        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 6, 4, 4)
        lay.setSpacing(6)
        self.pill_box = QWidget(self)
        self.pill_bar = FlowLayout(self.pill_box)
        lay.addWidget(self.pill_box)
        self._pills = {}
        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("powerOgcDetails")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        lay.addWidget(self.scroll, 1)
        self._empty()

    # ------------------------------------------------------------------ public
    def clear(self):
        for f in self._fetches:
            f.abort()
        self._fetches, self._more, self._services, self._cors = [], {}, {}, {}
        self._proto = self._wanted = self._shown = None
        self._set_pills()
        self._empty()

    def select(self, proto):
        self._wanted = proto

    def refresh(self, services):
        """Called when the tab is visible: new results arrived or another protocol was chosen."""
        self._services = dict(services)
        if self._wanted in services:
            self._proto, self._wanted = self._wanted, None
        if self._proto not in services:
            self._proto = next((p for p in PROTOCOLS if p in services), None)
        self._set_pills()
        if self._proto is None:
            return self._empty()
        self._render()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange()

    # ------------------------------------------------------------------ protocol pills
    def _set_pills(self):
        protos = [p for p in PROTOCOLS if p in self._services]
        if list(self._pills) != protos:
            for b in self._pills.values():
                self.pill_bar.removeWidget(b)
                b.deleteLater()
            self._pills = {}
            for p in protos:
                b = QToolButton(self.pill_box)
                b.setText(PROTOCOL_LABELS[p])
                b.setCheckable(True)
                b.setStyleSheet(theme.pill_style(p, "ok"))
                b.clicked.connect(lambda _=False, proto=p: self._choose(proto))
                self.pill_bar.addWidget(b)
                b.show()
                self._pills[p] = b
        for p, b in self._pills.items():
            b.setChecked(p == self._proto)
        self.pill_box.setVisible(len(protos) > 1)

    def _choose(self, proto):
        self._proto = proto
        self._set_pills()
        self._render()

    # ------------------------------------------------------------------ content
    def _empty(self):
        self._shown = self._columns = None
        label = QLabel(tr("Load a service to see what it supports: paging, filters, formats, limits…"))
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setWordWrap(True)
        label.setObjectName("mutedLabel")
        label.setStyleSheet("padding: 24px;")
        self.scroll.setWidget(label)

    def _render(self, force=False):
        res = self._services[self._proto]
        key = (res.protocol, res.url)
        if SI.needs_more(res) and key not in self._more:
            self._load_more(res, key)
        more = self._more.get(key)
        sections = (more or {}).get("sections") or res.info or (
            [] if SI.needs_more(res) else SI.basic(res))
        cors_sec = self._cors_section(res)
        state = (id(res), len(res.layers), id(sections) if sections else None, (more or {}).get("error"),
                 tuple(x.value for x in cors_sec.items) if cors_sec else None)
        if state == self._shown and not force:
            return
        self._shown = state

        content = QWidget()
        content.setObjectName("powerOgcDetailsContent")
        # the scroll area takes the height for the actual width (heightForWidth); without this it
        # would use the minimum size, i.e. every wrapped label at its narrowest = a lot of blank space
        content.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
        outer = QVBoxLayout(content)
        outer.setContentsMargins(2, 2, 6, 8)
        outer.setSpacing(8)
        outer.addWidget(self._header(res))
        if not sections:
            text = tr("Reading the service description…")
            if more and more["error"]:
                text = tr("The service description could not be read") + f": {more['error']}"
            note = QLabel(html.escape(text))
            note.setObjectName("mutedLabel")
            note.setWordWrap(True)
            outer.addWidget(note)
        self._columns = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        self._columns.setSpacing(8)
        left, right = QVBoxLayout(), QVBoxLayout()
        for col in (left, right):
            col.setSpacing(8)
        for i, sec in enumerate(sections):
            (right if sec.side else left).addWidget(self._section(sec, self._extra(res) if i == 0 else None))
        if cors_sec is not None:
            (right if sections else left).addWidget(self._section(cors_sec))
        self._stretch = [3 if left.count() else 0, 2 if right.count() else 0]
        for col in (left, right):
            col.addStretch()
            self._columns.addLayout(col)
        outer.addLayout(self._columns)
        outer.addStretch(1)
        self.scroll.setWidget(content)
        self._arrange()

    def _arrange(self):
        if self._columns is not None:
            wide = self.width() >= TWO_COLUMNS
            self._columns.setDirection(
                QBoxLayout.Direction.LeftToRight if wide else QBoxLayout.Direction.TopToBottom)
            # the 3:2 ratio is for widths only – stacked cards must keep their own heights
            for i, stretch in enumerate(self._stretch):
                self._columns.setStretch(i, stretch if wide else 0)

    def _header(self, res):
        box = QFrame()
        box.setObjectName("infoCard")
        v = QVBoxLayout(box)
        v.setContentsMargins(10, 8, 10, 8)
        v.setSpacing(4)
        top = QHBoxLayout()
        top.addWidget(badge(res.protocol, PROTOCOL_LABELS[res.protocol]), 0, Qt.AlignmentFlag.AlignTop)
        title = QLabel(f"<span style='font-size:11pt; font-weight:600'>{html.escape(res.title or res.label)}</span>")
        title.setWordWrap(True)
        title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        top.addWidget(title, 1)
        v.addLayout(top)
        addr = QLabel(html.escape(res.url))
        addr.setObjectName("mutedLabel")
        addr.setToolTip(res.url)
        addr.setMinimumWidth(40)
        addr.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        addr.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addWidget(addr)
        bottom = QHBoxLayout()
        if res.protocol in SAVEABLE:
            save = QPushButton(tr("Save in QGIS…"))
            save.setToolTip(tr("Add this service to the connections in the QGIS Browser"))
            save.clicked.connect(lambda _=False, p=res.protocol: self.saveRequested.emit(p))
            bottom.addWidget(save)
        copy = QPushButton(tr("Copy description"))
        copy.setToolTip(tr("Copy all parameters below as text"))
        copy.clicked.connect(lambda: QApplication.clipboard().setText(self.as_text()))
        bottom.addWidget(copy)
        if res.protocol != PG and res.capabilities_url.startswith("http") and "{" not in res.capabilities_url:
            url = U.ows_capabilities_url(res.url, CSW) if res.protocol == CSW else res.capabilities_url
            b = QPushButton(tr("Source document"))
            b.setToolTip(url)
            b.clicked.connect(lambda _=False, u=url: QDesktopServices.openUrl(QUrl(u)))
            bottom.addWidget(b)
        bottom.addStretch()
        v.addLayout(bottom)
        return box

    def _section(self, sec, extra=None):
        card = QFrame()
        card.setObjectName("infoCard")
        v = QVBoxLayout(card)
        v.setContentsMargins(10, 8, 10, 8)
        v.setSpacing(4)
        head = QLabel(f"<b>{html.escape(sec.title)}</b>")
        v.addWidget(head)
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(3)
        rows = sec.items + (extra or [])
        for r, p in enumerate(rows):
            if p.state:
                icon = QLabel()
                icon.setPixmap(state_pixmap(p.state, self.devicePixelRatioF()))
                icon.setToolTip(_state_text(p.state))
                icon.setFixedSize(18, 18)
                grid.addWidget(icon, r, 0, Qt.AlignmentFlag.AlignTop)
            label = QLabel(html.escape(p.label) if p.state else
                           f"<span style='color:gray'>{html.escape(p.label)}</span>")
            label.setTextFormat(Qt.TextFormat.RichText)
            label.setWordWrap(True)
            label.setMinimumWidth(150)
            label.setToolTip(p.tip)
            label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            if p.state in (SI.NO, SI.UNKNOWN):
                label.setObjectName("mutedLabel")
            grid.addWidget(label, r, 1)
            value = p.value or (_state_text(p.state) if p.state in (SI.NO, SI.UNKNOWN) else "")
            if value:
                val = ValueLabel(value)
                val.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
                if p.state in (SI.NO, SI.UNKNOWN):
                    val.setObjectName("mutedLabel")
                grid.addWidget(val, r, 2)
        grid.setColumnStretch(1, 2)
        grid.setColumnStretch(2, 5)
        v.addLayout(grid)
        if extra and any(x.label == tr("Paging in Power OGC") for x in extra):
            change = QPushButton(tr("Change in the settings"))
            change.setObjectName("linkButton")
            change.clicked.connect(self.settingsRequested.emit)
            v.addWidget(change, 0, Qt.AlignmentFlag.AlignLeft)
        return card

    def _extra(self, res):
        """Rows that depend on QGIS: the project CRS and the plugin settings."""
        out = []
        crs = QgsProject.instance().crs().authid()
        declared = [lyr.crs for lyr in res.layers if lyr.crs]
        if crs and declared:
            n = sum(1 for x in declared if crs in (normalize_crs(c) for c in x))
            state = SI.YES if n == len(res.layers) else SI.WARN if n else SI.NO
            value = tr("{n} of {m} layers").format(n=n, m=len(res.layers)) if n else tr(
                "QGIS will reproject the layers")
            out.append(SI.Param(tr("Project CRS ({crs})").format(crs=crs), value, state))
        if res.protocol in (WFS, OAPIF):
            mode = {"on": tr("always on"), "off": tr("off")}.get(
                S.get("wfs_paging"), tr("as the service declares"))
            size, limit = S.get("wfs_page_size"), S.get("wfs_max_features")
            if size and S.get("wfs_paging") != "off":
                mode += ", " + tr("page: {n}").format(n=size)
            if limit:
                mode += ", " + tr("feature limit: {n}").format(n=limit)
            out.append(SI.Param(tr("Paging in Power OGC"), mode))
        return out

    def as_text(self):
        """Everything on screen as plain text (clipboard)."""
        res = self._services.get(self._proto)
        if res is None:
            return ""
        more = self._more.get((res.protocol, res.url)) or {}
        lines = [f"{res.label} – {res.title}", res.url]
        sections = list(more.get("sections") or res.info or SI.basic(res))
        cors_sec = self._cors_section(res, start=False)
        for i, sec in enumerate(sections + ([cors_sec] if cors_sec else [])):
            lines += ["", sec.title]
            for p in sec.items + (self._extra(res) if i == 0 and sec is not cors_sec else []):
                value = " – ".join(x for x in (_state_text(p.state) if p.state else "", p.value) if x)
                lines.append(f"  {p.label}: {value}")
        return "\n".join(lines)

    # ------------------------------------------------------------------ additional requests
    def _cors_section(self, res, start=True):
        """The CORS card of a service; the two header-only requests are sent the first time it is shown."""
        url = cors.probe_url(res)
        if not url:
            return None
        entry = self._cors.get(url)
        if entry is None:
            if not start:
                return None
            entry = self._cors[url] = {"get": None, "options": None}
            timeout = S.get("timeout")

            def done(part, headers, status, error):
                if self._cors.get(url) is not entry:
                    return   # another address was loaded meanwhile
                entry[part] = (headers if isinstance(headers, dict) else {}, status, error)
                cur = self._services.get(self._proto)
                if cur is not None and cors.probe_url(cur) == url and None not in (entry["get"], entry["options"]):
                    self._render()

            # the GET may carry the QGIS authentication (a page would send its own); a preflight never does
            self._fetches.append(Fetch(
                url, lambda h, st, e: done("get", h, st, e), authcfg=S.get("authcfg"), timeout_s=timeout,
                headers={"Origin": cors.ORIGIN}, headers_only=True))
            self._fetches.append(Fetch(
                url, lambda h, st, e: done("options", h, st, e), timeout_s=timeout, method="OPTIONS",
                headers={"Origin": cors.ORIGIN, "Access-Control-Request-Method": cors.PREFLIGHT_METHOD,
                         "Access-Control-Request-Headers": cors.PREFLIGHT_HEADERS},
                headers_only=True))
        return cors.section(url, entry["get"], entry["options"], res.protocol)

    def _load_more(self, res, key):
        entry = self._more[key] = {"sections": None, "error": ""}
        authcfg, timeout = S.get("authcfg"), max(MORE_TIMEOUT, S.get("timeout"))

        def get(url, cb, accept=None):
            self._fetches.append(Fetch(url, cb, accept=accept, authcfg=authcfg, timeout_s=timeout))

        def finish(sections, error=""):
            if self._more.get(key) is not entry:
                return   # another address was loaded meanwhile
            entry["sections"], entry["error"] = sections, error
            if self._proto == res.protocol and self._proto in self._services:
                self._render()

        if res.protocol == CSW:
            def caps(data, status, error):
                if error:
                    return finish(None, error)
                try:
                    root = xml_fromstring(data)
                    finish(SI.from_xml(root, res))
                except XmlParseError as e:
                    finish(None, tr("invalid XML ({err})").format(err=e))
            return get(U.ows_capabilities_url(res.url, CSW), caps)

        # OGC API: landing page -> OpenAPI document, and the conformance classes
        docs = {}

        def done(part, data):
            docs[part] = data
            if len(docs) == 3:
                finish(SI.from_oapi(res, docs["landing"], docs["conformance"], docs["api"]))

        def landing(data, status, error):
            docs["landing"] = None if error else data
            url = SI.oapi_service_desc(docs["landing"] or b"")
            if not url:
                return done("api", None)
            url = QUrl(res.url).resolved(QUrl(url)).toString()
            get(url, lambda d, s, e: done("api", None if e else d),
                accept="application/vnd.oai.openapi+json;version=3.0, application/json")

        get(U.oapi_path(res.url, "conformance"), lambda d, s, e: done("conformance", None if e else d),
            accept="application/json")
        get(res.url, landing, accept="application/json")
