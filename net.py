# -*- coding: utf-8 -*-
"""Asynchronous GET through QgsNetworkAccessManager (proxy, SSL, authcfg) with its own timeout."""

from qgis.PyQt.QtCore import QObject, QTimer, QUrl
from qgis.PyQt.QtNetwork import QNetworkReply, QNetworkRequest
from qgis.core import QgsApplication, QgsNetworkAccessManager

from .i18n import tr

_active = set()   # keep running requests alive until they call back


class Fetch(QObject):
    """Fetch(url, callback) – callback(data: bytes, status: int | None, error: str) on the main thread.

    headers_only=True: stop as soon as the response headers arrive (nothing is downloaded or cached)
    and call back with a dict of lower-case header names instead of the data.
    """

    def __init__(self, url, callback, accept=None, authcfg="", timeout_s=10, parent=None,
                 headers=None, method="GET", headers_only=False):
        super().__init__(parent)
        self.url = url
        self._callback = callback
        self._timed_out = False
        self._done = False
        self._headers_only = headers_only
        req = QNetworkRequest(QUrl.fromEncoded(url.encode("utf-8")))
        try:
            req.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
        except AttributeError:
            pass
        if accept:
            req.setRawHeader(b"Accept", accept.encode())
        for name, value in (headers or {}).items():
            req.setRawHeader(name.encode(), value.encode())
        if headers_only:   # a cached answer would carry the headers of an earlier request
            req.setAttribute(QNetworkRequest.Attribute.CacheLoadControlAttribute,
                             QNetworkRequest.CacheLoadControl.AlwaysNetwork)
            req.setAttribute(QNetworkRequest.Attribute.CacheSaveControlAttribute, False)
        if authcfg:
            res = QgsApplication.authManager().updateNetworkRequest(req, authcfg)
            if isinstance(res, tuple) and isinstance(res[-1], QNetworkRequest):  # SIP_INOUT
                req = res[-1]
        nam = QgsNetworkAccessManager.instance()
        self._reply = nam.get(req) if method == "GET" else nam.sendCustomRequest(req, method.encode())
        if authcfg:
            QgsApplication.authManager().updateNetworkReply(self._reply, authcfg)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)
        self._timer.start(int(timeout_s * 1000))
        self._timeout_s = timeout_s
        self._reply.finished.connect(self._on_finished)
        if headers_only:
            self._reply.metaDataChanged.connect(self._on_headers)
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

    @staticmethod
    def _header_dict(reply):
        return {bytes(k).decode("latin-1").lower(): bytes(v).decode("latin-1")
                for k, v in reply.rawHeaderPairs()}

    def _on_headers(self):
        reply = self._reply
        if reply is None or self._done:
            return
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        if not status or 300 <= int(status) < 400:
            return   # redirects are followed; wait for the final answer
        headers = self._header_dict(reply)
        self.abort()
        self._callback(headers, int(status), "")

    def _on_finished(self):
        reply = self._reply
        if reply is None or self._done:
            return
        self._done = True
        self._timer.stop()
        data = bytes(reply.readAll()) if reply.isOpen() and not self._headers_only else b""
        if self._headers_only:
            data = self._header_dict(reply)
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
