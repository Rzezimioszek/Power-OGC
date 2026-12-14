# -*- coding: utf-8 -*-
"""Non-OGC-web-service sources (pure Python, no QGIS imports):

- ATOM feeds (INSPIRE predefined download services),
- CSW catalogues (GetRecords, ISO 19139 and Dublin Core),
- XYZ / vector tile sources (URL templates, TileJSON, Mapbox GL style.json, ArcGIS VectorTileServer).
"""

import json
import os
import re
from urllib.parse import urljoin, urlsplit, unquote, quote

from .capabilities_parser import (
    ATOM, CSW, VT, XYZ, CapabilitiesError, LayerInfo, ServiceResult, local, normalize_crs,
)
from .i18n import tr
from .safexml import fromstring as xml_fromstring, ParseError as XmlParseError
from . import url_utils as U


def _xml(data):
    try:
        return xml_fromstring(data)
    except XmlParseError as e:
        raise CapabilitiesError(tr("invalid XML ({err})").format(err=e))


def _text(el):
    return " ".join(" ".join(el.itertext()).split()) if el is not None else ""


def _cs(el):
    """ISO 19139 text: the first CharacterString/Anchor, ignoring PT_FreeText translations."""
    if el is None:
        return ""
    for d in el.iter():
        if local(d.tag) in ("CharacterString", "Anchor", "URL", "Date", "DateTime") and (d.text or "").strip():
            return " ".join(d.text.split())
    return _text(el)


def _child(el, name):
    if el is None:
        return None
    for c in el:
        if local(c.tag) == name:
            return c
    return None


def _children(el, name):
    return [c for c in el if local(c.tag) == name] if el is not None else []


def _first(el, name):
    if el is None:
        return None
    for d in el.iter():
        if local(d.tag) == name:
            return d
    return None


def _all(el, name):
    return [d for d in el.iter() if local(d.tag) == name] if el is not None else []


def host_of(url):
    return urlsplit(url).netloc or url


# =========================================================================== ATOM

FORMAT_LABELS = (("gml", "GML"), ("geopackage", "GPKG"), ("gpkg", "GPKG"), ("zip", "ZIP"),
                 ("tiff", "GeoTIFF"), ("shp", "SHP"), ("shapefile", "SHP"), ("json", "GeoJSON"),
                 ("parquet", "GeoParquet"), ("pdf", "PDF"), ("xml", "XML"))


MIME_EXT = (("zip", ".zip"), ("geopackage", ".gpkg"), ("gpkg", ".gpkg"), ("gml", ".gml"),
            ("tiff", ".tif"), ("geo+json", ".geojson"), ("json", ".json"), ("shp", ".zip"),
            ("parquet", ".parquet"), ("pdf", ".pdf"), ("xml", ".xml"))


def atom_file_name(href, mtype="", title=""):
    """File name for a download link; adds an extension from the MIME type when the URL has none
    (e.g. .../download?id=...)."""
    name = os.path.basename(unquote(urlsplit(href).path))
    if not os.path.splitext(name)[1]:
        ext = next((e for k, e in MIME_EXT if k in (mtype or "").lower()), "")
        base = title or name or "download"
        name = base if base.lower().endswith(ext) else base + ext
    return re.sub(r"[^\w.\-]+", "_", name).strip("_")[:150] or "download"


def sniff_extension(path):
    """Extension from the file signature: PK -> .zip, SQLite -> .gpkg, TIFF, XML -> .gml."""
    try:
        with open(path, "rb") as f:
            head = f.read(64)
    except OSError:
        return ""
    if head.startswith(b"PK"):
        return ".zip"
    if head.startswith(b"SQLite format 3"):
        return ".gpkg"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return ".tif"
    if head.lstrip().startswith(b"<"):
        return ".gml"
    if head.lstrip()[:1] in (b"{", b"["):
        return ".geojson"
    return ""


