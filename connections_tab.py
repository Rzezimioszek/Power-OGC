# -*- coding: utf-8 -*-
"""The "Connections" tab (connections saved in QGIS) and the "Save in QGIS" dialog."""

import html

from qgis.PyQt.QtCore import QEvent, Qt, pyqtSignal
from qgis.PyQt.QtGui import QKeySequence
from qgis.PyQt.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QDialogButtonBox, QFormLayout, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QListView, QMenu, QMessageBox, QPushButton, QSpinBox, QStackedLayout, QToolButton, QVBoxLayout,
    QWidget,
)
from qgis.core import QgsApplication
from qgis.gui import QgsAuthConfigSelect, QgsNewHttpConnection

from . import connections as C
from . import theme
from .capabilities_parser import CSW, OAPIF, PG, PROTOCOL_LABELS, WCS, WFS, LayerInfo
from .i18n import tr
from .results_dock import ROLE_ROW, CardDelegate, Row, RowFilter, RowModel
from .widgets import FlowLayout, badge


class ConnectionsModel(RowModel):
    """The same cards as in the results; one connection = one card with one chip."""

    def set_connections(self, connections):
        self.beginResetModel()
        self.rows, self.by_key = [], {}
        for i, con in enumerate(connections):
            abstract = con.info
            if con.login:
                abstract += "\n" + tr("This connection stores a user name and password. Power OGC does not read "
                                      "them – use an authentication configuration in the connection instead.")
            # PostgreSQL and CSW cards take their second line from meta (CardDelegate._second_line)
            meta = {PG: {"geometry": con.info}, CSW: {"organisation": con.info}}.get(con.protocol, {})
            layer = LayerInfo(name=con.name, title=con.name, abstract="" if con.protocol == PG else abstract,
                              links={"connection": con}, meta=meta)
            row = Row(f"{con.protocol}:{con.name}:{i}", layer, i)
            row.layers[con.protocol] = layer
            self.rows.append(row)
            self.by_key[row.key] = row
        self.endResetModel()


def _connection(index):
    row = index.data(ROLE_ROW) if index.isValid() else None
    return next(iter(row.layers.values())).links["connection"] if row is not None else None


