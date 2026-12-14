# -*- coding: utf-8 -*-
"""Turn a (ServiceResult, LayerInfo) pair into a QGIS map layer."""

import json
import os
import re
import tempfile
import time

from qgis.PyQt import sip
from qgis.PyQt.QtCore import QCoreApplication, QTimer, QUrl
from qgis.PyQt.QtNetwork import QNetworkRequest
from qgis.core import (
    Qgis, QgsApplication, QgsBlockingNetworkRequest, QgsDataSourceUri, QgsFileDownloader, QgsMessageLog, QgsProject,
    QgsRasterLayer, QgsTask, QgsVectorLayer, QgsVectorTileLayer,
)

from . import url_utils as U
from . import sources as SRC
from .capabilities_parser import (
    WMS, WMTS, WCS, WFS, OAPIF, OAPIT, OAPIM, XYZ, VT, PG, normalize_crs,
)
from .i18n import tr

PREFERRED_FORMATS = ("image/png", "image/png8", "image/png; mode=8bit", "image/jpeg", "image/jpg")
FALLBACK_CRS = ("EPSG:2180", "EPSG:3857", "EPSG:4326", "CRS:84", "OGC:CRS84")

# OGC API Coverages: media types GDAL can read -> file extension
COVERAGE_TYPES = (
    (("image/tiff", "application/x-geotiff", "geotiff"), ".tif"),
    (("netcdf",), ".nc"),
    (("grib",), ".grib2"),
)
COVERAGE_F = {"gtiff": ".tif", "geotiff": ".tif", "tif": ".tif", "tiff": ".tif",
              "netcdf": ".nc", "nc": ".nc", "grib": ".grib2", "grib2": ".grib2"}


class LoaderError(Exception):
    pass


def log(message, level=None):
    """Messages in the QGIS log panel, tab 'Power OGC' (safe from worker threads)."""
    QgsMessageLog.logMessage(message, "Power OGC", level if level is not None else Qgis.MessageLevel.Info)


def _mask(source):
    return re.sub(r"password='?[^' ]*'?", "password=***", source)


# --------------------------------------------------------------------------- helpers

def _pick_crs(available, project_crs):
    if not available:
        return project_crs or "EPSG:4326"
    norm = {normalize_crs(c).upper(): c for c in available}
    if project_crs and project_crs.upper() in norm:
        return norm[project_crs.upper()]
    for c in FALLBACK_CRS:
        if c in norm:
            return norm[c]
    return available[0]


def _pick_format(formats):
    low = {f.lower(): f for f in formats}
    for f in PREFERRED_FORMATS:
        if f in low:
            return low[f]
    return formats[0] if formats else "image/png"


def _project_crs():
    crs = QgsProject.instance().crs()
    return crs.authid() if crs.isValid() else ""


def _encoded(uri):
    return bytes(uri.encodedUri()).decode("utf-8")


