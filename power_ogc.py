# -*- coding: utf-8 -*-
"""Power OGC – one toolbar for OGC web services, tiles, ATOM, CSW and PostgreSQL."""

import os

from qgis.PyQt.QtCore import Qt, QStringListModel
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction, QComboBox, QCompleter, QLineEdit, QMenu, QPushButton, QToolButton
from qgis.core import (
    Qgis, QgsApplication, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsDataSourceUri, QgsGeometry, QgsProject,
    QgsRectangle,
)

from . import connections
from . import pg
from . import settings as S
from . import theme
from .capabilities_parser import CSW, OAPIC, PROTOCOL_LABELS, VT, XYZ
from .i18n import tr
from .layer_loader import LoaderError, add_layers_async, download_coverage
from .prober import ATOM_P, CSW_P, OAPI, PG_P, TILES, OgcProber, csw_query
from .results_dock import ResultsDock

MAX_HISTORY = 30


def _modes():
    # (combo label, probe key); None = Auto. Stored in settings by key, not by label.
    return [("Auto", None), ("WMS", "WMS"), ("WMTS", "WMTS"), ("WCS", "WCS"), ("WFS", "WFS"),
            ("OGC API", OAPI), (tr("XYZ / vector tiles"), TILES), ("ATOM", ATOM_P), ("CSW", CSW_P),
            ("PostgreSQL", PG_P)]