class ConnectionsTab(QWidget):
    loadRequested = pyqtSignal(object)      # connections.Connection
    changed = pyqtSignal()                  # a connection was edited or deleted

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pills = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 6, 4, 4)
        lay.setSpacing(6)
        self.pill_box = QWidget(self)
        self.pill_bar = FlowLayout(self.pill_box)
        lay.addWidget(self.pill_box)

        bar = QHBoxLayout()
        self.ed_filter = QLineEdit(self)
        self.ed_filter.setPlaceholderText(tr("Filter connections: name, address…"))
        self.ed_filter.setClearButtonEnabled(True)
        self.lbl_count = QLabel("", self)
        self.lbl_count.setObjectName("mutedLabel")
        self.btn_refresh = QToolButton(self)
        self.btn_refresh.setIcon(QgsApplication.getThemeIcon("/mActionRefresh.svg"))
        self.btn_refresh.setToolTip(tr("Read the connections from QGIS again"))
        bar.addWidget(self.ed_filter, 1)
        bar.addWidget(self.lbl_count)
        bar.addWidget(self.btn_refresh)
        lay.addLayout(bar)

        self.model = ConnectionsModel(self)
        self.proxy = RowFilter(self)
        self.proxy.setSourceModel(self.model)
        self.proxy.setDynamicSortFilter(False)
        self.view = QListView(self)
        self.view.setModel(self.proxy)
        self.delegate = CardDelegate(self.view)
        self.view.setItemDelegate(self.delegate)
        self.view.setUniformItemSizes(True)
        self.view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.view.setMouseTracking(True)
        self.view.setFrameShape(QFrame.Shape.NoFrame)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.view.setObjectName("cardList")
        self.lbl_empty = QLabel(self)
        self.lbl_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_empty.setWordWrap(True)
        self.lbl_empty.setObjectName("mutedLabel")
        self.lbl_empty.setStyleSheet("padding: 24px;")
        stack_box = QWidget(self)
        self.stack = QStackedLayout(stack_box)
        self.stack.addWidget(self.view)
        self.stack.addWidget(self.lbl_empty)
        lay.addWidget(stack_box, 1)

        bottom = QHBoxLayout()
        self.btn_edit = QPushButton(QgsApplication.getThemeIcon("/symbologyEdit.svg"), tr("Edit…"), self)
        self.btn_edit.setToolTip(tr("Change the name, address or options of the connection"))
        self.btn_delete = QPushButton(QgsApplication.getThemeIcon("/mActionDeleteSelected.svg"), tr("Delete…"), self)
        self.btn_delete.setToolTip(tr("Delete the selected connections from QGIS (Del)"))
        self.btn_load = QPushButton(tr("Load"), self)
        self.btn_load.setObjectName("loadButton")
        bottom.addWidget(self.btn_edit)
        bottom.addWidget(self.btn_delete)
        bottom.addStretch()
        bottom.addWidget(self.btn_load)
        lay.addLayout(bottom)

        self.ed_filter.textChanged.connect(self._on_filter)
        self.btn_refresh.clicked.connect(self.refresh)
        self.btn_load.clicked.connect(lambda: self._load(self.view.currentIndex()))
        self.btn_edit.clicked.connect(lambda: self._edit(self.view.currentIndex()))
        self.btn_delete.clicked.connect(self._delete)
        self.view.installEventFilter(self)
        self.view.doubleClicked.connect(self._load)
        self.delegate.chipClicked.connect(lambda index, _chip: self._load(index))
        self.view.customContextMenuRequested.connect(self._context_menu)
        self.view.selectionModel().selectionChanged.connect(lambda *_: self._update())
        self._update()

    # ------------------------------------------------------------------ content
    def refresh(self):
        current = _connection(self.view.currentIndex())
        connections = C.all_connections()
        self._set_pills(connections)
        self.model.set_connections(connections)
        self._apply_pills()
        if current is not None:
            for i in range(self.proxy.rowCount()):
                con = _connection(self.proxy.index(i, 0))
                if (con.protocol, con.name) == (current.protocol, current.name):
                    self.view.setCurrentIndex(self.proxy.index(i, 0))
                    break
        self._update()

    def _set_pills(self, connections):
        counts = {}
        for con in connections:
            counts[con.protocol] = counts.get(con.protocol, 0) + 1
        hidden = {p for p, b in self._pills.items() if not b.isChecked()}
        for b in self._pills.values():
            self.pill_bar.removeWidget(b)
            b.deleteLater()
        self._pills = {}
        for p, n in counts.items():
            b = QToolButton(self.pill_box)
            b.setText(f"{PROTOCOL_LABELS[p]} ({n})")
            b.setCheckable(True)
            b.setChecked(p not in hidden)
            b.setStyleSheet(theme.pill_style(p, "ok"))
            b.setToolTip(tr("Click to show/hide the connections of this kind"))
            b.toggled.connect(lambda _on: self._apply_pills())
            self.pill_bar.addWidget(b)
            b.show()
            self._pills[p] = b
        self.pill_box.setVisible(len(counts) > 1)

    def _apply_pills(self):
        self.proxy.set_protocols([p for p, b in self._pills.items() if b.isChecked()])
        self._update()

    def _on_filter(self, text):
        self.proxy.set_text(text)
        self._update()

    def _update(self):
        shown, total = self.proxy.rowCount(), self.model.rowCount()
        self.lbl_count.setText(f"{shown}" if shown == total else f"{shown} / {total}")
        self.lbl_empty.setText(
            tr("No connections saved in QGIS yet.\n\nLoad a service and press „Save in QGIS” on the Service tab.")
            if not total else tr("No connection matches the filter."))
        self.stack.setCurrentWidget(self.view if shown else self.lbl_empty)
        n = len(self._selected())
        self.btn_load.setEnabled(n == 1)
        self.btn_edit.setEnabled(n == 1)
        self.btn_delete.setEnabled(n > 0)
        self.btn_delete.setText(tr("Delete…") if n < 2 else tr("Delete ({n})…").format(n=n))

    # ------------------------------------------------------------------ actions
    def eventFilter(self, obj, event):
        if obj is self.view and event.type() == QEvent.Type.KeyPress and event.matches(
                QKeySequence.StandardKey.Delete):
            self._delete()
            return True
        return super().eventFilter(obj, event)

    def _selected(self):
        indexes = sorted(self.view.selectionModel().selectedIndexes(), key=lambda i: i.row())
        return [c for c in (_connection(i) for i in indexes) if c is not None]

    def _edit(self, index):
        con = _connection(index)
        if con is None:
            return
        if con.protocol in C.EDIT_FIELDS:
            dlg = EditDialog(con, self.window())
            if not dlg.exec():
                return
            name = dlg.saved_name
        else:
            # WMS / WMTS, WFS / OGC API Features and WCS: the dialog QGIS itself uses
            types = getattr(QgsNewHttpConnection, "ConnectionType", QgsNewHttpConnection)
            service, kind = {WFS: ("WFS", types.ConnectionWfs), OAPIF: ("WFS", types.ConnectionWfs),
                             WCS: ("WCS", types.ConnectionWcs)}.get(con.protocol, ("WMS", types.ConnectionWms))
            dlg = QgsNewHttpConnection(self.window(), kind, service, con.name)
            if not dlg.exec():
                return
            name = dlg.name() if hasattr(dlg, "name") else con.name
        self.refresh()
        for i in range(self.proxy.rowCount()):
            new = _connection(self.proxy.index(i, 0))
            if new.name == name and (new.protocol == con.protocol or con.protocol not in C.EDIT_FIELDS):
                self.view.setCurrentIndex(self.proxy.index(i, 0))
                break
        self.changed.emit()

    def _delete(self):
        cons = self._selected()
        if not cons:
            return
        shown = "\n".join(f"•  {c.name}  ({PROTOCOL_LABELS[c.protocol]})" for c in cons[:10])
        if len(cons) > 10:
            shown += "\n" + tr("…and {n} more").format(n=len(cons) - 10)
        box = QMessageBox(QMessageBox.Icon.Warning, tr("Delete connections"), tr(
            "Delete from QGIS ({n}):\n\n{list}\n\nThis cannot be undone. Layers already added to projects "
            "stay.").format(n=len(cons), list=shown), QMessageBox.StandardButton.NoButton, self.window())
        yes = box.addButton(tr("Delete"), QMessageBox.ButtonRole.DestructiveRole)
        no = box.addButton(tr("Cancel"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(no)
        box.setEscapeButton(no)
        box.exec()
        if box.clickedButton() is not yes:
            return
        errors = []
        for con in cons:
            try:
                C.delete(con)
            except ValueError as e:
                errors.append(f"{con.name}: {e}")
        self.view.clearSelection()
        self.view.setCurrentIndex(self.proxy.index(-1, -1))
        self.refresh()
        self.changed.emit()
        if errors:
            QMessageBox.warning(self.window(), "Power OGC", "\n".join(errors))

    def _load(self, index):
        con = _connection(index)
        if con is not None:
            self.loadRequested.emit(con)

    def _context_menu(self, pos):
        index = self.view.indexAt(pos)
        con = _connection(index)
        if con is None:
            return
        menu = QMenu(self)
        menu.addAction(tr("Load"), lambda: self._load(index))
        menu.addAction(tr("Edit…"), lambda: self._edit(index))
        menu.addAction(self.btn_delete.text(), self._delete)
        menu.addSeparator()
        menu.addAction(tr("Copy name"), lambda: QApplication.clipboard().setText(con.name))
        if con.protocol != PG:
            menu.addAction(tr("Copy service address"), lambda: QApplication.clipboard().setText(con.info))
        menu.exec(self.view.viewport().mapToGlobal(pos))


class SaveDialog(QDialog):
    """Name of the new QGIS connection; warns about taken names, access keys and passwords."""

    def __init__(self, con, parent=None):
        super().__init__(parent)
        self.con = con
        self.setObjectName("powerOgcSettings")
        self.setWindowTitle(tr("Save in QGIS"))
        self.setMinimumWidth(440)
        self._taken = {n.lower() for n in C.names(con.protocol)}
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(badge(con.protocol, PROTOCOL_LABELS[con.protocol]), 0, Qt.AlignmentFlag.AlignTop)
        url = QLabel(html.escape(C.display_url(con)))
        url.setObjectName("mutedLabel")
        url.setWordWrap(True)
        top.addWidget(url, 1)
        lay.addLayout(top)
        lay.addWidget(QLabel(tr("Connection name:")))
        self.ed_name = QLineEdit(con.name, self)
        self.ed_name.selectAll()
        lay.addWidget(self.ed_name)
        self.lbl_error = QLabel("", self)
        self.lbl_error.setStyleSheet(f"color: {theme.ERROR_COLOR};")
        lay.addWidget(self.lbl_error)
        notes = []
        if con.protocol == PG:
            notes.append(tr("The password is not saved – QGIS will ask for it, or set an authentication "
                            "configuration in the connection."))
        elif C.has_secret(con.url):
            notes.append(tr("The address contains an access key. QGIS will store it as plain text."))
        if con.options:
            notes.append(tr("Current settings saved with the connection: {list}").format(
                list=", ".join(C.option_labels(con.options))))
        for note in notes:
            lbl = QLabel(html.escape(note), self)
            lbl.setWordWrap(True)
            lbl.setObjectName("mutedLabel")
            lay.addWidget(lbl)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel, self)
        self.btn_save = box.button(QDialogButtonBox.StandardButton.Save)
        self.btn_save.setText(tr("Save"))
        box.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("Cancel"))
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay.addWidget(box)
        theme.apply(self)
        self.ed_name.textChanged.connect(self._check)
        self._check()

    def name(self):
        return C.clean_name(self.ed_name.text())

    def _check(self, *_):
        name = self.name()
        error = tr("Enter a name") if not name else tr(
            "A connection with this name already exists") if name.lower() in self._taken else ""
        self.lbl_error.setText(error)
        self.btn_save.setEnabled(not error)


