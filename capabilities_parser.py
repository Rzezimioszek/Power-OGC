# -*- coding: utf-8 -*-
"""GetCapabilities / OGC API parsers (pure Python, no QGIS imports).

XML is parsed with ElementTree using local tag names (``tag.split('}')[-1]``),
so WMS 1.1.1/1.3.0, WFS 1.0/1.1/2.0, WMTS 1.0 and WCS 1.0/1.1/2.0 share one code path.
"""

import json
import re
from dataclasses import dataclass, field

from .i18n import tr, count
from .safexml import fromstring as xml_fromstring, ParseError as XmlParseError

WMS, WMTS, WCS, WFS = "WMS", "WMTS", "WCS", "WFS"
OAPIF, OAPIT, OAPIM, OAPIC = "OAPIF", "OAPIT", "OAPIM", "OAPIC"
XYZ, VT, ATOM, CSW, PG = "XYZ", "VT", "ATOM", "CSW", "PG"
PROTOCOLS = (WMS, WMTS, WCS, WFS, OAPIF, OAPIT, OAPIM, OAPIC, XYZ, VT, ATOM, CSW, PG)
OAPI_PROTOCOLS = (OAPIF, OAPIT, OAPIM, OAPIC)
PROTOCOL_LABELS = {
    WMS: "WMS", WMTS: "WMTS", WCS: "WCS", WFS: "WFS",
    OAPIF: "OGC API Features", OAPIT: "OGC API Tiles",
    OAPIM: "OGC API Maps", OAPIC: "OGC API Coverages",
    XYZ: "XYZ", VT: "Vector tiles", ATOM: "ATOM", CSW: "CSW", PG: "PostgreSQL",
}
RASTER_PROTOCOLS = (WMS, WMTS, WCS, OAPIM, OAPIC, XYZ)
VECTOR_PROTOCOLS = (WFS, OAPIF, OAPIT, VT, PG)
DATASET = "_dataset"          # pseudo-collection: tiles/maps of the whole OGC API data set

OGC_REL = "http://www.opengis.net/def/rel/ogc/1.0/"


class CapabilitiesError(Exception):
    pass


@dataclass
class LayerInfo:
    name: str
    title: str = ""
    abstract: str = ""
    crs: list = field(default_factory=list)
    styles: list = field(default_factory=list)
    formats: list = field(default_factory=list)
    tile_matrix_sets: list = field(default_factory=list)   # WMTS: [(id, crs)]
    wgs84_bbox: tuple = None
    links: dict = field(default_factory=dict)              # what the loader needs (OGC API, tiles, ATOM, PG)
    meta: dict = field(default_factory=dict)               # extra details shown in the details panel


@dataclass
class ServiceResult:
    protocol: str
    version: str = ""
    title: str = ""
    url: str = ""                # base URL handed to the QGIS provider
    capabilities_url: str = ""   # URL that was actually fetched
    layers: list = field(default_factory=list)
    formats: list = field(default_factory=list)
    note: str = ""
    total: int = 0               # CSW: number of matching records on the server
    next_start: int = 0          # CSW: STARTPOSITION of the next page (0 = no more)
    info: list = field(default_factory=list)   # [service_info.Section] – the "Service" tab

    @property
    def label(self):
        v = f" {self.version}" if self.version and self.protocol in (WMS, WMTS, WCS, WFS, CSW) else ""
        unit = {WCS: "coverage", ATOM: "dataset", CSW: "record", PG: "table"}.get(
            self.protocol, "collection" if self.protocol in OAPI_PROTOCOLS else "layer")
        return f"{PROTOCOL_LABELS[self.protocol]}{v} ({count(len(self.layers), unit)})"


# --------------------------------------------------------------------------- helpers

def local(tag):
    return tag.split("}")[-1] if isinstance(tag, str) else ""


def namespace(tag):
    return tag[1:].split("}")[0] if isinstance(tag, str) and tag.startswith("{") else ""


def child(el, name):
    for c in el:
        if local(c.tag) == name:
            return c
    return None


