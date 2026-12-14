# -*- coding: utf-8 -*-
"""Connections saved in QGIS (Browser / Data Source Manager / MetaSearch): read them and add new ones.

QGIS has no common API for this, so the settings are read directly:
  - QGIS >= 3.30: connections/ows/items/<wms|wfs|wcs>/connections/items/<name>/…, connections/xyz/items/<name>/…,
    connections/vector-tile/items/<name>/…,
  - older QGIS:   qgis/connections-<wms|wfs|wcs|xyz|vector-tile>/<name>/… and qgis/<WMS|WFS|WCS>/<name>/authcfg,
  - MetaSearch/<name>/… (CSW), PostgreSQL – through the provider API.

Passwords are never shown or written; existing connections change only through update() and delete().
"""

import re
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlsplit, urlunsplit

import qgis.core
from qgis.core import QgsDataSourceUri, QgsProviderRegistry, QgsSettings

from . import pg
from . import url_utils as U
from .capabilities_parser import CSW, OAPIF, PG, VT, WCS, WFS, WMS, WMTS, XYZ
from .i18n import tr
from .prober import CSW_P, OAPI, PG_P, TILES

NEW_LAYOUT = hasattr(qgis.core, "QgsSettingsTree")   # QGIS 3.30+
OAPIF_VERSION = "OGC_API_FEATURES"
CSW_TYPE = "OGC CSW 2.0.2"
SECRET_KEYS = {"key", "apikey", "api_key", "token", "access_token", "password", "pwd", "pass", "secret", "sig"}

# our option: (key in QGIS >= 3.30, key in older QGIS)
_KEYS = {
    "version": ("version", "version"),
    "wfs_paging": ("paging-enabled", "pagingenabled"),
    "wfs_page_size": ("page-size", "pagesize"),
    "wfs_max_features": ("max-num-features", "maxnumfeatures"),
    "invert_axis": ("invert-axis-orientation", "invertAxisOrientation"),
    "ignore_axis": ("ignore-axis-orientation", "ignoreAxisOrientation"),
    "ignore_getmap_url": ("ignore-get-map-uri", "ignoreGetMapURI"),
    "style": ("styleUrl", "styleUrl"),
    "service_type": ("service-type", "serviceType"),
}


@dataclass
class Connection:
    protocol: str                # WMS (also WMTS) | WFS | OAPIF | WCS | XYZ | VT | CSW | PG
    name: str
    url: str = ""                # what is typed into the toolbar (PostgreSQL: the connection name)
    mode: str = ""               # toolbar mode, "" = Auto
    info: str = ""               # second line of the card
    options: dict = field(default_factory=dict)   # plugin settings overridden by this connection
    tiles: dict = field(default_factory=dict)     # XYZ / vector tiles: zmin, zmax, style
    login: bool = False          # user name and password stored in the connection


def _key(option):
    return _KEYS[option][0 if NEW_LAYOUT else 1]


def _group(protocol):
    """Settings group that holds the connections of one kind (without the trailing slash)."""
    if protocol == CSW:
        return "MetaSearch"
    if protocol in (XYZ, VT):
        part = "xyz" if protocol == XYZ else "vector-tile"
        return f"connections/{part}/items" if NEW_LAYOUT else f"qgis/connections-{part}"
    part = "wfs" if protocol == OAPIF else protocol.lower()
    return f"connections/ows/items/{part}/connections/items" if NEW_LAYOUT else f"qgis/connections-{part}"


def _credentials(protocol, name):
    """Group with authcfg / username / password of an OWS connection."""
    if NEW_LAYOUT or protocol in (XYZ, VT, CSW):
        return f"{_group(protocol)}/{name}"
    return f"qgis/{WFS if protocol == OAPIF else protocol}/{name}"


def _groups(path):
    s = QgsSettings()
    s.beginGroup(path)
    names = s.childGroups()
    s.endGroup()
    return names


def _bool(value):
    return str(value).strip().lower() in ("true", "1", "enabled", "yes")


