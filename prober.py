# -*- coding: utf-8 -*-
"""Parallel, asynchronous probing of one address.

All requests go through QgsNetworkAccessManager (net.Fetch), so QGIS proxy, SSL exceptions
and authentication configurations (authcfg) apply. Every request has its own timeout;
a dead WFS never blocks a fast WMS. PostgreSQL is listed in a QgsTask.
"""

from urllib.parse import quote

from qgis.PyQt.QtCore import QObject, pyqtSignal
from qgis.core import QgsApplication, QgsTask

from . import pg
from . import sources as SRC
from . import url_utils as U
from .capabilities_parser import (
    WMS, WMTS, WCS, WFS, CapabilitiesError, PROTOCOL_LABELS,
    parse_xml_capabilities, parse_oapi, is_oapi_landing,
)
from .i18n import tr
from .net import Fetch
from .safexml import fromstring as xml_fromstring, ParseError as XmlParseError

# probe keys
OAPI = "OAPI"     # one probe, may yield Features, Tiles, Maps and Coverages
CSW_P = "CSW"
RAW = "RAW"       # the address as-is: ATOM feed, TileJSON/style.json, a static Capabilities document
ATOM_P = "ATOM"   # explicit ATOM mode (RAW that reports errors)
TILES = "TILES"   # XYZ / vector tile template, TileJSON, style.json, ArcGIS VectorTileServer
PG_P = "PG"
OWS_PROBES = (WMS, WMTS, WCS, WFS)
AUTO_PROBES = OWS_PROBES + (OAPI, CSW_P, RAW)
SILENT = (RAW,)   # failures of these probes are not shown to the user

JSON_ACCEPT = "application/json"


def _looks_like_json(data):
    return data[:64].lstrip()[:1] in (b"{", b"[")


def plan(url, mode):
    """Which probes to run for this input and toolbar mode (None = Auto)."""
    if mode:
        return [mode]
    if pg.looks_like_pg(url):
        return [PG_P]
    if SRC.is_tile_template(url):
        return [TILES]
    if U.is_direct_document(url):
        return [RAW]
    return list(AUTO_PROBES)