def children(el, name):
    return [c for c in el if local(c.tag) == name]


def text(el, name, default=""):
    c = child(el, name) if el is not None else None
    return (c.text or "").strip() if c is not None and c.text else default


_EPSG_RE = re.compile(r"EPSG[:/]+(?:[\d.]*[:/]+)?(\d+)\s*$", re.I)


def normalize_crs(crs):
    """urn:ogc:def:crs:EPSG::2180 / http://www.opengis.net/def/crs/EPSG/0/2180 -> EPSG:2180."""
    crs = (crs or "").strip()
    if not crs:
        return ""
    up = crs.upper()
    if up.endswith("CRS84") or up.endswith("CRS:84"):
        return "OGC:CRS84"
    m = _EPSG_RE.search(crs)
    if m:
        return f"EPSG:{m.group(1)}"
    return crs


def _exception_message(root):
    texts = [t.text.strip() for t in root.iter()
             if local(t.tag) in ("ServiceException", "ExceptionText") and t.text and t.text.strip()]
    codes = [e.get("exceptionCode") or e.get("code") for e in root.iter()
             if local(e.tag) in ("Exception", "ServiceException")]
    msg = "; ".join(texts) or tr("server exception")
    code = next((c for c in codes if c), "")
    return f"{code}: {msg}" if code else msg


def _ows_bbox(el):
    wb = child(el, "WGS84BoundingBox")
    if wb is None:
        return None
    try:
        lo = text(wb, "LowerCorner").split()
        hi = text(wb, "UpperCorner").split()
        return (float(lo[0]), float(lo[1]), float(hi[0]), float(hi[1]))
    except (ValueError, IndexError):
        return None


def _ows_title(root):
    for name in ("ServiceIdentification", "Service"):
        si = child(root, name)
        if si is not None:
            return text(si, "Title") or text(si, "label") or text(si, "name")
    return ""


# --------------------------------------------------------------------------- XML

def parse_xml_capabilities(data, base_url="", capabilities_url=""):
    """Detect service type by the root element and parse it."""
    head = data[:64].lstrip() if isinstance(data, bytes) else b""
    if head[:1] in (b"{", b"["):
        raise CapabilitiesError(tr("server returned JSON, not Capabilities XML"))
    if not head:
        raise CapabilitiesError(tr("empty response"))
    try:
        root = xml_fromstring(data)
    except XmlParseError as e:
        if head.lower().startswith((b"<!doctype html", b"<html")):
            raise CapabilitiesError(tr("server returned an HTML page, not Capabilities"))
        raise CapabilitiesError(tr("invalid XML ({err})").format(err=e))

    tag = local(root.tag)
    if tag in ("ServiceExceptionReport", "ExceptionReport"):
        raise CapabilitiesError(_exception_message(root))
    if tag in ("WMS_Capabilities", "WMT_MS_Capabilities"):
        res = _parse_wms(root)
    elif tag == "WFS_Capabilities":
        res = _parse_wfs(root)
    elif tag == "WCS_Capabilities":
        res = _parse_wcs10(root)
    elif tag == "Capabilities" and child(root, "Contents") is not None:
        contents = child(root, "Contents")
        if "wcs" in namespace(root.tag).lower() or child(contents, "CoverageSummary") is not None:
            res = _parse_wcs_ows(root)
        else:
            res = _parse_wmts(root)
    elif tag.lower() == "html":
        raise CapabilitiesError(tr("server returned an HTML page, not Capabilities"))
    else:
        raise CapabilitiesError(tr("unknown document: <{tag}>").format(tag=tag))
    res.url = base_url
    res.capabilities_url = capabilities_url or base_url
    res.info = _service_info(root, res)
    return res


def _service_info(root, res):
    """Service description for the "Service" tab – never a reason to lose the layers."""
    from . import service_info   # imports this module
    try:
        return service_info.from_xml(root, res)
    except Exception as e:  # noqa: BLE001 - an exotic document must not break the layer list
        return [service_info.Section(tr("Features"), [service_info.Param(
            tr("The service description could not be read"), str(e), service_info.WARN)])]