def _int(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


# --------------------------------------------------------------------------- reading

def _options(protocol, name):
    s = QgsSettings()
    base, out = f"{_group(protocol)}/{name}/", {}
    authcfg = s.value(_credentials(protocol, name) + "/authcfg", "") or ""
    if authcfg:
        out["authcfg"] = str(authcfg)
    for opt in ("invert_axis", "ignore_axis", "ignore_getmap_url"):
        if _bool(s.value(base + _key(opt), False)):
            out[opt] = True
    if protocol in (WFS, OAPIF):
        paging = s.value(base + _key("wfs_paging"), None)
        text = str(paging).lower() if paging is not None else "default"
        if text in ("enabled", "disabled"):
            out["wfs_paging"] = "on" if text == "enabled" else "off"
        elif text == "false":       # older QGIS: a check box that is on by default
            out["wfs_paging"] = "off"
        for opt in ("wfs_page_size", "wfs_max_features"):
            if _int(s.value(base + _key(opt), 0)):
                out[opt] = _int(s.value(base + _key(opt), 0))
    return out


def _read(protocol):
    s = QgsSettings()
    out = []
    for name in _groups(_group(protocol)):
        base = f"{_group(protocol)}/{name}/"
        url = str(s.value(base + "url", "") or "").strip()
        if not url:
            continue
        kind, mode, tiles = protocol, "", {}
        options = _options(protocol, name) if protocol != CSW else {}
        if protocol == WMS:
            # QGIS keeps WMS and WMTS together – Auto decides unless the address tells
            low = url.lower()
            mode = WMTS if "wmts" in low else WMS if "wms" in low else ""
            if mode == WMTS:
                kind = WMTS
        elif protocol == WFS:
            if str(s.value(base + _key("version"), "")) == OAPIF_VERSION:
                kind, mode = OAPIF, OAPI
            else:
                mode = WFS
        elif protocol == WCS:
            mode = WCS
        elif protocol == CSW:
            if str(s.value(base + "catalog-type", "") or CSW_TYPE) != CSW_TYPE:
                continue   # OGC API Records – not supported by this plugin
            mode = CSW_P
        else:
            mode = TILES
            for k in ("zmin", "zmax"):
                v = s.value(base + k, None)
                if v not in (None, "") and _int(v) >= 0:
                    tiles[k] = _int(v)
            style = s.value(base + _key("style"), "") if protocol == VT else ""
            if style:
                tiles["style"] = str(style)
        cred = _credentials(protocol, name)
        login = bool(s.value(cred + "/username", "") or s.value(cred + "/password", ""))
        load = url
        if protocol == VT and str(s.value(base + _key("service_type"), "")).lower() == "arcgis":
            load = U.add_query(url, [("f", "json")])
        out.append(Connection(kind, name, load, mode, url, options, tiles, login and "authcfg" not in options))
    return out


def _read_pg():
    md = QgsProviderRegistry.instance().providerMetadata("postgres")
    if md is None:
        return []
    out = []
    for name, conn in md.connections(False).items():
        uri = QgsDataSourceUri(conn.uri())
        where = uri.service() or f"{uri.host() or 'localhost'}/{uri.database()}"
        out.append(Connection(PG, name, name, PG_P, where))
    return out


def all_connections():
    """Every connection this plugin can load, grouped by kind and sorted by name."""
    out = []
    for protocol in (WMS, WFS, WCS, XYZ, VT, CSW):
        out += _read(protocol)
    out += _read_pg()
    order = (WMS, WMTS, WFS, OAPIF, WCS, XYZ, VT, CSW, PG)
    return sorted(out, key=lambda c: (order.index(c.protocol), c.name.lower()))


# --------------------------------------------------------------------------- writing

def clean_url(url):
    """Address without user:password@ ."""
    p = urlsplit(url)
    if "@" not in p.netloc:
        return url
    return urlunsplit((p.scheme, p.netloc.rsplit("@", 1)[1], p.path, p.query, p.fragment))


def has_secret(url):
    return any(k.lower() in SECRET_KEYS for k, _v in parse_qsl(urlsplit(url).query))


def display_url(con):
    return pg.safe_label(con.url) if con.protocol == PG else con.url


def option_labels(options):
    labels = {"authcfg": tr("authentication"), "wfs_paging": tr("paging"), "wfs_page_size": tr("page size"),
              "wfs_max_features": tr("feature limit"), "invert_axis": tr("axis orientation"),
              "ignore_axis": tr("axis orientation"), "ignore_getmap_url": tr("GetMap address")}
    return list(dict.fromkeys(labels[k] for k in options if k in labels))


def clean_name(name):
    """Slashes are group separators in the settings."""
    return " ".join(re.sub(r"[\\/]+", "-", name or "").split())[:80].strip()


def draft(service, settings):
    """ServiceResult -> Connection ready for save(), None when QGIS has no such connections.

    settings: callable(key) -> plugin setting; non-default ones are stored with the connection."""
    p, url, tiles = service.protocol, service.url, {}
    if p in (WMTS, CSW, WMS, WFS, OAPIF, WCS):
        url = service.capabilities_url if p == WMTS else url
    elif p in (XYZ, VT):
        lnk = service.layers[0].links if service.layers else {}
        url = lnk.get("template") or lnk.get("arcgis") or ""
        tiles = {k: lnk[k] for k in ("zmin", "zmax", "style", "arcgis") if lnk.get(k) is not None}
    elif p != PG:
        return None
    if not url:
        return None
    con = Connection(p, "", clean_url(url) if p != PG else url, tiles=tiles)
    host = urlsplit(con.url).hostname or ""
    con.name = unique_name(p, clean_name(service.title) or host or p)
    wanted = ["authcfg"] if p != CSW else []
    if p in (WMS, WFS, WCS):
        wanted += ["invert_axis", "ignore_axis"]
    if p == WMS:
        wanted.append("ignore_getmap_url")
    if p in (WFS, OAPIF):
        wanted += ["wfs_paging", "wfs_page_size", "wfs_max_features"]
    con.options = {k: settings(k) for k in wanted if settings(k) not in ("", 0, False, "default")}
    return con


def names(protocol):
    """Names already taken in the settings group used by this protocol."""
    if protocol == PG:
        return set(pg.saved_connections())
    return set(_groups(_group(WMS if protocol == WMTS else protocol)))


def unique_name(protocol, name):
    taken = {n.lower() for n in names(protocol)}
    out, n = name, 2
    while out.lower() in taken:
        out, n = f"{name} ({n})", n + 1
    return out


def _same(url):
    return U.normalize_url(url)[0].rstrip("?&/").lower()


def find(con):
    """Name of an existing connection to the same address, or ""."""
    if con.protocol == PG:
        if con.url in pg.saved_connections():
            return con.url
        new = QgsDataSourceUri(pg.to_libpq(con.url))
        md = QgsProviderRegistry.instance().providerMetadata("postgres")
        for name, old in (md.connections(False) if md is not None else {}).items():
            uri = QgsDataSourceUri(old.uri())
            same_user = not uri.username() or not new.username() or uri.username() == new.username()
            if same_user and (uri.port() or "5432") == (new.port() or "5432") and all(
                    getattr(uri, a)() == getattr(new, a)() for a in ("service", "host", "database")):
                return name
        return ""
    group = WMS if con.protocol == WMTS else WFS if con.protocol == OAPIF else con.protocol
    for other in _read(group):
        if (group != WFS or other.protocol == con.protocol) and _same(other.info) == _same(con.url):
            return other.name
    return ""


def save(con, name):
    """Add a connection to QGIS. Raises ValueError when the name is empty or taken."""
    name = clean_name(name)
    if not name:
        raise ValueError(tr("Enter a name"))
    if name.lower() in {n.lower() for n in names(con.protocol)}:
        raise ValueError(tr("A connection with this name already exists"))
    if con.protocol == PG:
        uri = QgsDataSourceUri(pg.to_libpq(con.url))
        uri.setPassword("")
        if con.options.get("authcfg"):
            uri.setAuthConfigId(con.options["authcfg"])
        md = QgsProviderRegistry.instance().providerMetadata("postgres")
        try:
            md.saveConnection(md.createConnection(uri.uri(False), {"saveUsername": True}), name)
        except Exception as e:  # noqa: BLE001 - QgsProviderConnectionException
            raise ValueError(str(e))
        return name

    s = QgsSettings()
    group = WMS if con.protocol == WMTS else con.protocol
    base = f"{_group(group)}/{name}/"
    s.setValue(base + "url", con.url)
    if group == CSW:
        s.setValue(base + "catalog-type", CSW_TYPE)
        return name
    opts = con.options
    if opts.get("authcfg"):
        s.setValue(_credentials(group, name) + "/authcfg", opts["authcfg"])
    if group in (XYZ, VT):
        for k in ("zmin", "zmax"):
            if k in con.tiles:
                s.setValue(base + k, int(con.tiles[k]))
        if group == VT and con.tiles.get("style"):
            s.setValue(base + _key("style"), con.tiles["style"])
        if group == VT and con.tiles.get("arcgis"):
            s.setValue(base + _key("service_type"), "arcgis")
        return name
    for opt in ("invert_axis", "ignore_axis", "ignore_getmap_url"):
        if opts.get(opt):
            s.setValue(base + _key(opt), True)
    if group in (WFS, OAPIF):
        s.setValue(base + _key("version"), OAPIF_VERSION if group == OAPIF else "auto")
        if opts.get("wfs_paging"):
            on = opts["wfs_paging"] == "on"
            s.setValue(base + _key("wfs_paging"), ("enabled" if on else "disabled") if NEW_LAYOUT else on)
        for opt in ("wfs_page_size", "wfs_max_features"):
            if opts.get(opt):
                s.setValue(base + _key(opt), str(opts[opt]))
    return name


# --------------------------------------------------------------------------- editing and deleting

# fields of the plugin's own edit dialog -> settings keys (WMS, WFS and WCS use the QGIS dialog)
EDIT_FIELDS = {
    XYZ: ("url", "zmin", "zmax", "authcfg"),
    VT: ("url", "style", "zmin", "zmax", "authcfg"),
    CSW: ("url",),
    PG: ("service", "host", "port", "database", "authcfg"),
}


def _path(con):
    """Settings group of one existing connection; an empty name would mean the whole list."""
    if not con.name.strip():
        raise ValueError(tr("Enter a name"))
    if con.protocol == PG:
        return f"PostgreSQL/connections/{con.name}"
    return f"{_group(WMS if con.protocol == WMTS else con.protocol)}/{con.name}"


def _field_key(field_name):
    return _key("style") if field_name == "style" else field_name


def values(con):
    """Current values of the edit dialog fields."""
    s, base = QgsSettings(), _path(con)
    return {f: s.value(f"{base}/{_field_key(f)}", "") or "" for f in EDIT_FIELDS[con.protocol]}


def _exists(path):
    s = QgsSettings()
    s.beginGroup(path)
    found = bool(s.allKeys())
    s.endGroup()
    return found


def update(con, name, fields):
    """Change (and rename) an XYZ, vector tile, CSW or PostgreSQL connection; other settings stay as they are."""
    name = clean_name(name) if name != con.name else name
    if not name:
        raise ValueError(tr("Enter a name"))
    if name.lower() in {n.lower() for n in names(con.protocol)} - {con.name.lower()}:
        raise ValueError(tr("A connection with this name already exists"))
    s, base = QgsSettings(), _path(con)
    if not _exists(base):
        raise ValueError(tr("The connection no longer exists in QGIS"))
    if name != con.name:
        s.beginGroup(base)
        stored = {k: s.value(k) for k in s.allKeys()}
        s.endGroup()
        con_new = Connection(con.protocol, name)
        for k, v in stored.items():
            if v is not None:
                s.setValue(f"{_path(con_new)}/{k}", v)
        s.remove(base)
        base = _path(con_new)
    for f, v in fields.items():
        s.setValue(f"{base}/{_field_key(f)}", v)
    return name


def delete(con):
    """Remove one connection from QGIS. Layers already in projects do not depend on it."""
    path = _path(con)
    if con.protocol == PG:
        md = QgsProviderRegistry.instance().providerMetadata("postgres")
        try:
            md.deleteConnection(con.name)
        except Exception as e:  # noqa: BLE001 - QgsProviderConnectionException
            raise ValueError(str(e))
    else:
        s = QgsSettings()
        s.remove(path)
        if con.protocol not in (XYZ, VT, CSW):
            s.remove(_credentials(WMS if con.protocol == WMTS else con.protocol, con.name))
    if _exists(path):
        raise ValueError(tr("QGIS does not allow deleting it (set by the administrator)"))
