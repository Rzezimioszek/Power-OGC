# -*- coding: utf-8 -*-
"""What a service offers, read from GetCapabilities / OGC API documents (pure Python, no QGIS imports).

The result is a list of Section objects shown on the "Service" tab:
  features   – yes / no / warning rows (paging, filters, GetFeatureInfo, REST, ...),
  params     – label + value rows (limits, formats, coordinate systems, provider, ...),
  operations – requests with HTTP methods and the parameters the service advertises.
"""

import json
import re
from dataclasses import dataclass, field

from .capabilities_parser import (
    ATOM, CSW, OAPI_PROTOCOLS, PG, VT, WCS, WFS, WMS, WMTS, XYZ,
    child, children, local, normalize_crs, text,
)
from .i18n import tr

YES, NO, WARN, UNKNOWN = "yes", "no", "warn", "unknown"


@dataclass
class Param:
    label: str
    value: str = ""
    state: str = ""              # YES | NO | WARN | UNKNOWN | "" (plain value)
    tip: str = ""


@dataclass
class Section:
    title: str
    items: list = field(default_factory=list)
    side: bool = False           # right-hand column when the panel is wide

    def add(self, label, value="", state="", tip=""):
        """Plain rows without a value are skipped; rows with a state are always shown."""
        value = " ".join(str(value).split()) if value is not None else ""
        if value or state:
            self.items.append(Param(label, value, state, tip))


def _flag(value):
    return UNKNOWN if value is None else (YES if value else NO)


def _join(values):
    return ", ".join(dict.fromkeys(v for v in values if v))


def _texts(el, name):
    return [c.text.strip() for c in children(el, name) if c.text and c.text.strip()] if el is not None else []


def _find(el, *path):
    for name in path:
        if el is None:
            return None
        el = child(el, name)
    return el


def _desc(root, name):
    return [e for e in root.iter() if local(e.tag) == name]


def _href(el):
    if el is None:
        return ""
    for k, v in el.attrib.items():
        if local(k) == "href":
            return v.strip()
    return ""