def _wms_bbox(layer_el):
    gb = child(layer_el, "EX_GeographicBoundingBox")
    try:
        if gb is not None:
            return tuple(float(text(gb, k)) for k in (
                "westBoundLongitude", "southBoundLatitude", "eastBoundLongitude", "northBoundLatitude"))
        lb = child(layer_el, "LatLonBoundingBox")
        if lb is not None:
            return tuple(float(lb.get(k)) for k in ("minx", "miny", "maxx", "maxy"))
    except (TypeError, ValueError):
        pass
    return None


def _parse_wms(root):
    res = ServiceResult(WMS, version=root.get("version", ""))
    res.title = _ows_title(root)
    getmap = None
    cap = child(root, "Capability")
    if cap is not None:
        req = child(cap, "Request")
        getmap = child(req, "GetMap") if req is not None else None
    if getmap is not None:
        res.formats = [f.text.strip() for f in children(getmap, "Format") if f.text]

    def walk(layer_el, inherited_crs, inherited_styles, path, is_top):
        crs = list(inherited_crs)
        for c in layer_el:
            if local(c.tag) in ("CRS", "SRS") and c.text:
                crs += c.text.split()   # WMS 1.1.1 may list several codes in one <SRS>
        styles = inherited_styles + [text(s, "Name") for s in children(layer_el, "Style") if text(s, "Name")]
        title = text(layer_el, "Title")
        name = text(layer_el, "Name")
        if name:
            res.layers.append(LayerInfo(
                name=name, title=" / ".join(path + [title or name]),
                abstract=text(layer_el, "Abstract"),
                crs=list(dict.fromkeys(crs)), styles=list(dict.fromkeys(styles)),
                formats=res.formats, wgs84_bbox=_wms_bbox(layer_el)))
        # the root layer's title is usually the service title - don't prefix children with it
        sub_path = path if is_top or not title else path + [title]
        for sub in children(layer_el, "Layer"):
            walk(sub, crs, styles, sub_path, False)

    top = child(cap, "Layer") if cap is not None else None
    if top is not None:
        walk(top, [], [], [], True)
    return res


def _parse_wfs(root):
    res = ServiceResult(WFS, version=root.get("version", ""))
    res.title = _ows_title(root)
    ftl = child(root, "FeatureTypeList")
    for ft in children(ftl, "FeatureType") if ftl is not None else []:
        name = text(ft, "Name")
        if not name:
            continue
        crs = [normalize_crs(c.text) for c in ft
               if local(c.tag) in ("DefaultCRS", "DefaultSRS", "SRS", "OtherCRS", "OtherSRS") and c.text]
        of = child(ft, "OutputFormats")
        formats = [f.text.strip() for f in children(of, "Format") if f.text] if of is not None else []
        res.layers.append(LayerInfo(name=name, title=text(ft, "Title") or name,
                                    abstract=text(ft, "Abstract"),
                                    crs=list(dict.fromkeys(c for c in crs if c)),
                                    formats=formats, wgs84_bbox=_ows_bbox(ft)))
    return res


def _parse_wmts(root):
    res = ServiceResult(WMTS, version=root.get("version", "1.0.0"))
    res.title = _ows_title(root)
    contents = child(root, "Contents")
    tms_crs = {text(t, "Identifier"): normalize_crs(text(t, "SupportedCRS"))
               for t in children(contents, "TileMatrixSet")}
    for ly in children(contents, "Layer"):
        ident = text(ly, "Identifier")
        if not ident:
            continue
        styles = []
        for s in children(ly, "Style"):
            sid = text(s, "Identifier")
            if sid:
                if s.get("isDefault", "").lower() == "true":
                    styles.insert(0, sid)
                else:
                    styles.append(sid)
        sets = [(text(link, "TileMatrixSet"), tms_crs.get(text(link, "TileMatrixSet"), ""))
                for link in children(ly, "TileMatrixSetLink") if text(link, "TileMatrixSet")]
        res.layers.append(LayerInfo(
            name=ident, title=text(ly, "Title") or ident, abstract=text(ly, "Abstract"),
            crs=list(dict.fromkeys(c for _, c in sets if c)), styles=styles or ["default"],
            formats=[f.text.strip() for f in children(ly, "Format") if f.text],
            tile_matrix_sets=sets, wgs84_bbox=_ows_bbox(ly)))
    return res


