# -*- coding: utf-8 -*-
"""ATOM data set browser: files of one entry (from the service feed or its data set feed),
download to a folder and optionally add to the map. Same workflow as in Power EZiUDP."""

import html
import os

from qgis.PyQt.QtCore import Qt, QStandardPaths
from qgis.PyQt.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QFileDialog, QHBoxLayout, QLabel, QProgressBar,
    QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)
from qgis.core import QgsApplication, QgsMessageLog, Qgis

from . import settings as S
from . import sources as SRC
from . import theme
from .capabilities_parser import CapabilitiesError
from .i18n import tr, count
from .layer_loader import Download, add_file_to_project
from .net import Fetch

ROLE = Qt.ItemDataRole.UserRole


class AtomDialog(QDialog):
    def __init__(self, iface, layer, authcfg="", parent=None):
        super().__init__(parent)
        self.iface = iface
        self.layer = layer
        self.authcfg = authcfg
        self.setObjectName("powerOgcSettings")
        self.setWindowTitle(tr("ATOM – {title}").format(title=layer.title))
        self.resize(820, 480)
        self._queue, self._download, self._add_after, self._done = [], None, False, 0

        lay = QVBoxLayout(self)
        self.header = QLabel(f"<b>{html.escape(layer.title)}</b><br>"
                             f"<span style='color:gray'>{html.escape(layer.name)}</span>")
        self.header.setWordWrap(True)
        lay.addWidget(self.header)
        self.tree = QTreeWidget(self)
        self.tree.setHeaderLabels([tr("Data set / file"), tr("Format"), "CRS", tr("Size")])
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setColumnWidth(0, 430)
        self.tree.itemSelectionChanged.connect(self._update_buttons)
        self.tree.itemDoubleClicked.connect(lambda item, _c: self._start(add=True) if self._links(item) else None)
        lay.addWidget(self.tree, 1)
        self.progress = QProgressBar(self)
        self.progress.hide()
        self.status = QLabel("", self)
        self.status.setObjectName("statusLabel")
        self.status.setWordWrap(True)
        lay.addWidget(self.progress)
        lay.addWidget(self.status)

        buttons = QHBoxLayout()
        self.btn_add = QPushButton(QgsApplication.getThemeIcon("/downloading_svg.svg"), tr("Download and add to map"), self)
        self.btn_add.setObjectName("loadButton")
        self.btn_save = QPushButton(tr("Download…"), self)
        self.btn_copy = QPushButton(tr("Copy link"), self)
        self.btn_cancel = QPushButton(tr("Stop"), self)
        self.btn_cancel.hide()
        close = QPushButton(tr("Close"), self)
        self.btn_add.clicked.connect(lambda: self._start(add=True))
        self.btn_save.clicked.connect(lambda: self._start(add=False))
        self.btn_copy.clicked.connect(lambda: QApplication.clipboard().setText(
            "\n".join(lnk["href"] for lnk in self._selected())))
        self.btn_cancel.clicked.connect(self._cancel)
        close.clicked.connect(self.close)
        for b in (self.btn_add, self.btn_save, self.btn_copy, self.btn_cancel):
            buttons.addWidget(b)
        buttons.addStretch()
        buttons.addWidget(close)
        lay.addLayout(buttons)
        theme.apply(self)

        if layer.links.get("files"):
            self._fill([(layer.title, layer.crs, layer.links["files"])])
        if layer.links.get("feed"):
            self.status.setText(tr("Loading the data set feed…"))
            self._fetch = Fetch(layer.links["feed"], self._feed_loaded, authcfg=authcfg,
                                timeout_s=max(30, S.get("timeout")))
        elif not layer.links.get("files"):
            self.status.setText(tr("This entry has no files to download."))
        self._update_buttons()

    # ------------------------------------------------------------------ list
    def _feed_loaded(self, data, status, error):
        if error:
            self.status.setText(tr("Could not load the data set feed: {err}").format(err=error))
            return
        try:
            entries = SRC.atom_files(data, self.layer.links["feed"])
        except CapabilitiesError as e:
            self.status.setText(tr("Could not load the data set feed: {err}").format(err=e))
            return
        self.tree.clear()
        self._fill(entries)

    def _fill(self, entries):
        n = 0
        for title, crs, files in entries:
            parent = None
            if len(entries) > 1:
                parent = QTreeWidgetItem([title, "", ", ".join(crs), ""])
                self.tree.addTopLevelItem(parent)
                parent.setExpanded(len(entries) <= 4)
            for link in files:
                item = QTreeWidgetItem([link["title"] or SRC.atom_file_name(link["href"], link["type"]),
                                        SRC.atom_format(link["href"], link["type"]), ", ".join(crs),
                                        SRC.human_size(link["length"])])
                item.setToolTip(0, link["href"])
                item.setData(0, ROLE, link)
                (parent.addChild(item) if parent else self.tree.addTopLevelItem(item))
                n += 1
        self.status.setText(tr("Files: {n}. Select files and download them.").format(n=n) if n
                            else tr("This entry has no files to download."))
        self._update_buttons()

    def _links(self, item):
        link = item.data(0, ROLE)
        if link:
            return [link]
        return [x for i in range(item.childCount()) for x in self._links(item.child(i))]

    def _selected(self):
        out, seen = [], set()
        for item in self.tree.selectedItems():
            for link in self._links(item):
                if link["href"] not in seen:
                    seen.add(link["href"])
                    out.append(link)
        return out

    def _update_buttons(self):
        has, busy = bool(self._selected()), self._download is not None
        self.btn_add.setEnabled(has and not busy)
        self.btn_save.setEnabled(has and not busy)
        self.btn_copy.setEnabled(has)

    # ------------------------------------------------------------------ download
    def _start(self, add):
        links = self._selected()
        if not links:
            return
        folder = S.get("atom_dir")
        if not folder or not os.path.isdir(folder):
            start = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
            folder = QFileDialog.getExistingDirectory(self, tr("Folder for downloaded files"), start)
            if not folder:
                return
        self._queue = [(lnk, self._target(folder, SRC.atom_file_name(lnk["href"], lnk["type"], lnk["title"])))
                       for lnk in links]
        self._add_after, self._done = add, 0
        self.progress.setValue(0)
        self.progress.show()
        self.btn_cancel.show()
        self._next()

    @staticmethod
    def _target(folder, name):
        base, ext = os.path.splitext(name)
        path, n = os.path.join(folder, name), 1
        while os.path.exists(path):
            path, n = os.path.join(folder, f"{base}_{n}{ext}"), n + 1
        return path

    def _next(self):
        if not self._queue:
            return self._finish()
        link, path = self._queue.pop(0)
        self.status.setText(tr("Downloading: {name} → {path}").format(name=os.path.basename(path), path=path))
        self._download = Download(link["href"], path, self.authcfg,
                                  lambda ok, err, lnk=link, p=path: self._after(lnk, p, ok, err), self._progress)
        self._update_buttons()

    def _progress(self, received, total):
        if total > 0:
            self.progress.setMaximum(100)
            self.progress.setValue(int(100 * received / total))
        else:
            self.progress.setMaximum(0)

    def _after(self, link, path, ok, error):
        self._download = None
        if error == tr("cancelled"):
            self._queue = []
            self.status.setText(tr("Download stopped."))
            return self._finish(cancelled=True)
        name = os.path.basename(path)
        if ok:
            self._done += 1
            if self._add_after:
                n = add_file_to_project(path, os.path.splitext(name)[0])
                bar = self.iface.messageBar()
                if n:
                    bar.pushMessage("Power OGC", tr("Added {n} from {file}").format(n=count(n, "layer"), file=name),
                                    level=Qgis.MessageLevel.Success, duration=4)
                else:
                    bar.pushMessage("Power OGC", tr("Downloaded {file}, but QGIS found no layers in it: {path}").format(
                        file=name, path=path), level=Qgis.MessageLevel.Warning, duration=8)
        else:
            QgsMessageLog.logMessage(f"ATOM {link['href']}: {error}", "Power OGC", Qgis.MessageLevel.Warning)
            self.iface.messageBar().pushMessage("Power OGC", tr("Could not download {file}: {err}").format(
                file=name, err=error), level=Qgis.MessageLevel.Warning, duration=8)
        self._next()

    def _cancel(self):
        self._queue = []
        if self._download is not None:
            self._download.cancel()

    def _finish(self, cancelled=False):
        self.progress.hide()
        self.btn_cancel.hide()
        if not cancelled:
            self.status.setText(tr("Downloaded files: {n}.").format(n=self._done))
        self._update_buttons()

    def closeEvent(self, event):
        self._cancel()
        super().closeEvent(event)