class EditDialog(QDialog):
    """Name, address and basic options of an XYZ, vector tile, CSW or PostgreSQL connection."""

    def __init__(self, con, parent=None):
        super().__init__(parent)
        self.con = con
        self.saved_name = con.name
        self.setObjectName("powerOgcSettings")
        self.setWindowTitle(tr("Edit connection"))
        self.setMinimumWidth(480)
        self._old = C.values(con)
        self._taken = {n.lower() for n in C.names(con.protocol)} - {con.name.lower()}
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(badge(con.protocol, PROTOCOL_LABELS[con.protocol]))
        top.addStretch()
        lay.addLayout(top)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.ed_name = QLineEdit(con.name, self)
        form.addRow(tr("Connection name:"), self.ed_name)
        labels = {"url": tr("Address:"), "style": tr("Style address:"), "zmin": tr("Min. zoom level:"),
                  "zmax": tr("Max. zoom level:"), "authcfg": tr("Authentication:"), "service": tr("Service:"),
                  "host": tr("Host:"), "port": tr("Port:"), "database": tr("Database:")}
        self._widgets = {}
        for field, value in self._old.items():
            if field in ("zmin", "zmax"):
                w = QSpinBox(self)
                w.setRange(-1, 30)
                w.setSpecialValueText(tr("not set"))
                try:
                    w.setValue(int(value) if value != "" else 0 if field == "zmin" else -1)
                except ValueError:
                    w.setValue(-1)
            elif field == "authcfg":
                w = QgsAuthConfigSelect(self)
                w.setConfigId(str(value))
            else:
                w = QLineEdit(str(value), self)
                w.setCursorPosition(0)
                w.textChanged.connect(self._check)
            self._widgets[field] = w
            form.addRow(labels[field], w)
        self._start = self._current()
        lay.addLayout(form)
        if con.protocol == PG:
            note = QLabel(tr("The user name, password and SSL mode stay unchanged – edit them in the QGIS Browser."),
                          self)
            note.setObjectName("mutedLabel")
            note.setWordWrap(True)
            lay.addWidget(note)
        self.lbl_error = QLabel("", self)
        self.lbl_error.setWordWrap(True)
        self.lbl_error.setStyleSheet(f"color: {theme.ERROR_COLOR};")
        lay.addWidget(self.lbl_error)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel, self)
        self.btn_save = box.button(QDialogButtonBox.StandardButton.Save)
        self.btn_save.setText(tr("Save"))
        box.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("Cancel"))
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay.addWidget(box)
        theme.apply(self)
        self.ed_name.textChanged.connect(self._check)
        self._check()

    def _current(self):
        return {f: w.value() if isinstance(w, QSpinBox) else w.configId() if isinstance(w, QgsAuthConfigSelect)
                else w.text().strip() for f, w in self._widgets.items()}

    def _check(self, *_):
        typed = self.ed_name.text()
        name = typed if typed == self.con.name else C.clean_name(typed)
        now = self._current()
        error = ""
        if not name:
            error = tr("Enter a name")
        elif name.lower() in self._taken:
            error = tr("A connection with this name already exists")
        elif "url" in now and not now["url"]:
            error = tr("Enter an address")
        elif "port" in now and now["port"] and not now["port"].isdigit():
            error = tr("The port must be a number")
        self.lbl_error.setText(error)
        self.btn_save.setEnabled(not error)

    def accept(self):
        now = self._current()
        try:
            self.saved_name = C.update(self.con, self.ed_name.text(),
                                       {f: v for f, v in now.items() if v != self._start[f]})
        except ValueError as e:
            self.lbl_error.setText(str(e))
            return
        super().accept()