class OgcProber(QObject):
    probeStarted = pyqtSignal(str)                  # key
    probeFinished = pyqtSignal(str, object, str)    # key, [ServiceResult], error
    finished = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._fetches = set()
        self._pending = set()
        self._oapi = {}
        self._task = None
        self._gen = 0
        self.authcfg = ""
        self.timeout = 10
        self.csw_max = 30
        self.csw_services_only = True

    # ------------------------------------------------------------------ API
    def is_running(self):
        return bool(self._pending)

    def start(self, url, mode=None):
        self.cancel(emit=False)
        self._gen += 1
        text = url.strip()
        is_pg = mode == PG_P or (mode is None and pg.looks_like_pg(text))
        self._url = text if ("://" in text or is_pg) else "https://" + text
        self._base = self._url if is_pg else U.normalize_url(self._url)[0]
        self._direct = not is_pg and U.is_direct_document(self._url)
        self._oapi = {}
        for key in plan(text, mode):
            self._pending.add(key)
            self.probeStarted.emit(key)
            starter = "ows" if key in OWS_PROBES else key.lower()
            getattr(self, "_start_" + starter)(key)

    def cancel(self, emit=True):
        was = self.is_running()
        pending = list(self._pending)
        self._pending.clear()
        for f in list(self._fetches):
            f.abort()
        self._fetches.clear()
        self._gen += 1
        if emit and was:
            for key in pending:
                self.probeFinished.emit(key, [], tr("cancelled"))
            self.finished.emit()

    # ------------------------------------------------------------------ plumbing
    def _get(self, url, on_done, accept=None, timeout=None):
        gen = self._gen
        holder = {}

        def cb(data, status, error):
            self._fetches.discard(holder.get("f"))
            if gen == self._gen:
                on_done(data, status, error)

        holder["f"] = Fetch(url, cb, accept=accept, authcfg=self.authcfg, timeout_s=timeout or self.timeout)
        self._fetches.add(holder["f"])

    def _done(self, key, results, error=""):
        if key not in self._pending:
            return
        self._pending.discard(key)
        self.probeFinished.emit(key, results, "" if key in SILENT and not results else error)
        if not self._pending:
            self.finished.emit()

    @staticmethod
    def _http(status, msg):
        return f"HTTP {status}: {msg}" if status and status >= 400 else msg

    # ------------------------------------------------------------------ OWS
    def _start_ows(self, key):
        url = U.ows_capabilities_url(self._base, key)

        def done(data, status, error):
            if error:
                return self._done(key, [], error)
            try:
                res = parse_xml_capabilities(data, base_url=self._base, capabilities_url=url)
            except CapabilitiesError as e:
                return self._done(key, [], self._http(status, str(e)))
            if res.protocol != key:
                return self._done(key, [], tr("server answered with a {got} document instead of {want}").format(
                    got=PROTOCOL_LABELS[res.protocol], want=key))
            self._done(key, [res])

        self._get(url, done)

    # ------------------------------------------------------------------ OGC API
    def _start_oapi(self, key):
        self._landing = U.oapi_landing_url(self._base)
        for part, url in (("landing", self._landing), ("collections", U.oapi_path(self._landing, "collections"))):
            self._oapi_get(part, url, retried=False)

    def _oapi_get(self, part, url, retried):
        def done(data, status, error):
            if not error and not _looks_like_json(data) and not retried:
                # some servers ignore Accept and serve HTML -> retry once with ?f=json
                return self._oapi_get(part, U.oapi_json_url(url), True)
            self._oapi[part] = (None if error else data, error, status)
            if len(self._oapi) == 2:
                self._finish_oapi()

        self._get(url, done, accept=JSON_ACCEPT)

    def _finish_oapi(self):
        landing, l_err, _ = self._oapi["landing"]
        colls, c_err, c_status = self._oapi["collections"]
        if landing is None and colls is None:
            return self._done(OAPI, [], c_err or l_err or tr("no response"))
        if colls is None and landing is not None and not is_oapi_landing(landing):
            return self._done(OAPI, [], tr("not an OGC API"))
        try:
            results = parse_oapi(landing, colls, self._landing,
                                 lambda cid: U.oapi_path(self._landing, "collections/" + quote(cid, safe="")))
        except CapabilitiesError as e:
            return self._done(OAPI, [], self._http(c_status, str(e)))
        self._done(OAPI, results)

    # ------------------------------------------------------------------ CSW
    def _start_csw(self, key):
        # catalogue searches are much heavier than GetCapabilities – give them at least 30 s
        csw_query(self._base, "", self.csw_services_only, self.csw_max,
                  lambda res, err: self._done(key, [res] if res else [], err),
                  authcfg=self.authcfg, timeout_s=max(30, self.timeout),
                  getter=lambda url, cb: self._get(url, cb, timeout=max(30, self.timeout)))

    # ------------------------------------------------------------------ the address as-is
    def _start_raw(self, key):
        self._get(self._url, lambda d, s, e: self._raw_done(key, d, s, e))

    _start_atom = _start_raw

    def _raw_done(self, key, data, status, error):
        if error:
            return self._done(key, [], error)
        if _looks_like_json(data):
            res = SRC.parse_json_tile_source(data, self._url)
            return self._done(key, [res] if res else [], "" if res else tr("not an ATOM feed"))
        try:
            root = xml_fromstring(data)
        except XmlParseError as e:
            return self._done(key, [], self._http(status, tr("invalid XML ({err})").format(err=e)))
        if SRC.is_atom(root):
            try:
                return self._done(key, [SRC.parse_atom(data, self._url)])
            except CapabilitiesError as e:
                return self._done(key, [], str(e))
        if self._direct and key == RAW:
            # a static Capabilities document (e.g. RESTful WMTS .../WMTSCapabilities.xml)
            try:
                res = parse_xml_capabilities(data, base_url=self._base, capabilities_url=self._url)
            except CapabilitiesError as e:
                return self._done(key, [], self._http(status, str(e)))
            if res.protocol in (WMS, WFS, WCS):
                res.url = self._base
            return self._done(key, [res])
        self._done(key, [], tr("not an ATOM feed"))

    # ------------------------------------------------------------------ tiles
    def _start_tiles(self, key):
        if not SRC.is_tile_template(self._url):
            # TileJSON, style.json or an ArcGIS VectorTileServer
            def done(data, status, error):
                if error:
                    return self._done(key, [], error)
                res = SRC.parse_json_tile_source(data, self._url)
                self._done(key, [res] if res else [],
                           "" if res else tr("no tile URL template in the tile set description"))
            return self._get(self._url, done, accept=JSON_ACCEPT)

        template = SRC.quote_template(self._url)
        res = SRC.tile_template_result(template)

        def checked(data, status, error):
            if error or (status and status >= 400):
                res.note = tr("tile 0/0/0 could not be checked: {err}").format(err=error or f"HTTP {status}")
            self._done(key, [res])

        self._get(SRC.tile0_url(template), checked)

    # ------------------------------------------------------------------ PostgreSQL
    def _start_pg(self, key):
        gen, text, authcfg = self._gen, self._url, self.authcfg
        box = {}

        def work(_task):
            try:
                box["res"] = pg.list_tables(text, authcfg)
            except Exception as e:  # noqa: BLE001 - report any provider error instead of failing silently
                box["err"] = str(e) or type(e).__name__
            return True

        def finished(_exc, _result=None):
            if gen == self._gen:
                self._done(key, [box["res"]] if "res" in box else [], box.get("err", tr("no response")))

        self._task = QgsTask.fromFunction(tr("Power OGC – PostgreSQL tables"), work, on_finished=finished)
        QgsApplication.taskManager().addTask(self._task)


def csw_query(csw_url, text, services_only, max_records, callback, authcfg="", timeout_s=20, getter=None,
              start=1):
    """GetRecords: ISO 19139 first, then Dublin Core; without the 'service' filter if the server
    rejects it. callback(ServiceResult | None, error)."""
    attempts = [(True, services_only), (False, services_only)]
    if services_only:
        attempts.append((True, False))
    keep = []

    def get(url, cb):
        if getter is not None:
            getter(url, cb)
        else:
            keep.append(Fetch(url, cb, authcfg=authcfg, timeout_s=timeout_s))

    def run(i, last_error):
        if i >= len(attempts):
            return callback(None, last_error or tr("no response"))
        iso, svc = attempts[i]
        url = SRC.csw_getrecords_url(csw_url, text, svc, max_records, iso, start)

        def done(data, status, error):
            if error:
                # a network-level failure (timeout, DNS) will not improve with another request
                return callback(None, error) if not status else run(i + 1, error)
            try:
                res = SRC.parse_csw_records(data, csw_url)
            except CapabilitiesError as e:
                return run(i + 1, OgcProber._http(status, str(e)))
            res.url = res.capabilities_url = U.normalize_url(csw_url)[0]
            if services_only and not svc:
                res.note = tr("the catalogue does not filter by type – all records")
            callback(res, "")

        get(url, done)

    run(0, "")
