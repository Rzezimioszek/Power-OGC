# -*- coding: utf-8 -*-
"""Browser access (CORS) of a service – pure Python, no QGIS imports.

QGIS does not care about CORS, but web maps (OpenLayers, Leaflet, MapLibre…) do: a page on
another domain can read a response only when the server allows it. Two requests are sent with
the Origin of a foreign page:
  GET      – the document address (simple request: does the server allow other domains?),
  OPTIONS  – a preflight for POST with Content-Type (XML/JSON bodies, own headers).
"""

import re

from .capabilities_parser import CSW, PG, VT, XYZ
from .i18n import tr
from .service_info import NO, WARN, YES, Param, Section
from . import url_utils as U

ORIGIN = "https://example.org"     # a page on a domain the server cannot know
PREFLIGHT_METHOD = "POST"
PREFLIGHT_HEADERS = "content-type"

_TILE = re.compile(r"\{(z|x|y|-y)\}", re.IGNORECASE)


def probe_url(res):
    """The address checked for a service, '' when there is nothing a browser could fetch."""
    if res.protocol == PG:
        return ""
    if res.protocol == CSW:
        url = U.ows_capabilities_url(res.url, CSW)
    else:
        url = res.capabilities_url or res.url
    if res.protocol in (XYZ, VT):
        url = _TILE.sub("0", url).replace("{s}", "a")
    if not url.lower().startswith(("http://", "https://")) or "{" in url:
        return ""
    return url


def _list(value):
    return [x.strip() for x in (value or "").split(",") if x.strip()]


def section(url, get, options, protocol=""):
    """get / options: (headers: dict with lower-case names, status, error) or None while running."""
    sec = Section(tr("Browser access (CORS)"), side=True)
    tip = tr("Matters for web pages on other domains (OpenLayers, Leaflet, MapLibre…). "
             "QGIS and other desktop programs are not affected.")
    if get is None or options is None:
        sec.items.append(Param(tr("Checking…"), tip=tip))
        return sec

    headers, status, error = get
    allow = headers.get("access-control-allow-origin", "").strip()
    if error and not headers:
        sec.add(tr("Requests from other domains"), tr("not checked: {error}").format(error=error), "", tip)
    elif allow == "*":
        sec.add(tr("Requests from other domains"), tr("all domains (Access-Control-Allow-Origin: *)"), YES, tip)
    elif allow == ORIGIN:
        sec.add(tr("Requests from other domains"), tr("all domains – the server repeats the page's domain"),
                YES, tip)
        if "origin" not in [x.lower() for x in _list(headers.get("vary"))]:
            sec.add(tr("Vary: Origin"), tr("missing – caches may give one domain an answer meant for another"),
                    WARN, tr("A server that repeats the Origin should send 'Vary: Origin'."))
    elif allow:
        sec.add(tr("Requests from other domains"), tr("only: {value}").format(value=allow), WARN,
                tr("Pages on other domains are blocked."))
    else:
        sec.add(tr("Requests from other domains"), tr("blocked – browsers do not let pages read the responses"),
                NO, tip + " " + tr("Images (WMS GetMap, tiles) can still be shown; reading data "
                                   "(GetFeatureInfo, WFS, JSON, pixels) needs a proxy."))
    if allow:
        cred = headers.get("access-control-allow-credentials", "").strip().lower() == "true"
        ok = cred and allow != "*"
        sec.add(tr("With login (cookies, HTTP authentication)"), "" if ok else tr("not allowed"),
                YES if ok else NO, tr("Access-Control-Allow-Credentials: true together with a named origin."))
        sec.add(tr("Headers readable by scripts"), ", ".join(_list(headers.get("access-control-expose-headers"))))

    o_headers, o_status, o_error = options
    o_allow = o_headers.get("access-control-allow-origin", "").strip()
    label = tr("Preflight requests (POST, own headers)")
    o_tip = tr("A browser asks with OPTIONS before POST with an XML/JSON body (e.g. WFS GetFeature "
               "in POST) or before sending headers such as Authorization.")
    if o_error and not o_headers:
        sec.add(label, tr("not checked: {error}").format(error=o_error), "", o_tip)
    elif protocol in (XYZ, VT) and not o_allow:
        pass   # tiles are fetched with plain GET – a preflight does not matter
    elif not o_allow:
        sec.add(label, tr("blocked"), NO, o_tip)
    elif o_status and not 200 <= o_status < 300:
        sec.add(label, tr("the server answers OPTIONS with HTTP {status}").format(status=o_status), NO, o_tip)
    else:
        methods = _list(o_headers.get("access-control-allow-methods"))
        allowed = _list(o_headers.get("access-control-allow-headers"))
        # without Allow-Methods browsers still allow GET, HEAD and POST; Content-Type with an
        # XML/JSON value must be listed in Allow-Headers (or "*")
        post = not methods or "*" in methods or PREFLIGHT_METHOD in [m.upper() for m in methods]
        ctype = "*" in allowed or PREFLIGHT_HEADERS in [h.lower() for h in allowed]
        parts = []
        if not ctype:
            parts.append(tr("Content-Type header not allowed"))
        if methods:
            parts.append(tr("methods: {list}").format(list=", ".join(methods)))
        if allowed:
            parts.append(tr("headers: {list}").format(list=", ".join(allowed)))
        age = o_headers.get("access-control-max-age", "").strip()
        if age.isdigit():
            parts.append(tr("remembered for {n} s").format(n=age))
        state = YES if post and ctype else "" if protocol in (XYZ, VT) else WARN
        sec.add(label, "; ".join(parts), state, o_tip)

    if url.lower().startswith("http://"):
        sec.add(tr("HTTPS"), tr("pages served over HTTPS cannot use an http:// address (mixed content)"), WARN)
    else:
        sec.add(tr("HTTPS"), "", YES)
    sec.add(tr("Checked"), f"{url} · Origin: {ORIGIN}" + (f" · HTTP {status}" if status else ""))
    return sec