def fetch_json(url, authcfg=""):
    """Small synchronous JSON fetch through the QGIS network stack (proxy, SSL, authcfg)."""
    req = QgsBlockingNetworkRequest()
    if authcfg:
        req.setAuthCfg(authcfg)
    nreq = QNetworkRequest(QUrl.fromEncoded(url.encode("utf-8")))
    nreq.setRawHeader(b"Accept", b"application/json")
    if req.get(nreq) != QgsBlockingNetworkRequest.ErrorCode.NoError:
        raise LoaderError(req.errorMessage())
    data = bytes(req.reply().content())
    try:
        return json.loads(data.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        if "f=json" not in url:
            return fetch_json(U.oapi_json_url(url), authcfg)
        raise LoaderError(tr("server returned JSON, not Capabilities XML"))


def _is_wmq(ts):
    blob = " ".join(str(ts.get(k, "")) for k in ("tileMatrixSetURI", "tileMatrixSet", "tileMatrixSetId", "id"))
    blob += " ".join(lnk.get("href", "") for lnk in ts.get("links", []) if isinstance(lnk, dict))
    return "webmercatorquad" in blob.lower()


def _item_template(ts, vector):
    best = None
    for lnk in ts.get("links", []):
        if not isinstance(lnk, dict) or lnk.get("rel") != "item" or "{tile" not in lnk.get("href", ""):
            continue
        t = (lnk.get("type") or "").lower()
        if vector and ("mvt" in t or "vector-tile" in t or "pbf" in t):
            return lnk["href"]
        if not vector and t.startswith("image/"):
            return lnk["href"]
        best = best or lnk["href"]
    return best


def resolve_xyz(tiles_href, authcfg="", vector=True):
    """OGC API Tiles: tileset list -> (XYZ URL template, zmin, zmax) for WebMercatorQuad."""
    doc = fetch_json(tiles_href, authcfg)
    sets = doc.get("tilesets") if isinstance(doc.get("tilesets"), list) else [doc]
    ts = next((t for t in sets if isinstance(t, dict) and _is_wmq(t)), None)
    if ts is None:
        raise LoaderError(tr("no WebMercatorQuad tile set – QGIS XYZ layers need Web Mercator"))
    template = _item_template(ts, vector)
    if not template:
        self_link = next((lnk["href"] for lnk in ts.get("links", [])
                          if isinstance(lnk, dict) and lnk.get("rel") == "self"), None)
        if self_link:
            ts = fetch_json(self_link, authcfg)
            template = _item_template(ts, vector)
    if not template:
        raise LoaderError(tr("no tile URL template in the tile set description"))
    template = (template.replace("{tileMatrix}", "{z}")
                .replace("{tileRow}", "{y}").replace("{tileCol}", "{x}"))
    levels = []
    for lim in ts.get("tileMatrixSetLimits", []) or []:
        try:
            levels.append(int(lim.get("tileMatrix")))
        except (TypeError, ValueError):
            pass
    zmin, zmax = (min(levels), max(levels)) if levels else (0, 14 if vector else 18)
    return template, zmin, zmax


def _xyz_uri(template, zmin, zmax, authcfg):
    uri = QgsDataSourceUri()
    uri.setParam("type", "xyz")
    uri.setParam("url", template)
    uri.setParam("zmin", str(zmin))
    uri.setParam("zmax", str(zmax))
    if authcfg:
        uri.setAuthConfigId(authcfg)
    return _encoded(uri)


def _coverage_link(links):
    for href, mtype in links:
        for needles, ext in COVERAGE_TYPES:
            if any(n in mtype for n in needles):
                return href, ext
    for href, _ in links:
        m = re.search(r"[?&]f=([^&]+)", href)
        if m and m.group(1).lower() in COVERAGE_F:
            return href, COVERAGE_F[m.group(1).lower()]
    return None, None


def _axis(uri, options):
    """Axis order options of the QGIS OWS providers (as in the QGIS connection dialog)."""
    if options.get("invert_axis"):
        uri.setParam("InvertAxisOrientation", "1")
    if options.get("ignore_axis"):
        uri.setParam("IgnoreAxisOrientation", "1")


def _feature_paging(uri, options):
    """WFS / OAPIF paging: default (as in GetCapabilities) | on | off, page size, feature limit."""
    mode = options.get("wfs_paging", "default")
    if mode == "on":
        uri.setParam("pagingEnabled", "true")
    elif mode == "off":
        uri.setParam("pagingEnabled", "false")
    if options.get("wfs_page_size") and mode != "off":
        uri.setParam("pageSize", str(int(options["wfs_page_size"])))
    if options.get("wfs_max_features"):
        uri.setParam("maxNumFeatures", str(int(options["wfs_max_features"])))


# --------------------------------------------------------------------------- builders

def build_layer(service, layer, authcfg="", options=None):
    """Return a QgsMapLayer (maybe invalid) for every synchronous protocol."""
    options = options or {}
    proj = _project_crs()
    name = layer.title or layer.name
    p = service.protocol

    if p == WMS:
        uri = QgsDataSourceUri()
        uri.setParam("url", service.url)
        uri.setParam("layers", layer.name)
        uri.setParam("styles", "")
        uri.setParam("format", _pick_format(layer.formats or service.formats))
        uri.setParam("crs", _pick_crs(layer.crs, proj))
        uri.setParam("dpiMode", "7")
        uri.setParam("contextualWMSLegend", "0")
        if options.get("ignore_getmap_url"):
            uri.setParam("IgnoreGetMapUrl", "1")
        _axis(uri, options)
        if authcfg:
            uri.setAuthConfigId(authcfg)
        return QgsRasterLayer(_encoded(uri), name, "wms")

    if p == WMTS:
        sets = layer.tile_matrix_sets or [("", "")]
        chosen = next(((t, c) for t, c in sets if proj and c.upper() == proj.upper()), sets[0])
        uri = QgsDataSourceUri()
        uri.setParam("url", service.capabilities_url)
        uri.setParam("layers", layer.name)
        uri.setParam("styles", layer.styles[0] if layer.styles else "default")
        uri.setParam("format", _pick_format(layer.formats))
        uri.setParam("tileMatrixSet", chosen[0])
        uri.setParam("crs", chosen[1] or "EPSG:3857")
        uri.setParam("dpiMode", "7")
        uri.setParam("contextualWMSLegend", "0")
        # no axis options here: WMTS tile matrices carry their own corner coordinates and
        # InvertAxisOrientation/IgnoreAxisOrientation make QGIS request tiles that do not exist
        if authcfg:
            uri.setAuthConfigId(authcfg)
        return QgsRasterLayer(_encoded(uri), name, "wms")

    if p == WCS:
        return _wcs_layer(service, layer, name, authcfg, options)

    if p == WFS:
        uri = QgsDataSourceUri()
        uri.setParam("url", service.url)
        uri.setParam("typename", layer.name)
        uri.setParam("version", service.version or "auto")
        uri.setParam("srsname", normalize_crs(_pick_crs(layer.crs, proj)))
        uri.setParam("preferCoordinatesForWfsT11", "false")
        uri.setParam("restrictToRequestBBOX", "1" if options.get("bbox_only") else "0")
        _feature_paging(uri, options)
        _axis(uri, options)
        if authcfg:
            uri.setAuthConfigId(authcfg)
        lyr = QgsVectorLayer(uri.uri(False), name, "WFS")
        if not lyr.isValid() and service.version:
            # the version from GetCapabilities did not work – let QGIS negotiate
            uri.setParam("version", "auto")
            lyr = QgsVectorLayer(uri.uri(False), name, "WFS")
        return lyr

    if p == OAPIF:
        uri = QgsDataSourceUri()
        uri.setParam("url", service.url)
        uri.setParam("typename", layer.name)
        if options.get("bbox_only"):
            uri.setParam("restrictToRequestBBOX", "1")
        _feature_paging(uri, options)
        if authcfg:
            uri.setAuthConfigId(authcfg)
        return QgsVectorLayer(uri.uri(False), name, "OAPIF")

    if p == OAPIT:
        template, zmin, zmax = resolve_xyz(layer.links["tiles"], authcfg, vector=True)
        return QgsVectorTileLayer(_xyz_uri(template, zmin, zmax, authcfg), name)

    if p == OAPIM:
        if layer.links.get("tiles"):
            try:
                template, zmin, zmax = resolve_xyz(layer.links["tiles"], authcfg, vector=False)
                lyr = QgsRasterLayer(_xyz_uri(template, zmin, zmax, authcfg), name, "wms")
                if lyr.isValid():
                    return lyr
            except LoaderError:
                pass   # no Web Mercator map tiles -> let GDAL render the map
        lyr = QgsRasterLayer(f"OGCAPI:{layer.links['self']}|option:API=MAP", name, "gdal")
        if not lyr.isValid() and layer.links.get("map"):
            # older GDAL (QGIS 3.28 ships 3.4) does not understand current OGC API Maps documents,
            # but its WMS driver has an OGCAPIMaps mini-driver that only needs the /map endpoint
            lyr = QgsRasterLayer(_ogcapi_maps_xml(layer), name, "gdal")
        return lyr

    if p == XYZ:
        lnk = layer.links
        return QgsRasterLayer(_xyz_uri(lnk["template"], lnk.get("zmin", 0), lnk.get("zmax", 19), authcfg), name, "wms")

    if p == VT:
        return _vector_tiles(layer, name, authcfg)

    if p == PG:
        from .pg import credentials, layer_uri
        cls = QgsRasterLayer if layer.links["provider"] == "postgresraster" else QgsVectorLayer
        source, password = credentials(layer.links)
        lyr = cls(source, name, layer.links["provider"])
        if not lyr.isValid() and password:
            # should not happen – but a layer with the password is better than none
            lyr = cls(layer_uri(layer.links), name, layer.links["provider"])
        return lyr

    raise ValueError(p)


def _ogcapi_maps_xml(layer):
    """GDAL WMS description (OGCAPIMaps mini-driver, GDAL >= 3.2) for an OGC API Maps /map endpoint."""
    from html import escape
    w, s, e, n = layer.wgs84_bbox or (-180.0, -90.0, 180.0, 90.0)
    res = 360.0 / 2 ** 20            # about 0.15 m at the equator - deep enough for any zoom
    url = U.add_query(layer.links["map"], [("f", "png")])
    return ("<GDAL_WMS><Service name=\"OGCAPIMaps\"><ServerUrl>" + escape(url, quote=False) + "</ServerUrl></Service>"
            f"<DataWindow><UpperLeftX>{w}</UpperLeftX><UpperLeftY>{n}</UpperLeftY>"
            f"<LowerRightX>{e}</LowerRightX><LowerRightY>{s}</LowerRightY>"
            f"<SizeX>{max(1, round((e - w) / res))}</SizeX><SizeY>{max(1, round((n - s) / res))}</SizeY></DataWindow>"
            "<BlockSizeX>512</BlockSizeX><BlockSizeY>512</BlockSizeY><Projection>OGC:CRS84</Projection>"
            "<BandsCount>4</BandsCount><ZeroBlockHttpCodes>204,404</ZeroBlockHttpCodes></GDAL_WMS>")


def _wcs_gdal(service, layer, name):
    sep = "&" if "?" in service.url else "?"
    version = service.version or "2.0.1"
    return QgsRasterLayer(f"WCS:{service.url}{sep}version={version}&coverage={layer.name}", name, "gdal")


def _wcs_qgis(service, layer, name, authcfg, options):
    uri = QgsDataSourceUri()
    uri.setParam("url", service.url)
    uri.setParam("identifier", layer.name)
    uri.setParam("cache", "PreferNetwork")
    _axis(uri, options)
    if authcfg:
        uri.setAuthConfigId(authcfg)
    return QgsRasterLayer(_encoded(uri), name, "wcs")


def _wcs_layer(service, layer, name, authcfg, options):
    """GDAL WCS driver first: it opens from DescribeCoverage and caches it (~/.gdal/wcs_cache),
    while the QGIS WCS provider downloads test coverages of the whole extent first – for the
    nationwide GUGiK orthophoto that is 1–2 minutes. GDAL cannot use a QGIS authcfg, so with
    authentication the QGIS provider goes first."""
    order = (_wcs_qgis, _wcs_gdal) if authcfg else (_wcs_gdal, _wcs_qgis)
    lyr = None
    for build in order:
        lyr = build(service, layer, name, authcfg, options) if build is _wcs_qgis else build(service, layer, name)
        if lyr.isValid():
            return lyr
    return lyr


def _vector_tiles(layer, name, authcfg):
    """Template / TileJSON / style.json / ArcGIS VectorTileServer -> QgsVectorTileLayer with its style."""
    lnk = layer.links
    uri = QgsDataSourceUri()
    if lnk.get("arcgis"):
        uri.setParam("type", "xyz")
        uri.setParam("serviceType", "arcgis")
        uri.setParam("url", lnk["arcgis"])
    else:
        template, zmin, zmax = lnk.get("template"), lnk.get("zmin", 0), lnk.get("zmax", 14)
        if not template and lnk.get("tilejson"):
            req = QgsBlockingNetworkRequest()
            if authcfg:
                req.setAuthCfg(authcfg)
            if req.get(QNetworkRequest(QUrl(lnk["tilejson"]))) != QgsBlockingNetworkRequest.ErrorCode.NoError:
                raise LoaderError(req.errorMessage())
            try:
                template, zmin, zmax = SRC.tilejson_template(bytes(req.reply().content()), lnk["tilejson"])
            except Exception as e:  # noqa: BLE001 - CapabilitiesError
                raise LoaderError(str(e))
        uri.setParam("type", "xyz")
        uri.setParam("url", template)
        uri.setParam("zmin", str(zmin))
        uri.setParam("zmax", str(zmax))
    if lnk.get("style"):
        uri.setParam("styleUrl", lnk["style"])
    if authcfg:
        uri.setAuthConfigId(authcfg)
    lyr = QgsVectorTileLayer(_encoded(uri), name)
    if lyr.isValid() and lnk.get("style"):
        lyr.loadDefaultStyle()   # reads styleUrl (Mapbox GL / ArcGIS style)
    return lyr


class Download:
    """QgsFileDownloader wrapper. on_done(ok, error) after the downloader has exited.

    QgsFileDownloader deletes itself (deleteLater) – ownership must belong to C++, otherwise
    Python would delete it a second time and crash QGIS (same fix as in Power EZiUDP).
    """

    def __init__(self, url, target, authcfg, on_done, on_progress=None):
        self.ok, self.error, self.cancelled = False, "", False
        self._on_done = on_done
        dl = QgsFileDownloader(QUrl.fromEncoded(url.encode("utf-8")), target, authcfg or "", True)
        sip.transferto(dl, None)
        dl.downloadCompleted.connect(self._completed)
        dl.downloadError.connect(self._failed)
        dl.downloadCanceled.connect(self._canceled)
        dl.downloadExited.connect(self._exited)
        if on_progress is not None:
            dl.downloadProgress.connect(on_progress)
        self._dl = dl
        _jobs.add(self)
        dl.startDownload()

    def cancel(self):
        if self._dl is not None and not sip.isdeleted(self._dl):
            self._dl.cancelDownload()

    def _completed(self, *_):
        self.ok = True

    def _failed(self, errors):
        self.error = "; ".join(errors) if isinstance(errors, (list, tuple)) else str(errors)

    def _canceled(self):
        self.cancelled = True

    def _exited(self):
        self._dl = None
        # continue outside the signal handler of the object that is being deleted
        QTimer.singleShot(0, self._finish)

    def _finish(self):
        _jobs.discard(self)
        self._on_done(self.ok and not self.error and not self.cancelled,
                      tr("cancelled") if self.cancelled else self.error)


_jobs = set()   # keep Download and QgsTask objects alive until they finish


def download_coverage(service, layer, authcfg, options, on_done):
    """OGC API Coverages: download in the background, then on_done(layer_or_None, error)."""
    href, ext = _coverage_link(layer.links.get("coverage", []))
    if not href:
        raise LoaderError(tr("the coverage is not offered in a format GDAL can read (GeoTIFF, NetCDF, GRIB)"))
    bbox = options.get("extent_wgs84")
    if options.get("bbox_only") and bbox:
        href = U.add_query(href, [("bbox", ",".join(f"{v:.6f}" for v in bbox))])
    target = os.path.join(tempfile.mkdtemp(prefix="power_ogc_"), re.sub(r"\W+", "_", layer.name) + ext)
    name = layer.title or layer.name

    def done(ok, error):
        if not ok:
            return on_done(None, error or tr("no response"))
        lyr = QgsRasterLayer(target, name, "gdal")
        if lyr.isValid():
            QgsProject.instance().addMapLayer(lyr)
            on_done(lyr, "")
        else:
            on_done(None, lyr.error().summary() or tr("QGIS could not create the layer"))

    return Download(href, target, authcfg, done)


def add_file_to_project(path, group_name=None):
    """All layers from a downloaded file (GML, GPKG, SHP, GeoTIFF, ZIP…). Returns the layer count.
    A file without a known extension is renamed after sniffing its signature."""
    from qgis.core import QgsProviderRegistry, QgsProviderSublayerDetails
    known = (".zip", ".gpkg", ".gml", ".tif", ".tiff", ".geojson", ".json", ".shp", ".xml", ".nc", ".grib2")
    if not path.lower().endswith(known):
        ext = SRC.sniff_extension(path)
        if ext:
            new = path + ext
            os.replace(path, new)
            path = new
    project = QgsProject.instance()
    registry = QgsProviderRegistry.instance()
    details = list(registry.querySublayers(path))
    if path.lower().endswith(".zip") and not any(d.providerKey() for d in details):
        details = list(registry.querySublayers("/vsizip/" + path.replace("\\", "/")))
    options = QgsProviderSublayerDetails.LayerOptions(project.transformContext())
    layers = [lnk for lnk in (d.toLayer(options) for d in details) if lnk is not None and lnk.isValid()]
    if not layers:
        return 0
    if len(layers) == 1:
        project.addMapLayer(layers[0])
        return 1
    group = project.layerTreeRoot().insertGroup(0, group_name or os.path.basename(path))
    for lyr in layers:
        project.addMapLayer(lyr, False)
        group.addLayer(lyr)
    return len(layers)


class AddLayersTask(QgsTask):
    """Build layers in a worker thread – some providers (WCS!) block for a long time while
    opening, and QGIS must stay responsive. Layers are moved to the main thread and added
    to the project in finished(), which runs on the main thread."""

    def __init__(self, jobs, authcfg, options, on_done):
        super().__init__(tr("Power OGC – adding layers"), QgsTask.Flag.CanCancel)
        self.jobs = jobs            # [(ServiceResult, LayerInfo)]
        self.authcfg = authcfg
        self.options = options
        self.on_done = on_done      # on_done(added_layers, errors)
        self.layers, self.errors = [], []

    def run(self):
        main_thread = QCoreApplication.instance().thread()
        for i, (service, layer) in enumerate(self.jobs):
            if self.isCanceled():
                return False
            t0 = time.time()
            try:
                lyr = build_layer(service, layer, self.authcfg, self.options)
            except LoaderError as e:
                self.errors.append(f"{layer.name}: {e}")
                log(f"{service.protocol} {layer.name}: {e}", Qgis.MessageLevel.Warning)
                continue
            took = time.time() - t0
            if lyr.isValid():
                lyr.moveToThread(main_thread)
                self.layers.append(lyr)
                log(f"{service.protocol} {layer.name}: OK, {lyr.providerType()}, {lyr.crs().authid()}, "
                    f"{took:.1f} s – {_mask(lyr.source())}")
            else:
                err = lyr.error().summary() if lyr.error() else ""
                self.errors.append(f"{layer.name}: {err or tr('QGIS could not create the layer')}")
                log(f"{service.protocol} {layer.name}: invalid ({lyr.providerType()}, {took:.1f} s) – {err} – "
                    f"{_mask(lyr.source())}", Qgis.MessageLevel.Warning)
            self.setProgress(100.0 * (i + 1) / len(self.jobs))
        return True

    def finished(self, result):
        for lyr in self.layers:
            QgsProject.instance().addMapLayer(lyr)
        try:
            self.on_done(self.layers, self.errors)
        finally:
            _jobs.discard(self)


def add_layers_async(jobs, authcfg, options, on_done):
    """Queue layer creation in the QGIS task manager; on_done(layers, errors) on the main thread."""
    task = AddLayersTask(jobs, authcfg, options or {}, on_done)
    _jobs.add(task)
    QgsApplication.taskManager().addTask(task)
    return task
