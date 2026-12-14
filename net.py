# -*- coding: utf-8 -*-
"""Asynchronous GET through QgsNetworkAccessManager (proxy, SSL, authcfg) with its own timeout."""

from qgis.PyQt.QtCore import QObject, QTimer, QUrl
from qgis.PyQt.QtNetwork import QNetworkReply, QNetworkRequest
from qgis.core import QgsApplication, QgsNetworkAccessManager

from .i18n import tr

_active = set()   # keep running requests alive until they call back


class Fetch(QObject):
    """Fetch(url, callback) – callback(data: bytes, status: int | None, error: str) on the main thread."""

    def __init__(self, url, callback, accept=None, authcfg="", timeout_s=10, parent=None):
        super().__init__(parent)
        self.url = url
        self._callback = callback
        self._timed_out = False
        self._done = False
        req = QNetworkRequest(QUrl.fromEncoded(url.encode("utf-8")))
        try:
            req.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
        except AttributeError:
            pass
        if accept:
            req.setRawHeader(b"Accept", accept.encode())
        if authcfg:
            res = QgsApplication.authManager().updateNetworkRequest(req, authcfg)
            if isinstance(res, tuple) and isinstance(res[-1], QNetworkRequest):  # SIP_INOUT
                req = res[-1]
        self._reply = QgsNetworkAccessManager.instance().get(req)
        if authcfg:
            QgsApplication.authManager().updateNetworkReply(self._reply, authcfg)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)
        self._timer.start(int(timeout_s * 1000))
        self._timeout_s = timeout_s
        self._reply.finished.connect(self._on_finished)
        _active.add(self)

    def abort(self):
        """Stop without calling back."""
        self._done = True
        self._timer.stop()
        reply, self._reply = self._reply, None
        if reply is not None:
            try:
                reply.finished.disconnect()
            except (TypeError, RuntimeError):
                pass
            if reply.isRunning():
                reply.abort()
            reply.deleteLater()
        _active.discard(self)

    def _on_timeout(self):
        if self._reply is not None and self._reply.isRunning():
            self._timed_out = True
            self._reply.abort()

    def _on_finished(self):
        reply = self._reply
        if reply is None or self._done:
            return
        self._done = True
        self._timer.stop()
        data = bytes(reply.readAll()) if reply.isOpen() else b""
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        error = ""
        if self._timed_out:
            error = tr("timed out ({s} s)").format(s=self._timeout_s)
        elif reply.error() != QNetworkReply.NetworkError.NoError and not data:
            error = f"HTTP {status}: {reply.errorString()}" if status else reply.errorString()
        self._reply = None
        reply.deleteLater()
        _active.discard(self)
        self._callback(data, int(status) if status else None, error)