def _parse_wcs10(root):
    res = ServiceResult(WCS, version=root.get("version", "1.0.0"))
    svc = child(root, "Service")
    if svc is not None:
        res.title = text(svc, "label") or text(svc, "name")
    cm = child(root, "ContentMetadata")
    for cov in children(cm, "CoverageOfferingBrief") if cm is not None else []:
        name = text(cov, "name")
        if not name:
            continue
        bbox = None
        env = child(cov, "lonLatEnvelope")
        if env is not None:
            try:
                pos = [p.text.split() for p in children(env, "pos")]
                bbox = (float(pos[0][0]), float(pos[0][1]), float(pos[1][0]), float(pos[1][1]))
            except (AttributeError, IndexError, ValueError):
                bbox = None
        res.layers.append(LayerInfo(name=name, title=text(cov, "label") or name,
                                    abstract=text(cov, "description"), wgs84_bbox=bbox))
    return res


def _parse_wcs_ows(root):
    """WCS 1.1.x and 2.0.x (both OWS Common based)."""
    res = ServiceResult(WCS, version=root.get("version", ""))
    res.title = _ows_title(root)
    sm = child(root, "ServiceMetadata")
    if sm is not None:
        res.formats = [f.text.strip() for f in children(sm, "formatSupported") if f.text]

    def walk(el):
        for cs in children(el, "CoverageSummary"):
            ident = text(cs, "CoverageId") or text(cs, "Identifier")
            if ident:
                crs = [normalize_crs(c.text) for c in children(cs, "SupportedCRS") if c.text]
                formats = [f.text.strip() for f in children(cs, "SupportedFormat") if f.text]
                res.layers.append(LayerInfo(
                    name=ident, title=text(cs, "Title") or ident, abstract=text(cs, "Abstract"),
                    crs=list(dict.fromkeys(c for c in crs if c)),
                    formats=formats or res.formats, wgs84_bbox=_ows_bbox(cs)))
            walk(cs)   # WCS 1.1 allows nested summaries

    walk(child(root, "Contents"))
    return res


# --------------------------------------------------------------------------- OGC API

def _load_json(data):
    try:
        return json.loads(data.decode("utf-8-sig") if isinstance(data, bytes) else data)
    except (ValueError, UnicodeDecodeError):
        return None


def _rel(link):
    """'http://www.opengis.net/def/rel/ogc/1.0/tilesets-vector' -> 'tilesets-vector'."""
    rel = (link.get("rel") or "") if isinstance(link, dict) else ""
    return rel[len(OGC_REL):] if rel.startswith(OGC_REL) else rel


def _links(doc):
    return [lnk for lnk in doc.get("links", []) if isinstance(lnk, dict) and lnk.get("href")]


def is_oapi_landing(data):
    doc = _load_json(data)
    if not isinstance(doc, dict):
        return None
    rels = {_rel(lnk) for lnk in _links(doc)}
    if rels & {"conformance", "service-desc", "data"} or isinstance(doc.get("collections"), list):
        return doc
    return None


def _api_links(doc):
    """Extract what the loader needs for tiles / maps / coverages from a links array."""
    out = {}
    coverage = []
    for lnk in _links(doc):
        rel = _rel(lnk)
        href = lnk["href"]
        if rel == "tilesets-vector":
            out.setdefault("tiles_vector", href)
        elif rel == "tilesets-map":
            out.setdefault("tiles_map", href)
        elif rel == "map":
            out.setdefault("map", href)
        elif rel == "coverage":
            coverage.append((href, (lnk.get("type") or "").lower()))
    if coverage:
        out["coverage"] = coverage
    return out


