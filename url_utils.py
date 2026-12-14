# -*- coding: utf-8 -*-
"""URL normalisation and probe-URL construction (pure Python, no QGIS imports)."""

from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode, quote

# Query keys that describe a single OGC request and must not be carried over
# to the probes. Everything else (map=..., key=..., token=..., apikey=...) stays.
REQUEST_KEYS = {
    "service", "request", "version", "acceptversions", "typename", "typenames",
    "layers", "layer", "query_layers", "styles", "style", "bbox", "crs", "srs",
    "srsname", "width", "height", "format", "outputformat", "transparent",
    "tilematrixset", "tilematrix", "tilerow", "tilecol", "count", "maxfeatures",
    "startindex", "resulttype", "featureid", "resourceid", "f", "limit", "offset",
    "sections", "updatesequence", "language", "exceptions", "info_format", "i", "j", "x", "y",
}


def _encode_query(pairs):
    return urlencode(pairs, quote_via=quote, safe="/:,@")


def normalize_url(url):
    """Return (base_url, kept_query_pairs).

    base_url has no request-specific parameters; kept parameters are re-encoded.
    """
    url = (url or "").strip()
    if not url:
        return "", []
    if "://" not in url:
        url = "https://" + url
    parts = urlsplit(url)
    kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if k.lower() not in REQUEST_KEYS]
    base = urlunsplit((parts.scheme, parts.netloc, parts.path, _encode_query(kept), ""))
    return base, kept


def is_direct_document(url):
    """True when the URL points at a static capabilities document (e.g. RESTful WMTS)."""
    path = urlsplit(url).path.lower()
    return path.endswith(".xml") or "wmtscapabilities" in path or "getcapabilities" in path


def add_query(url, extra):
    """Append parameters to a URL that may already have a query string."""
    parts = urlsplit(url)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    pairs += list(extra)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, _encode_query(pairs), ""))


def ows_capabilities_url(base, service):
    return add_query(base, [("SERVICE", service), ("REQUEST", "GetCapabilities")])


def oapi_landing_url(base):
    """Strip OGC API sub-resources so we land on the landing page."""
    parts = urlsplit(base)
    segs = parts.path.rstrip("/").split("/")
    for i, s in enumerate(segs):
        if s.lower() in ("collections", "conformance") and i > 0:
            segs = segs[:i]
            break
    else:
        last = segs[-1].lower() if segs else ""
        if last == "api" and len(segs) > 1:
            # /api is the OpenAPI document, the landing page is one level up
            segs = segs[:-1]
        elif last in ("ows", "wms", "wfs", "wcs") and any(x.lower() == "geoserver" for x in segs):
            # GeoServer publishes OGC API Features next to its OWS endpoints
            segs = segs[:-1] + ["ogc", "features", "v1"]
    path = "/".join(segs).rstrip("/")
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


def oapi_path(landing, sub):
    """landing + '/sub' keeping the query string (key=..., token=...) intact."""
    parts = urlsplit(landing)
    path = parts.path.rstrip("/") + "/" + sub.lstrip("/")
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


def oapi_json_url(url):
    return add_query(url, [("f", "json")])