class PowerOGC:
    def __init__(self, iface):
        self.iface = iface
        self.plugin_dir = os.path.dirname(__file__)
        self.toolbar = None
        self.dock = None
        self.prober = None
        self.actions = []
        self._dialogs = []
        self._connection = None      # the QGIS connection being loaded / loaded now
        self._cancelled = False
        self._done = 0
        self._total = 0

    # ------------------------------------------------------------------ lifecycle
    def initGui(self):
        icon = QIcon(os.path.join(self.plugin_dir, "icon.png"))
        mw = self.iface.mainWindow()

        self.toolbar = self.iface.addToolBar("Power OGC")
        self.toolbar.setObjectName("PowerOGCToolbar")

        act = QAction(icon, tr("Power OGC – results window"), mw)
        act.triggered.connect(self.show_dock)
        self.toolbar.addAction(act)
        self.iface.addPluginToWebMenu("Power OGC", act)
        self.actions.append(act)

        self.cmb_mode = QComboBox(mw)
        for label, key in _modes():
            self.cmb_mode.addItem(label, key)
        self.cmb_mode.setToolTip(tr("Source type – Auto recognises it from the address and probes services in parallel"))
        self.cmb_mode.setCurrentIndex(max(0, self.cmb_mode.findData(S.get("mode_key") or None)))
        self.cmb_mode.currentIndexChanged.connect(self._on_mode)
        self.toolbar.addWidget(self.cmb_mode)

        self.ed_url = QLineEdit(mw)
        self.ed_url.setClearButtonEnabled(True)
        self.ed_url.setMinimumWidth(360)
        self.history_model = QStringListModel(mw)
        completer = QCompleter(self.history_model, mw)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.ed_url.setCompleter(completer)
        self.ed_url.returnPressed.connect(self.run)
        self.toolbar.addWidget(self.ed_url)

        self.btn_run = QPushButton(tr("Load"), mw)
        self.btn_run.setObjectName("loadButton")
        self.btn_run.setToolTip(tr("Fetch GetCapabilities (Enter)"))
        self.btn_run.clicked.connect(self.run)
        self.toolbar.addWidget(self.btn_run)

        self.btn_more = QToolButton(mw)
        self.btn_more.setIcon(QgsApplication.getThemeIcon("/mActionOptions.svg"))
        self.btn_more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_more.setToolTip(tr("More"))
        menu = QMenu(self.btn_more)
        menu.addAction(tr("Show results window"), self.show_dock)
        menu.addAction(tr("Connections saved in QGIS"), self.open_connections)
        menu.addAction(tr("Settings…"), self.open_settings)
        menu.addSeparator()
        menu.addAction(tr("Clear URL history"), self.clear_history)
        self.btn_more.setMenu(menu)
        self.toolbar.addWidget(self.btn_more)

        # the same QSS as Power EZiUDP, applied only to our own controls –
        # the toolbar itself keeps the QGIS look
        qss = theme.stylesheet()
        for wdg in (self.cmb_mode, self.ed_url, self.btn_run, self.btn_more):
            wdg.setStyleSheet(qss)

        self.dock = ResultsDock(mw)
        self.dock.addRequested.connect(self.add_layers)
        self.dock.atomRequested.connect(self.open_atom)
        self.dock.openRequested.connect(self.open_url)
        self.dock.cswSearchRequested.connect(self.csw_search)
        self.dock.zoomRequested.connect(self.zoom_to)
        self.dock.connectionRequested.connect(self.load_connection)
        self.dock.saveRequested.connect(self.save_connection)
        self.dock.connectionsChanged.connect(self._connections_changed)
        self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)
        self.dock.hide()

        self.prober = OgcProber(mw)
        self.prober.probeStarted.connect(self._on_probe_started)
        self.prober.probeFinished.connect(self._on_probe_finished)
        self.prober.finished.connect(self._on_finished)
        self._on_mode()

    def unload(self):
        if self.prober:
            self.prober.cancel(emit=False)
            self.prober.deleteLater()
            self.prober = None
        for dlg in self._dialogs:
            dlg.close()
        self._dialogs = []
        for act in self.actions:
            self.iface.removePluginWebMenu("Power OGC", act)
            if self.toolbar:
                self.toolbar.removeAction(act)
        self.actions = []
        if self.dock:
            self.iface.removeDockWidget(self.dock)
            self.dock.deleteLater()
            self.dock = None
        if self.toolbar:
            self.toolbar.deleteLater()
            self.toolbar = None

    # ------------------------------------------------------------------ history / mode
    def _history(self):
        return [x for x in S.get("history") if x]

    def _remember(self, text):
        if pg.looks_like_pg(text) and pg.safe_label(text) != text:
            return   # never store passwords in the settings
        h = [x for x in self._history() if x != text]
        h.insert(0, text)
        S.set("history", h[:MAX_HISTORY])
        self._on_mode()

    def clear_history(self):
        S.set("history", [])
        self._on_mode()

    def _on_mode(self, *_):
        mode = self.cmb_mode.currentData()
        words = self._history()
        if mode == PG_P:
            words = pg.saved_connections() + words
            self.ed_url.setPlaceholderText(tr("Saved connection name or postgresql://user@host:5432/database…"))
        elif mode == TILES:
            self.ed_url.setPlaceholderText(tr("https://…/{z}/{x}/{y}.png, .pbf, TileJSON, style.json…"))
        else:
            self.ed_url.setPlaceholderText(tr("Service address (WMS, WMTS, WCS, WFS, OGC API, ATOM, CSW, XYZ) "
                                              "or a PostgreSQL connection…"))
        self.history_model.setStringList(words)

    # ------------------------------------------------------------------ probing
    def show_dock(self):
        self.dock.show()
        self.dock.raise_()

    def open_settings(self):
        self.show_dock()
        self.dock.show_settings()

    def open_connections(self):
        self.show_dock()
        self.dock.show_connections()

    def load_connection(self, con):
        """A connection saved in QGIS: its own authentication and options apply until the next address."""
        self._connection = con
        self.open_url(con.url, con.mode)
        if con.login:
            self._message(tr("The connection „{name}” stores a user name and password, which Power OGC does not "
                             "read. If the service refuses access, use an authentication configuration.").format(
                                 name=con.name), Qgis.MessageLevel.Warning, 8)

    def save_connection(self, proto):
        """Add the loaded service to the connections saved in QGIS."""
        service = self.dock.services.get(proto)
        con = connections.draft(service, S.get) if service is not None else None
        if con is None:
            self._message(tr("This source cannot be saved as a QGIS connection."), Qgis.MessageLevel.Warning, 5)
            return
        existing = connections.find(con)
        if existing:
            self._message(tr("QGIS already has this connection: „{name}”").format(name=existing),
                          Qgis.MessageLevel.Info, 5)
            return
        from .connections_tab import SaveDialog
        dlg = SaveDialog(con, self.iface.mainWindow())
        if not dlg.exec():
            return
        try:
            name = connections.save(con, dlg.name())
        except ValueError as e:
            self._message(tr("Could not save the connection: {err}").format(err=e), Qgis.MessageLevel.Critical, 8)
            return
        self._connections_changed()
        self._message(tr("Connection „{name}” saved in QGIS").format(name=name), Qgis.MessageLevel.Success, 4)

    def _connections_changed(self):
        self.iface.reloadConnections()     # Browser, Data Source Manager
        self._on_mode()                    # PostgreSQL names in the completer

    def _apply_connection(self, results):
        """Zoom range, style and kind of tile connections are not part of the address."""
        con = self._connection
        if con is None or con.protocol not in (XYZ, VT):
            return
        for res in results:
            if res.protocol not in (XYZ, VT):
                continue
            if not con.url.lower().split("?")[0].endswith(".json"):
                res.protocol = con.protocol
            res.title = con.name
            for lyr in res.layers:
                lyr.title = con.name
                lyr.links.update(con.tiles)

    def open_url(self, url, mode):
        self.cmb_mode.setCurrentIndex(max(0, self.cmb_mode.findData(mode or None)))
        self.ed_url.setText(url)
        if self.prober.is_running():
            self.prober.cancel(emit=False)
        self.run()

    def run(self):
        if self.prober.is_running():
            self._cancelled = True
            self.prober.cancel()
            return
        text = self.ed_url.text().strip()
        if not text:
            self.ed_url.setFocus()
            return
        if self._connection is not None and self._connection.url != text:
            self._connection = None
        S.use(self._connection.options if self._connection is not None else {})
        self._remember(text)
        mode = self.cmb_mode.currentData()
        S.set("mode_key", mode or "")
        self._cancelled, self._done, self._total = False, 0, 0
        self.prober.authcfg = S.get("authcfg")
        self.prober.timeout = S.get("timeout")
        self.prober.csw_max = S.get("csw_max_records")
        self.prober.csw_services_only = S.get("csw_services_only")
        # in OGC API mode prefer Features on double click; otherwise the chosen protocol
        label = pg.safe_label(text)
        if self._connection is not None and self._connection.name != text:
            label = f"{self._connection.name} – {label}"
        self.dock.begin(label, preferred="OAPIF" if mode == OAPI else mode)
        self.show_dock()
        self.btn_run.setText(tr("Cancel"))
        self.btn_run.setToolTip(tr("Stop probing"))
        self._set_running(True)
        self.prober.start(text, mode)

    def _on_probe_started(self, key):
        self._total += 1
        self.dock.add_pending(key)
        self._update_button()

    def _on_probe_finished(self, key, results, error):
        self._done += 1
        self._apply_connection(results)
        self.dock.set_result(key, results, error)
        self._update_button()

    def _set_running(self, running):
        self.btn_run.setProperty("running", "true" if running else "false")
        self.btn_run.style().unpolish(self.btn_run)
        self.btn_run.style().polish(self.btn_run)

    def _update_button(self):
        if self.prober.is_running():
            self.btn_run.setText(f"{tr('Cancel')} ({self._done}/{self._total})")

    def _on_finished(self):
        self.btn_run.setText(tr("Load"))
        self.btn_run.setToolTip(tr("Fetch GetCapabilities (Enter)"))
        self._set_running(False)
        self.dock.end(cancelled=self._cancelled)
        if not self._cancelled and not self.dock.services:
            self._message(tr("No working OGC service found at this address."), Qgis.MessageLevel.Warning, 6)

    # ------------------------------------------------------------------ CSW / ATOM
    def csw_search(self, text, start=1):
        service = self.dock.services.get(CSW)
        if service is None:
            return
        csw_query(service.url, text, S.get("csw_services_only"), S.get("csw_max_records"),
                  lambda res, err: self.dock.csw_search_done(res, err, append=start > 1),
                  authcfg=S.get("authcfg"), timeout_s=max(30, S.get("timeout")), start=start)

    def zoom_to(self, bbox):
        """Zoom the map canvas to a WGS84 extent (W, S, E, N) and flash it."""
        canvas = self.iface.mapCanvas()
        if canvas is None or not bbox:
            return
        w, s_, e, n = bbox
        s_, n = max(s_, -85.0), min(n, 85.0)   # Web Mercator cannot show the poles
        # some servers declare a point-sized extent – show at least ~500 m around it
        min_deg = 0.005
        if e - w < min_deg:
            cx = (w + e) / 2
            w, e = cx - min_deg / 2, cx + min_deg / 2
        if n - s_ < min_deg:
            cy = (s_ + n) / 2
            s_, n = cy - min_deg / 2, cy + min_deg / 2
        rect = QgsRectangle(w, s_, e, n)
        wgs84 = QgsCoordinateReferenceSystem("EPSG:4326")
        dest = canvas.mapSettings().destinationCrs()
        try:
            target = QgsCoordinateTransform(wgs84, dest, QgsProject.instance()).transformBoundingBox(rect)
        except Exception as ex:  # noqa: BLE001 - QgsCsException
            self._message(str(ex), Qgis.MessageLevel.Warning, 5)
            return
        if target.isEmpty():
            target.grow(max(target.width(), target.height(), 1.0) * 0.5 or 1.0)
        target.scale(1.05)
        canvas.setExtent(target)
        canvas.refresh()
        try:
            canvas.flashGeometries([QgsGeometry.fromRect(rect)], wgs84)
        except (AttributeError, TypeError):
            pass

    def open_atom(self, key):
        from .atom_dialog import AtomDialog
        row = self.dock.row(key)
        if row is None or "ATOM" not in row.layers:
            return
        dlg = AtomDialog(self.iface, row.layers["ATOM"], S.get("authcfg"), self.iface.mainWindow())
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dlg.destroyed.connect(lambda *_: self._dialogs.remove(dlg) if dlg in self._dialogs else None)
        self._dialogs.append(dlg)
        dlg.show()

    # ------------------------------------------------------------------ adding layers
    def _message(self, text, level, duration):
        self.iface.messageBar().pushMessage("Power OGC", text, level=level, duration=duration)

    def _extent_wgs84(self):
        canvas = self.iface.mapCanvas()
        if canvas is None:
            return None
        try:
            tr_ = QgsCoordinateTransform(canvas.mapSettings().destinationCrs(),
                                         QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance())
            r = tr_.transformBoundingBox(canvas.extent())
            return (r.xMinimum(), r.yMinimum(), r.xMaximum(), r.yMaximum())
        except Exception:  # noqa: BLE001 - the extent is only an optimisation
            return None

    def add_layers(self, protocol, keys):
        authcfg = S.get("authcfg")
        options = S.layer_options()
        if protocol == OAPIC:
            options["extent_wgs84"] = self._extent_wgs84()
            for key in keys:
                self._add_coverage(*self.dock.layer_for(protocol, key), authcfg, options)
            return
        jobs = [self.dock.layer_for(protocol, key) for key in keys]

        def done(layers, errors):
            if errors:
                self._message(tr("Could not add {n} layer(s): ").format(n=len(errors)) + "; ".join(errors[:3])
                              + " " + tr("(details: Log Messages panel, tab Power OGC)"),
                              Qgis.MessageLevel.Critical, 10)
            elif layers and protocol == "PG" and any("password=" in lyr.source() for lyr in layers):
                self._message(tr("Added {n} layer(s), but QGIS kept the password in the layer source – it will be "
                                 "saved in the project file as plain text.").format(n=len(layers)),
                              Qgis.MessageLevel.Warning, 10)
            elif layers and protocol == "PG" and any(QgsDataSourceUri(lyr.links["conn"]).password() for _s, lyr in jobs):
                self._message(tr("Added {n} layer(s). The password is not saved in the project – when it is opened "
                                 "again, QGIS will ask for it (or use a saved connection with an authentication "
                                 "configuration).").format(n=len(layers)), Qgis.MessageLevel.Success, 8)
            elif layers:
                self._message(tr("Added {n} layer(s) as {proto}").format(
                    n=len(layers), proto=PROTOCOL_LABELS[protocol]), Qgis.MessageLevel.Success, 3)

        names = ", ".join((lyr.title or lyr.name) for _s, lyr in jobs[:3]) + (
            f" (+{len(jobs) - 3})" if len(jobs) > 3 else "")
        slow = protocol in ("WCS", "PG") or len(jobs) > 3
        self._message(tr("Adding {proto}: {names}…").format(proto=PROTOCOL_LABELS[protocol], names=names)
                      + (" " + tr("(this may take a while – see the task bar)") if slow else ""),
                      Qgis.MessageLevel.Info, 3 if not slow else 8)
        add_layers_async(jobs, authcfg, options, done)

    def _add_coverage(self, service, layer, authcfg, options):
        name = layer.title or layer.name

        def done(lyr, err):
            if lyr is not None:
                self._message(tr("Coverage „{name}” added").format(name=name), Qgis.MessageLevel.Success, 4)
            else:
                self._message(tr("Coverage download failed: {err}").format(err=err), Qgis.MessageLevel.Critical, 10)

        try:
            download_coverage(service, layer, authcfg, options, done)
        except LoaderError as e:
            self._message(tr("Coverage download failed: {err}").format(err=e), Qgis.MessageLevel.Critical, 10)
            return
        self._message(tr("Downloading coverage „{name}”…").format(name=name), Qgis.MessageLevel.Info, 4)