def atom_format(href, mtype):
    t = (mtype or "").lower()
    for key, label in FORMAT_LABELS:
        if key in t:
            return label
    ext = os.path.splitext(atom_file_name(href))[1].lstrip(".").upper()
    return ext or (mtype or "?")


def human_size(n):
    if not n:
        return ""
    for unit in ("B", "kB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return ""


def _atom_link(el, base):
    href = (el.get("href") or "").strip()
    if not href:
        return None
    try:
        length = int(el.get("length") or 0)
    except ValueError:
        length = 0
    return {"href": urljoin(base, href), "rel": (el.get("rel") or "alternate").strip(),
            "type": (el.get("type") or "").strip(), "title": (el.get("title") or "").strip(),
            "length": length}


def _is_feed_link(link):
    t = link["type"].lower()
    return "atom+xml" in t or (not t and link["href"].lower().endswith((".atom", "atom.xml")))


def is_atom(root):
    return local(root.tag) == "feed"


def parse_atom(data, url):
    """Service (or data set) feed -> ServiceResult(ATOM) with one LayerInfo per entry."""
    root = _xml(data)
    if not is_atom(root):
        raise CapabilitiesError(tr("not an ATOM feed (root element: <{tag}>)").format(tag=local(root.tag)))
    res = ServiceResult(ATOM, title=_text(_child(root, "title")), url=url, capabilities_url=url)
    for e in _children(root, "entry"):
        links = [lnk for lnk in (_atom_link(x, url) for x in _children(e, "link")) if lnk]
        feeds = [lnk["href"] for lnk in links if _is_feed_link(lnk) and lnk["rel"] in ("alternate", "")]
        files = [lnk for lnk in links if not _is_feed_link(lnk) and lnk["rel"] in ("alternate", "section", "enclosure", "")]
        code = _text(_child(e, "spatial_dataset_identifier_code"))
        title = _text(_child(e, "title")) or code or "?"
        crs = [normalize_crs(c.get("term", "")) or c.get("label", "") for c in _children(e, "category")]
        res.layers.append(LayerInfo(
            name=code or _text(_child(e, "id")) or title, title=title,
            abstract=_text(_child(e, "summary")), crs=[c for c in crs if c],
            links={"feed": feeds[0] if feeds else "", "files": files},
            meta={"updated": _text(_child(e, "updated")),
                  "namespace": _text(_child(e, "spatial_dataset_identifier_namespace"))}))
    return res


def atom_files(data, url):
    """Data set feed -> [(entry title, crs list, [file links])]."""
    res = parse_atom(data, url)
    return [(lnk.title, lnk.crs, lnk.links["files"]) for lnk in res.layers if lnk.links["files"]]


# =========================================================================== CSW

GMD = "http://www.isotc211.org/2005/gmd"
_KIND_ORDER = ("WMTS", "WMS", "WFS", "WCS", "CSW")


def classify_link(url, protocol=""):
    """Guess the kind of a service link from its protocol string or URL."""
    p, u = (protocol or "").upper(), (url or "").upper()
    for k in _KIND_ORDER:
        if f"OGC:{k}" in p or f"SERVICE={k}" in u or re.search(rf"[/_.-]{k}([/?_.-]|$)", u):
            return k
    if "ATOM" in p or "ATOM" in u:
        return "ATOM"
    if "OGC API" in p or "OGCAPI" in p.replace(" ", "") or "/COLLECTIONS" in u:
        return "OGC API"
    if "{Z}" in u and "{X}" in u:
        return "XYZ"
    return "WWW"


def csw_getrecords_url(csw_url, text="", services_only=True, max_records=30, iso=True, start=1):
    """GetRecords (KVP) with an OGC Filter: AnyText LIKE %text% [AND Type = service]."""
    literal = (text or "").replace("<", "").replace(">", "").replace("&", "").strip()
    conds = []
    if literal:
        conds.append('<PropertyIsLike wildCard="%" singleChar="_" escapeChar="\\">'
                     f'<PropertyName>AnyText</PropertyName><Literal>%{literal}%</Literal></PropertyIsLike>')
    if services_only:
        conds.append("<PropertyIsEqualTo><PropertyName>Type</PropertyName>"
                     "<Literal>service</Literal></PropertyIsEqualTo>")
    params = [("SERVICE", "CSW"), ("VERSION", "2.0.2"), ("REQUEST", "GetRecords"),
              ("RESULTTYPE", "results"), ("ELEMENTSETNAME", "full"),
              ("MAXRECORDS", str(max_records)), ("STARTPOSITION", str(start))]
    if iso:
        params += [("TYPENAMES", "gmd:MD_Metadata"), ("NAMESPACE", f"xmlns(gmd={GMD})"), ("OUTPUTSCHEMA", GMD)]
    else:
        params += [("TYPENAMES", "csw:Record")]
    if conds:
        body = conds[0] if len(conds) == 1 else "<And>" + "".join(conds) + "</And>"
        params += [("CONSTRAINTLANGUAGE", "FILTER"), ("CONSTRAINT_LANGUAGE_VERSION", "1.1.0"),
                   ("CONSTRAINT", f'<Filter xmlns="http://www.opengis.net/ogc">{body}</Filter>')]
    base, _ = U.normalize_url(csw_url)
    return U.add_query(base, params)


def csw_record_url(csw_url, file_id):
    base, _ = U.normalize_url(csw_url)
    return U.add_query(base, [("SERVICE", "CSW"), ("VERSION", "2.0.2"), ("REQUEST", "GetRecordById"),
                              ("ID", file_id), ("OUTPUTSCHEMA", GMD), ("ELEMENTSETNAME", "full")])


def _iso_record(md):
    ident = next((c for c in _children(_child(md, "identificationInfo"), "*")), None) \
        or _first(md, "MD_DataIdentification") or _first(md, "SV_ServiceIdentification")
    citation = _first(ident, "CI_Citation")
    title = _cs(_first(citation, "title")) or _cs(_first(md, "title"))
    file_id = _cs(_child(md, "fileIdentifier"))
    scope = _first(_child(md, "hierarchyLevel"), "MD_ScopeCode")
    rtype = scope.get("codeListValue", "") if scope is not None else ""
    party = _first(ident, "CI_ResponsibleParty")
    if party is None:
        party = _first(md, "CI_ResponsibleParty")
    services, seen = [], set()

    def add(url, protocol="", name=""):
        url = (url or "").strip()
        key = U.normalize_url(url)[0].rstrip("/").lower()
        if url.startswith("http") and key not in seen:
            seen.add(key)
            services.append((classify_link(url, protocol), url, name or protocol))

    # service endpoints: SV_OperationMetadata/connectPoint, then distributionInfo online resources
    for cp in _all(md, "connectPoint"):
        for res in _all(cp, "CI_OnlineResource"):
            add(_cs(_first(res, "linkage")), _cs(_first(res, "protocol")), _cs(_first(res, "name")))
    for res in _all(_child(md, "distributionInfo"), "CI_OnlineResource"):
        add(_cs(_first(res, "linkage")), _cs(_first(res, "protocol")), _cs(_first(res, "name")))
    bbox = None
    box = _first(ident, "EX_GeographicBoundingBox")
    if box is not None:
        try:
            bbox = tuple(float(_text(_first(box, n))) for n in
                         ("westBoundLongitude", "southBoundLatitude", "eastBoundLongitude", "northBoundLatitude"))
        except ValueError:
            bbox = None
    keywords = list(dict.fromkeys(t for t in (_cs(k) for k in _all(ident, "keyword")) if t))
    return LayerInfo(
        name=file_id or title, title=title or file_id, abstract=_cs(_first(ident, "abstract")),
        wgs84_bbox=bbox, links={"services": services},
        meta={"type": rtype, "service_type": _cs(_first(ident, "serviceType")),
              "date": _cs(_first(_first(citation, "CI_Date"), "date")),
              "organisation": _cs(_first(party, "organisationName")),
              "email": _cs(_first(party, "electronicMailAddress")),
              "keywords": keywords[:15], "file_id": file_id})


def _dc_record(rec):
    services, seen = [], set()
    for el in rec:
        if local(el.tag) in ("URI", "references"):
            url = _text(el)
            if url.startswith("http") and url not in seen:
                seen.add(url)
                proto = el.get("protocol") or el.get("scheme") or ""
                services.append((classify_link(url, proto), url, el.get("name") or proto))
    bbox = None
    bb = _first(rec, "BoundingBox")
    if bb is not None:
        try:
            lo = _text(_child(bb, "LowerCorner")).split()
            hi = _text(_child(bb, "UpperCorner")).split()
            # ows:BoundingBox in EPSG:4326 is usually lat/lon – keep the WGS84 order W,S,E,N
            vals = [float(v) for v in lo + hi]
            bbox = (vals[1], vals[0], vals[3], vals[2]) if abs(vals[0]) <= 90 and abs(vals[1]) > 90 else tuple(vals)
        except (ValueError, IndexError):
            bbox = None
    ident = _text(_child(rec, "identifier"))
    title = _text(_child(rec, "title"))
    return LayerInfo(
        name=ident or title, title=title or ident,
        abstract=_text(_child(rec, "abstract")) or _text(_child(rec, "description")),
        wgs84_bbox=bbox, links={"services": services},
        meta={"type": _text(_child(rec, "type")), "date": _text(_child(rec, "date")),
              "organisation": _text(_child(rec, "publisher")) or _text(_child(rec, "creator")),
              "keywords": [_text(s) for s in _children(rec, "subject") if _text(s)][:15],
              "file_id": ident})


def parse_csw_records(data, url):
    """GetRecordsResponse -> ServiceResult(CSW) with one LayerInfo per record."""
    root = _xml(data)
    tag = local(root.tag)
    if tag in ("ExceptionReport", "ServiceExceptionReport"):
        msg = "; ".join(_text(t) for t in _all(root, "ExceptionText")) or tr("server exception")
        raise CapabilitiesError(msg)
    if tag != "GetRecordsResponse":
        raise CapabilitiesError(tr("unknown document: <{tag}>").format(tag=tag))
    res = ServiceResult(CSW, version=root.get("version", "2.0.2"), url=url, capabilities_url=url)
    sr = _first(root, "SearchResults")
    if sr is not None:
        try:
            res.total = int(sr.get("numberOfRecordsMatched") or 0)
            res.next_start = int(sr.get("nextRecord") or 0)
        except ValueError:
            res.total, res.next_start = res.total or 0, 0
    for md in _all(root, "MD_Metadata"):
        res.layers.append(_iso_record(md))
    if not res.layers:
        for rec in [d for d in root.iter() if local(d.tag) in ("Record", "SummaryRecord", "BriefRecord")]:
            res.layers.append(_dc_record(rec))
    return res


def is_csw_capabilities(root):
    return local(root.tag) == "Capabilities" and "cat/csw" in (root.tag.split("}")[0] if "}" in root.tag else "")


# =========================================================================== tiles

_TEMPLATE_RE = re.compile(r"\{(z|x|y|-y|q)\}", re.I)


def is_tile_template(url):
    found = {m.group(1).lower() for m in _TEMPLATE_RE.finditer(url or "")}
    return {"z", "x"} <= found and ("y" in found or "-y" in found) or "q" in found


def is_vector_template(url):
    u = (url or "").lower()
    return bool(re.search(r"\.(pbf|mvt)(\?|$)", u)) or "f=mvt" in u or "format=pbf" in u \
        or "vector-tile" in u or "f=pbf" in u


def tile0_url(template):
    """Template -> URL of tile z=0, x=0, y=0 (used to check that the source answers)."""
    return re.sub(r"\{(z|x|y|-y)\}", "0", template, flags=re.I).replace("{q}", "0")


def tile_template_result(template, zmin=0, zmax=None, title=""):
    vector = is_vector_template(template)
    proto = VT if vector else XYZ
    host = host_of(template)
    res = ServiceResult(proto, title=title or host, url=template, capabilities_url=template)
    res.layers.append(LayerInfo(
        name=title or host, title=title or host, abstract=template,
        links={"template": template, "zmin": zmin, "zmax": zmax if zmax is not None else (14 if vector else 19)}))
    return res


def _json(data):
    try:
        doc = json.loads(data.decode("utf-8-sig") if isinstance(data, bytes) else data)
    except (ValueError, UnicodeDecodeError):
        return None
    return doc if isinstance(doc, dict) else None


def _abs(base, href):
    # keep the braces of {z}/{x}/{y} – urljoin would not touch them, but quote() would
    return urljoin(base, href)


def parse_json_tile_source(data, url):
    """TileJSON, Mapbox GL style.json or ArcGIS VectorTileServer -> ServiceResult or None."""
    doc = _json(data)
    if doc is None:
        return None
    # ArcGIS VectorTileServer: {"tiles": ["tile/{z}/{y}/{x}.pbf"], "tileInfo": ..., "defaultStyles": ...}
    if "tileInfo" in doc and isinstance(doc.get("tiles"), list):
        base = U.normalize_url(url)[0].rstrip("/")
        res = ServiceResult(VT, title=doc.get("name", "") or host_of(url), url=base, capabilities_url=url)
        style = doc.get("defaultStyles") or "resources/styles"
        res.layers.append(LayerInfo(
            name=doc.get("name", "") or host_of(url), title=doc.get("name", "") or host_of(url),
            abstract=doc.get("copyrightText", ""),
            links={"arcgis": base, "style": f"{base}/{style.strip('/')}/root.json"}))
        return res
    # Mapbox GL / MapLibre style
    if doc.get("version") == 8 and isinstance(doc.get("sources"), dict):
        src = next((s for s in doc["sources"].values() if isinstance(s, dict) and s.get("type") == "vector"), None)
        if src is None:
            return None
        name = doc.get("name") or host_of(url)
        res = ServiceResult(VT, title=name, url=url, capabilities_url=url)
        links = {"style": url}
        if isinstance(src.get("tiles"), list) and src["tiles"]:
            links.update(template=_abs(url, src["tiles"][0]), zmin=src.get("minzoom", 0), zmax=src.get("maxzoom", 14))
        elif src.get("url"):
            links["tilejson"] = _abs(url, src["url"])
        res.layers.append(LayerInfo(name=name, title=name, abstract=url, links=links))
        return res
    # TileJSON
    if isinstance(doc.get("tiles"), list) and doc["tiles"] and ("tilejson" in doc or "minzoom" in doc
                                                                or "vector_layers" in doc):
        template = _abs(url, doc["tiles"][0])
        vector = bool(doc.get("vector_layers")) or str(doc.get("format", "")).lower() in ("pbf", "mvt") \
            or is_vector_template(template)
        res = tile_template_result(template, doc.get("minzoom", 0), doc.get("maxzoom"),
                                   title=doc.get("name") or "")
        if vector and res.protocol != VT:
            res.protocol = VT
        layer = res.layers[0]
        layer.abstract = doc.get("description") or doc.get("attribution") or template
        layer.meta = {"layers": [v.get("id") for v in doc.get("vector_layers", []) if isinstance(v, dict)][:20]}
        return res
    return None


def tilejson_template(data, url):
    """TileJSON -> (template, zmin, zmax). Raises CapabilitiesError."""
    doc = _json(data)
    if not doc or not isinstance(doc.get("tiles"), list) or not doc["tiles"]:
        raise CapabilitiesError(tr("no tile URL template in the tile set description"))
    return _abs(url, doc["tiles"][0]), int(doc.get("minzoom", 0) or 0), int(doc.get("maxzoom", 14) or 14)


def quote_template(url):
    """Encode spaces etc. but keep the {z}/{x}/{y} placeholders."""
    return quote(url, safe=":/?&=%{}-_.~,+;@!$'()*[]#")