def _int(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- OWS Common

class _Operation:
    def __init__(self, name):
        self.name, self.methods, self.encodings, self.params = name, [], [], {}


class _Ows:
    """OperationsMetadata of WFS 1.1+/WMTS/WCS 1.1+/CSW, or Capability/Request of WMS and WFS/WCS 1.0."""

    def __init__(self, root):
        self.ops, self.params, self.constraints = {}, {}, {}
        om = child(root, "OperationsMetadata")
        if om is not None:
            for op in children(om, "Operation"):
                o = self._op(op.get("name") or "")
                for m in ("Get", "Post"):
                    for el in _desc(op, m):
                        o.methods.append(m.upper())
                        for c in children(el, "Constraint"):
                            if (c.get("name") or "").lower() == "getencoding":
                                o.encodings += self._domain(c)[1]
                for p in children(op, "Parameter"):
                    o.params[p.get("name") or ""] = self._domain(p)
                for c in children(op, "Constraint"):
                    self._constraint(c)
            for p in children(om, "Parameter"):
                self.params[p.get("name") or ""] = self._domain(p)
            for c in children(om, "Constraint"):
                self._constraint(c)
        req = _find(root, "Capability", "Request")
        for op in (req if req is not None else []):
            if not isinstance(op.tag, str):
                continue
            o = self._op(local(op.tag))
            for m in ("Get", "Post"):
                o.methods += [m.upper()] * bool(_desc(op, m))
            formats = _texts(op, "Format")
            for rf in children(op, "ResultFormat"):
                formats += [local(x.tag) for x in rf if isinstance(x.tag, str)]
            if formats:
                o.params["format"] = ("", formats)
        # fes:Filter_Capabilities/Conformance
        for conf in _desc(root, "Conformance"):
            for c in children(conf, "Constraint"):
                self._constraint(c)

    def _op(self, name):
        return self.ops.setdefault(name, _Operation(name))

    def _constraint(self, el):
        self.constraints.setdefault((el.get("name") or "").lower(), self._domain(el))

    @staticmethod
    def _domain(el):
        """(default, [allowed values]) of an ows:Parameter / ows:Constraint."""
        default, values = "", []
        for e in el.iter():
            t = (e.text or "").strip()
            tag = local(e.tag)
            if tag == "DefaultValue":
                default = t
            elif tag == "Value" and t:
                values.append(t)
            elif tag == "Range":
                values.append(f"{text(e, 'MinimumValue')}…{text(e, 'MaximumValue')}")
        return default, values

    def has(self, name):
        return name in self.ops

    def flag(self, name):
        """True / False / None when the service does not declare it."""
        d = self.constraints.get(name.lower())
        if d is None:
            return None
        value = (d[0] or (d[1][0] if d[1] else "")).upper()
        return {"TRUE": True, "FALSE": False}.get(value)

    def number(self, *names):
        for n in names:
            d = self.constraints.get(n.lower())
            if d is not None:
                v = _int(d[0] or (d[1][0] if d[1] else ""))
                if v:
                    return v
        return None

    def param(self, op, *names):
        pools = [self.ops[op].params] if op in self.ops else []
        for pool in pools + [self.params]:
            for key, (default, values) in pool.items():
                if key.lower() in names:
                    return values or ([default] if default else [])
        return []

    def section(self):
        sec = Section(tr("Operations and request parameters"))
        shared = [f"{k} = {_join(v[1] or [v[0]])}" for k, v in self.params.items()]
        for o in self.ops.values():
            params = [f"{k}: {_join(v[1] or [v[0]])}" if _join(v[1] or [v[0]]) else k for k, v in o.params.items()]
            sec.add(o.name, " · ".join([" / ".join(dict.fromkeys(o.methods + o.encodings))] * bool(
                o.methods or o.encodings) + params) or "–")
        if shared:
            sec.add(tr("All operations"), " · ".join(shared))
        return sec


# --------------------------------------------------------------------------- sections common to all OWS services

def _general(root, res):
    """Title, versions, provider, contact, fees – from ServiceIdentification/Provider or <Service>."""
    sec = Section(tr("About the service"), side=True)
    si = child(root, "ServiceIdentification")
    svc = si if si is not None else child(root, "Service")
    sp = child(root, "ServiceProvider")
    sec.add(tr("Version"), res.version)
    if si is not None:
        sec.add(tr("Supported versions"), _join(
            x for v in _texts(si, "ServiceTypeVersion") for x in re.split(r"[,\s]+", v)))
    if svc is not None:
        sec.add(tr("Description"), text(svc, "Abstract") or text(svc, "description"))
        kw = []
        for name in ("Keywords", "KeywordList", "keywords"):
            for box in children(svc, name):
                kw += (box.text or "").split(",") if not len(box) else [
                    (k.text or "").strip() for k in box]
        sec.add(tr("Keywords"), _join(k.strip() for k in kw))
    contact = _find(svc, "ContactInformation")
    if sp is not None:
        sec.add(tr("Provider"), text(sp, "ProviderName"))
        sec.add(tr("Website"), _href(child(sp, "ProviderSite")))
        for label, tag in ((tr("Contact"), "IndividualName"), (tr("E-mail"), "ElectronicMailAddress"),
                           (tr("Phone"), "Voice")):
            sec.add(label, _join((e.text or "").strip() for e in _desc(sp, tag)))
    elif contact is not None:
        for label, tag in ((tr("Provider"), "ContactOrganization"), (tr("Contact"), "ContactPerson"),
                           (tr("E-mail"), "ContactElectronicMailAddress"), (tr("Phone"), "ContactVoiceTelephone")):
            sec.add(label, _join((e.text or "").strip() for e in _desc(contact, tag)))
    if svc is not None:
        for label, tags in ((tr("Fees"), ("Fees", "fees")),
                            (tr("Access constraints"), ("AccessConstraints", "accessConstraints"))):
            sec.add(label, _join(text(svc, t) for t in tags))
    sec.add(tr("Update sequence"), root.get("updateSequence") or "")
    return sec


def _inspire(root):
    sec = Section("INSPIRE", side=True)
    for ext in _desc(root, "ExtendedCapabilities") + _desc(root, "ExtendedCapabilities_Type"):
        if "inspire" not in ext.tag.lower():
            continue
        sec.add(tr("Service type"), _join((e.text or "").strip() for e in _desc(ext, "SpatialDataServiceType")))
        sec.add(tr("Languages"), _join((e.text or "").strip() for e in _desc(ext, "Language")))
        sec.add(tr("Metadata record"), _join(
            text(e, "URL") for e in _desc(ext, "MetadataUrl") + _desc(ext, "MetadataURL")))
        sec.add(tr("Conformity"), _join((e.text or "").strip() for e in _desc(ext, "Degree")))
        break
    return sec


def _coverage_of_layers(res, sec):
    """Coordinate systems shared by all layers come first."""
    all_crs = {}
    for lyr in res.layers:
        for c in dict.fromkeys(normalize_crs(x) for x in lyr.crs):
            all_crs[c] = all_crs.get(c, 0) + 1
    if not all_crs:
        return
    ordered = sorted(all_crs, key=lambda c: -all_crs[c])
    sec.add(tr("Coordinate systems ({n})").format(n=len(ordered)), ", ".join(ordered))


_OPERATORS = {"equalto": "=", "notequalto": "≠", "lessthan": "<", "greaterthan": ">", "lessthanequalto": "≤",
              "lessthanorequalto": "≤", "greaterthanequalto": "≥", "greaterthanorequalto": "≥",
              "nullcheck": "Null", "simple_comparisons": "=, ≠, <, >, ≤, ≥"}


def _num(n):
    return f"{n:,}".replace(",", "\u00a0")


def _filters(root, sec):
    caps = next(iter(_desc(root, "Filter_Capabilities")), None)
    if caps is None:
        return
    comp, spatial, temporal, funcs = [], [], [], []
    for e in caps.iter():
        tag, name = local(e.tag), e.get("name") or ""
        if tag == "ComparisonOperator":
            comp.append(name or (e.text or "").strip())
        elif tag == "SpatialOperator":
            spatial.append(name)
        elif tag == "TemporalOperator":
            temporal.append(name)
        elif tag in ("Function", "FunctionName", "Function_Name"):
            funcs.append(name or (e.text or "").strip())
        elif tag in ("Spatial_Operators", "Comparison_Operators"):       # WFS 1.0
            (spatial if tag.startswith("S") else comp).extend(
                local(x.tag) for x in e if isinstance(x.tag, str))
    names = [_OPERATORS.get(c.lower(), c) for c in (re.sub(r"^PropertyIs", "", x) for x in comp)]
    sec.add(tr("Attribute filters"), _join(names), _flag(bool(comp)))
    sec.add(tr("Spatial filters"), _join(spatial), _flag(bool(spatial)))
    sec.add(tr("Temporal filters"), _join(temporal), _flag(bool(temporal)))
    if funcs:
        sec.add(tr("Filter functions"), _join(funcs), YES)


# --------------------------------------------------------------------------- one function per protocol

def _wfs(root, res, ows):
    f, lim = Section(tr("Features")), Section(tr("Limits and formats"))
    v2 = res.version.startswith("2")
    paging = ows.flag("ImplementsResultPaging")
    page = ows.number("CountDefault", "DefaultMaxFeatures")
    if paging:
        f.add(tr("Paging"), tr("default page: {n} features").format(n=_num(page)) if page else "", YES)
    elif paging is False or not v2:
        why = "" if v2 else tr("WFS {v} does not define paging").format(v=res.version)
        if page:
            why = tr("the server returns at most {n} features per request – large layers may be incomplete").format(
                n=_num(page))
        f.add(tr("Paging"), why, WARN if page else NO)
    else:
        f.add(tr("Paging"), tr("not declared"), UNKNOWN)
    _filters(root, f)
    if v2 or ows.flag("ImplementsSorting") is not None:
        f.add(tr("Sorting"), "", _flag(ows.flag("ImplementsSorting")))
    joins = [label for name, label in (("ImplementsStandardJoins", tr("attribute")),
                                       ("ImplementsSpatialJoins", tr("spatial")),
                                       ("ImplementsTemporalJoins", tr("temporal"))) if ows.flag(name)]
    if v2:
        f.add(tr("Joins between layers"), _join(joins), _flag(bool(joins)))
        f.add(tr("Stored queries"), "", _flag(ows.has("ListStoredQueries")))
    edit = ows.flag("ImplementsTransactionalWFS")
    edit = ows.has("Transaction") if edit is None else edit
    f.add(tr("Editing (WFS-T)"), "", _flag(edit))
    f.add(tr("Feature locking"), "", _flag(bool(ows.flag("ImplementsLockingWFS")) or ows.has("LockFeature")))
    if v2:
        f.add(tr("Feature versions"), "", _flag(ows.flag("ImplementsFeatureVersioning") or ows.flag(
            "ImplementsVersionNav")))
    lim.add(tr("Layers"), len(res.layers))
    lim.add(tr("Feature limit per request"), _num(page) if page else "")
    lim.add(tr("Protocol versions"), _join(ows.param("GetCapabilities", "acceptversions")))
    formats = ows.param("GetFeature", "outputformat", "format") or [x for lyr in res.layers for x in lyr.formats]
    lim.add(tr("Output formats"), _join(formats))
    _coverage_of_layers(res, lim)
    return [f, lim]


def _wms(root, res, ows):
    f, lim = Section(tr("Features")), Section(tr("Limits and formats"))
    layers = [e for e in _desc(root, "Layer") if text(e, "Name")]
    queryable = sum(1 for e in layers if (e.get("queryable") or "").lower() in ("1", "true"))
    info_op = ows.has("GetFeatureInfo")
    f.add(tr("Object information (GetFeatureInfo)"),
          tr("{n} of {m} layers").format(n=queryable, m=len(layers)) if info_op else "",
          _flag(info_op and queryable > 0) if info_op and queryable or not info_op else WARN)
    legends = sum(1 for e in layers if any(_desc(s, "LegendURL") for s in children(e, "Style")))
    f.add(tr("Legend"), tr("{n} of {m} layers").format(n=legends, m=len(layers)) if legends else "",
          _flag(bool(legends) or ows.has("GetLegendGraphic")))
    transparent = [x for x in res.formats if "png" in x.lower() or "gif" in x.lower()]
    f.add(tr("Transparent background"), _join(transparent), _flag(bool(transparent)))
    dims = {}
    for e in _desc(root, "Dimension") + _desc(root, "Extent"):
        dims.setdefault((e.get("name") or "").lower(), (e.text or "").strip())
    f.add(tr("Time dimension"), "", _flag("time" in dims))
    other = [d for d in dims if d not in ("time", "")]
    if other:
        f.add(tr("Other dimensions"), _join(other), YES)
    sld = next(iter(_desc(root, "UserDefinedSymbolization")), None)
    own_sld = sld is not None and (sld.get("SupportSLD") or "").lower() in ("1", "true")
    f.add(tr("Own styles (SLD)"), "", _flag(own_sld))
    f.add(tr("Cached tiles (WMS-C)"), "", _flag(bool(_desc(root, "TileSet"))))
    scaled = sum(1 for e in layers if any(child(e, t) is not None for t in (
        "MinScaleDenominator", "MaxScaleDenominator", "ScaleHint")))
    if scaled:
        f.add(tr("Scale limits"), tr("{n} of {m} layers – invisible outside their scale range").format(
            n=scaled, m=len(layers)), WARN)

    svc = child(root, "Service")
    w, h = (_int(text(svc, k)) if svc is not None else None for k in ("MaxWidth", "MaxHeight"))
    lim.add(tr("Layers"), len(res.layers))
    lim.add(tr("Maximum image size"), f"{w or '–'} × {h or '–'} px" if w or h else "")
    lim.add(tr("Layers in one request"), text(svc, "LayerLimit") if svc is not None else "")
    lim.add(tr("Image formats"), _join(res.formats))
    lim.add(tr("GetFeatureInfo formats"), _join(ows.param("GetFeatureInfo", "format")))
    lim.add(tr("Time range"), dims.get("time", ""))
    _coverage_of_layers(res, lim)
    return [f, lim]


def _wmts(root, res, ows):
    f, lim = Section(tr("Features")), Section(tr("Limits and formats"))
    contents = child(root, "Contents")
    layers = children(contents, "Layer") if contents is not None else []
    enc = [e.upper() for o in ows.ops.values() for e in o.encodings]
    rest = any(e.startswith("REST") for e in enc) or any(children(e, "ResourceURL") for e in layers)
    f.add(tr("KVP requests (GetTile)"), "", _flag("KVP" in enc or ows.has("GetTile") and not enc))
    f.add(tr("REST addresses"), "", _flag(rest))
    f.add(tr("Object information (GetFeatureInfo)"), "",
          _flag(ows.has("GetFeatureInfo") or any(children(e, "InfoFormat") for e in layers)))
    legends = sum(1 for e in layers if any(_desc(s, "LegendURL") for s in children(e, "Style")))
    f.add(tr("Legend"), tr("{n} of {m} layers").format(n=legends, m=len(layers)) if legends else "",
          _flag(bool(legends)))
    dims = _join(text(d, "Identifier") for e in layers for d in children(e, "Dimension"))
    f.add(tr("Dimensions (e.g. time)"), dims, _flag(bool(dims)))

    tms = Section(tr("Tile matrix sets"))
    mercator = False
    for t in children(contents, "TileMatrixSet") if contents is not None else []:
        crs = normalize_crs(text(t, "SupportedCRS"))
        mercator = mercator or crs in ("EPSG:3857", "EPSG:900913")
        mats = children(t, "TileMatrix")
        sizes = _join(f"{text(m, 'TileWidth')}×{text(m, 'TileHeight')}" for m in mats)
        scales = []
        for m in mats:
            try:
                scales.append(float(text(m, "ScaleDenominator")))
            except ValueError:
                continue
        rng = f"1:{max(scales):,.0f} – 1:{min(scales):,.0f}".replace(",", " ") if scales else ""
        tms.add(text(t, "Identifier"), " · ".join(x for x in (
            crs, tr("{n} zoom levels").format(n=len(mats)), sizes + " px" if sizes else "", rng) if x))
    f.add(tr("Web Mercator (EPSG:3857)"), "", _flag(mercator))
    lim.add(tr("Layers"), len(res.layers))
    lim.add(tr("Image formats"), _join(x for lyr in res.layers for x in lyr.formats))
    lim.add(tr("GetFeatureInfo formats"), _join(x for e in layers for x in _texts(e, "InfoFormat")))
    _coverage_of_layers(res, lim)
    return [f, lim, tms]


def _wcs(root, res, ows):
    f, lim = Section(tr("Features")), Section(tr("Limits and formats"))
    si = child(root, "ServiceIdentification")
    profiles = _texts(si, "Profile")
    if profiles:
        def prof(part):
            return any(part in p.lower() for p in profiles)
        for label, part in ((tr("Spatial subsetting"), "wcs/2.0/conf/core"),
                            (tr("Reprojection (output CRS)"), "service-extension_crs"),
                            (tr("Scaling"), "service-extension_scaling"),
                            (tr("Band selection"), "range-subsetting"),
                            (tr("Interpolation"), "service-extension_interpolation"),
                            (tr("GeoTIFF"), "geotiff-coverage"),
                            (tr("Processing (WCPS)"), "processcoverages"),
                            (tr("Editing (WCS-T)"), "transaction")):
            f.add(label, "", _flag(prof(part) or part == "wcs/2.0/conf/core" and prof("wcs_2.0") or (
                part == "geotiff-coverage" and any("tif" in x.lower() for x in res.formats))))
    else:
        f.add(tr("Spatial subsetting"), "", _flag(ows.has("GetCoverage")))
        f.add("DescribeCoverage", "", _flag(ows.has("DescribeCoverage")))
    lim.add(tr("Coverages"), len(res.layers))
    lim.add(tr("Output formats"), _join(res.formats or [x for lyr in res.layers for x in lyr.formats]))
    crs = [normalize_crs(e.text) for e in _desc(root, "crsSupported") if e.text]
    if crs:
        crs = list(dict.fromkeys(crs))
        lim.add(tr("Coordinate systems ({n})").format(n=len(crs)), ", ".join(crs))
    else:
        _coverage_of_layers(res, lim)
    lim.add(tr("Interpolation"), _join((e.text or "").strip().split("/")[-1] for e in _desc(
        root, "InterpolationSupported") + _desc(root, "interpolationMethod")))
    return [f, lim]


def _csw(root, _res, ows):
    f, lim = Section(tr("Features")), Section(tr("Limits and formats"))
    schemas = ows.param("GetRecords", "outputschema")
    f.add(tr("ISO 19139 records"), "", _flag(any("gmd" in s for s in schemas) if schemas else None))
    langs = ows.param("GetRecords", "constraintlanguage")
    f.add(tr("CQL queries"), "", _flag(any("CQL" in x.upper() for x in langs) if langs else None))
    _filters(root, f)
    f.add(tr("Single record by identifier"), "", _flag(ows.has("GetRecordById")))
    f.add(tr("Harvesting"), "", _flag(ows.has("Harvest")))
    f.add(tr("Editing (CSW-T)"), "", _flag(ows.has("Transaction")))
    lim.add(tr("Output formats"), _join(ows.param("GetRecords", "outputformat")))
    lim.add(tr("Record schemas"), _join(schemas))
    lim.add(tr("Record types"), _join(ows.param("GetRecords", "typenames")))
    queryables = [v for k, (_d, vals) in ows.constraints.items() if "queryables" in k for v in vals]
    lim.add(tr("Searchable fields ({n})").format(n=len(queryables)), _join(queryables))
    return [f, lim]


_XML = {WFS: _wfs, WMS: _wms, WMTS: _wmts, WCS: _wcs, CSW: _csw}


def from_xml(root, res):
    """Parsed GetCapabilities document -> [Section]."""
    ows = _Ows(root)
    own = _XML[res.protocol](root, res, ows)
    return [s for s in own + [ows.section(), _general(root, res), _inspire(root)] if s.items]


# --------------------------------------------------------------------------- OGC API

# (label source, regular expression matched against the conformance classes)
def _oapi_classes():
    return (
        (tr("Features (vector data)"), r"ogcapi-features-1/.*conf/core"),
        (tr("Coordinate systems other than WGS84"), r"ogcapi-features-2/.*conf/crs"),
        (tr("Attribute filters (queryables)"), r"ogcapi-features-3/.*conf/queryables"),
        (tr("CQL2 filters"), r"(cql2.*conf/|ogcapi-features-3/.*conf/(features-)?filter)"),
        (tr("Editing (create / update / delete)"), r"ogcapi-features-4/.*conf/"),
        (tr("Sorting"), r"conf/.*sort"),
        (tr("GeoJSON"), r"ogcapi-features-1/.*conf/geojson"),
        (tr("GML"), r"ogcapi-features-1/.*conf/gmlsf"),
        (tr("Tiles"), r"ogcapi-tiles-1/.*conf/(core|tileset)"),
        (tr("Vector tiles (MVT)"), r"ogcapi-tiles-1/.*conf/mvt"),
        (tr("Maps (images)"), r"ogcapi-maps-1/.*conf/core"),
        (tr("Coverages (raster data)"), r"ogcapi-coverages-1/.*conf/(core|geodata-coverage)"),
        (tr("Styles"), r"ogcapi-styles-1/.*conf/core"),
        (tr("Records (catalogue)"), r"ogcapi-records-1/.*conf/"),
        (tr("EDR (environmental data)"), r"ogcapi-edr-1/.*conf/core"),
        (tr("Processes"), r"ogcapi-processes-1/.*conf/core"),
    )


def _json(data):
    try:
        doc = json.loads(data.decode("utf-8-sig") if isinstance(data, bytes) else data)
    except (ValueError, UnicodeDecodeError):
        return None
    return doc if isinstance(doc, dict) else None


def oapi_service_desc(landing_data):
    """Address of the OpenAPI (JSON) document from the landing page, "" when there is none."""
    best = ""
    for lnk in (_json(landing_data) or {}).get("links") or []:
        if isinstance(lnk, dict) and lnk.get("rel") == "service-desc" and lnk.get("href"):
            if "json" in (lnk.get("type") or ""):
                return str(lnk["href"])
            best = best or str(lnk["href"])
    return best


def _resolve(doc, node):
    """Local $ref (#/components/parameters/limit); remote ones give just the parameter name."""
    ref = node.get("$ref") if isinstance(node, dict) else None
    if not ref:
        return node if isinstance(node, dict) else {}
    cur = doc
    if ref.startswith("#/"):
        for part in ref[2:].split("/"):
            cur = cur.get(part) if isinstance(cur, dict) else None
        if isinstance(cur, dict):
            return cur
    return {"name": ref.rsplit("/", 1)[-1]}


def from_oapi(res, landing_data, conformance_data, openapi_data):
    """Landing page + /conformance + OpenAPI (each may be None) -> [Section]."""
    landing, conf, api = _json(landing_data) or {}, _json(conformance_data) or {}, _json(openapi_data) or {}
    f, lim = Section(tr("Features")), Section(tr("Limits and formats"))
    classes = [c for c in conf.get("conformsTo") or landing.get("conformsTo") or [] if isinstance(c, str)]
    seen, defaults, maxima, n_paths = {}, set(), set(), 0
    for path, item in (api.get("paths") or {}).items():
        if not path.rstrip("/").endswith("/items") or not isinstance(item, dict):
            continue
        n_paths += 1
        for p in (item.get("get") or {}).get("parameters") or []:
            p = _resolve(api, p)
            name = re.sub(r"\.(ya?ml|json)$", "", str(p.get("name") or ""))
            if not name or p.get("in", "query") != "query":
                continue
            seen[name] = seen.get(name, 0) + 1
            if name == "limit":
                schema = _resolve(api, p.get("schema") or {})
                defaults.add(_int(schema.get("default")))
                maxima.add(_int(schema.get("maximum")))
    # parameters of a single collection are its attributes – keep those shared by most collections
    params = [n for n, k in seen.items() if k * 2 >= n_paths]
    if "limit" in seen or any(re.search(r"ogcapi-features-1/.*conf/core", c) for c in classes):
        def span(values):
            v = sorted(x for x in values if x)
            return "" if not v else str(v[0]) if v[0] == v[-1] else f"{v[0]}–{v[-1]}"
        parts = [tr("default page: {n} features").format(n=span(defaults))] if span(defaults) else []
        if span(maxima):
            parts.append(tr("maximum: {n}").format(n=span(maxima)))
        f.add(tr("Paging"), ", ".join(parts), YES)
    for label, rx in _oapi_classes() if classes else ():
        f.add(label, "", _flag(any(re.search(rx, c, re.I) for c in classes)))
    if not classes:
        f.add(tr("Conformance classes"), tr("not declared"), UNKNOWN)
    lim.add(tr("Collections"), len(res.layers))
    lim.add(tr("Query parameters"), _join(params))
    _coverage_of_layers(res, lim)

    about = Section(tr("About the service"), side=True)
    info = api.get("info") if isinstance(api.get("info"), dict) else {}
    contact = info.get("contact") if isinstance(info.get("contact"), dict) else {}
    lic = info.get("license") if isinstance(info.get("license"), dict) else {}
    about.add(tr("Version"), info.get("version"))
    about.add(tr("Description"), landing.get("description") or info.get("description"))
    about.add(tr("Keywords"), _join(str(k) for k in info.get("x-keywords") or landing.get("keywords") or []))
    about.add(tr("Provider"), contact.get("name"))
    about.add(tr("E-mail"), contact.get("email"))
    about.add(tr("Website"), contact.get("url"))
    about.add(tr("License"), lic.get("name"))
    about.add(tr("Terms of use"), info.get("termsOfService"))
    std = Section(tr("Conformance classes"), side=True)
    groups = {}
    for c in classes:
        m = re.search(r"/spec/([^/]+)/([^/]+)/(?:conf|req)/(.+)$", c)
        if m:
            groups.setdefault(f"{m.group(1)} {m.group(2)}", []).append(m.group(3))
        else:
            groups.setdefault(tr("Other"), []).append(c)
    for k, v in groups.items():
        std.add(k, ", ".join(v))
    return [s for s in (f, lim, about, std) if s.items]


# --------------------------------------------------------------------------- everything else

def basic(res):
    """Services without a capabilities document: tiles, ATOM, PostgreSQL."""
    sec, about = Section(tr("Features")), Section(tr("About the service"), side=True)
    if res.protocol in (XYZ, VT):
        for lyr in res.layers[:20]:
            lnk = lyr.links
            sec.add(lyr.title, " · ".join(x for x in (
                tr("zoom levels {a}–{b}").format(a=lnk.get("zmin", 0), b=lnk.get("zmax", "?")),
                tr("vector") if res.protocol == VT else tr("raster")) if x))
            about.add(tr("Address"), lnk.get("template"))
    elif res.protocol == ATOM:
        sec.add(tr("Data sets"), len(res.layers))
        sec.add(tr("Files in the feed"), sum(len(x.links.get("files") or []) for x in res.layers) or "")
        sec.add(tr("Data sets with their own feed"), sum(1 for x in res.layers if x.links.get("feed")) or "")
        _coverage_of_layers(res, sec)
    elif res.protocol == PG:
        for kind, label in (("vector", tr("Spatial tables")), ("raster", tr("Raster tables")),
                            ("table", tr("Tables without geometry"))):
            sec.add(label, sum(1 for x in res.layers if x.links.get("kind") == kind) or "")
        sec.add(tr("Views"), sum(1 for x in res.layers if x.meta.get("view")) or "")
        sec.add(tr("Schemas"), _join(x.links.get("schema", "") for x in res.layers))
        _coverage_of_layers(res, sec)
    if res.note:
        about.add(tr("Note"), res.note)
    return [s for s in (sec, about) if s.items]


def needs_more(res):
    """True when the full description needs additional requests (done when the tab is opened)."""
    return not res.info and (res.protocol == CSW or res.protocol in OAPI_PROTOCOLS)