def _strip_f(href):
    return re.sub(r"([?&])f=[^&]*&?", r"\1", href).rstrip("?&")


def parse_oapi(landing_data, collections_data, landing_url, collection_url_fn=None):
    """Return a list of ServiceResults (one per OGC API kind that has something to offer).

    collection_url_fn(id) -> URL of /collections/{id} keeping the landing page query string.
    """
    landing = is_oapi_landing(landing_data) if landing_data else None
    doc = _load_json(collections_data) if collections_data else None
    if not isinstance(doc, dict) or not isinstance(doc.get("collections"), list):
        if landing is not None:
            raise CapabilitiesError(tr("OGC API landing page found, but /collections did not return a list"))
        raise CapabilitiesError(tr("no OGC API answer (JSON with 'collections')"))

    title = (landing or {}).get("title", "") or doc.get("title", "")
    results = {p: ServiceResult(p, version="1.0", title=title, url=landing_url,
                                capabilities_url=landing_url) for p in OAPI_PROTOCOLS}
    skipped = 0

    def add(proto, info):
        results[proto].layers.append(info)

    for c in doc["collections"]:
        if not isinstance(c, dict) or not c.get("id"):
            continue
        cid = str(c["id"])
        links = _api_links(c)
        rels = {_rel(lnk) for lnk in _links(c)}
        item_type = (c.get("itemType") or "").lower()
        bbox = None
        try:
            b = c["extent"]["spatial"]["bbox"][0]
            bbox = (float(b[0]), float(b[1]), float(b[2]), float(b[3]))
        except (KeyError, IndexError, TypeError, ValueError):
            pass
        self_url = collection_url_fn(cid) if collection_url_fn else f"{landing_url.rstrip('/')}/collections/{cid}"
        base = dict(name=cid, title=c.get("title") or cid, abstract=c.get("description", "") or "",
                    crs=[normalize_crs(x) for x in c.get("crs", []) if isinstance(x, str)],
                    wgs84_bbox=bbox)
        found = False
        if item_type == "feature" or (item_type != "record" and "items" in rels) \
                or (not item_type and not rels):
            add(OAPIF, LayerInfo(**base))
            found = True
        if "tiles_vector" in links:
            add(OAPIT, LayerInfo(**base, links={"tiles": links["tiles_vector"], "self": self_url}))
            found = True
        if "tiles_map" in links or "map" in links:
            add(OAPIM, LayerInfo(**base, links={"tiles": links.get("tiles_map", ""),
                                                "map": _strip_f(links.get("map", "")), "self": self_url}))
            found = True
        if "coverage" in links:
            add(OAPIC, LayerInfo(**base, links={"coverage": links["coverage"], "self": self_url}))
            found = True
        if not found:
            skipped += 1

    # tiles / maps of the whole data set, advertised on the landing page
    if landing is not None:
        ll = _api_links(landing)
        ds = dict(name=DATASET, title=tr("All collections (whole data set)"), abstract=title)
        if "tiles_vector" in ll:
            add(OAPIT, LayerInfo(**ds, links={"tiles": ll["tiles_vector"], "self": landing_url}))
        if "tiles_map" in ll or "map" in ll:
            add(OAPIM, LayerInfo(**ds, links={"tiles": ll.get("tiles_map", ""),
                                              "map": _strip_f(ll.get("map", "")), "self": landing_url}))

    out = [r for r in results.values() if r.layers]
    if skipped and out:
        out[0].note = tr("skipped collections of other types (e.g. records): {n}").format(n=skipped)
    if not out:
        raise CapabilitiesError(tr("OGC API answered, but offers nothing QGIS can load"))
    return out


# --------------------------------------------------------------------------- merging

def merge_key(name):
    """'ms:dzialki' (WFS) and 'dzialki' (WMS) should land in the same row."""
    return name.split(":")[-1].strip().lower()
