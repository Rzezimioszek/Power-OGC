# -*- coding: utf-8 -*-
"""PostgreSQL / PostGIS: saved QGIS connections or a connection string -> list of tables.

Accepted input:
  - the name of a PostgreSQL connection saved in QGIS (Browser / Data Source Manager),
  - postgresql://user[:password]@host[:port]/dbname[?sslmode=...],
  - PG:host=... dbname=... (GDAL style) or a plain libpq string "host=... dbname=...",
  - service=name (pg_service.conf).
"""

import re
from urllib.parse import urlsplit, unquote, parse_qsl

from qgis.core import (
    Qgis, QgsAbstractDatabaseProviderConnection, QgsApplication, QgsCredentials, QgsDataSourceUri, QgsMessageLog, QgsProviderRegistry,
    QgsWkbTypes,
)

from . import service_info
from .capabilities_parser import PG, LayerInfo, ServiceResult
from .i18n import tr

_LIBPQ_KEYS = ("host=", "dbname=", "service=", "port=", "user=")
# Qgis.GeometryType exists since QGIS 3.30; older versions have QgsWkbTypes.GeometryType
_GT = getattr(Qgis, "GeometryType", None)
_NO_GEOMETRY = (_GT.Null, _GT.Unknown) if _GT is not None else (
    QgsWkbTypes.GeometryType.NullGeometry, QgsWkbTypes.GeometryType.UnknownGeometry)
SYSTEM_SCHEMAS = {"information_schema", "pg_catalog", "pg_toast", "topology", "tiger", "tiger_data"}
POSTGIS_TABLES = {"spatial_ref_sys", "geometry_columns", "geography_columns", "raster_columns",
                  "raster_overviews", "layer", "topology"}
KEY_CANDIDATES = ("id", "gid", "fid", "ogc_fid", "objectid", "ogr_fid")


def _metadata():
    return QgsProviderRegistry.instance().providerMetadata("postgres")


def saved_connections():
    md = _metadata()
    return sorted(md.connections().keys()) if md is not None else []


def looks_like_pg(text):
    t = (text or "").strip()
    low = t.lower()
    if low.startswith(("postgres://", "postgresql://", "pg:")):
        return True
    if any(k in low for k in _LIBPQ_KEYS) and "://" not in low:
        return True
    return t in saved_connections()


def to_libpq(text):
    """postgresql:// URI or PG: prefix -> libpq key=value string (QgsDataSourceUri syntax)."""
    t = text.strip()
    if t.lower().startswith("pg:"):
        return t[3:].strip()
    if t.lower().startswith(("postgres://", "postgresql://")):
        p = urlsplit(t)
        parts = []
        if p.hostname:
            parts.append(f"host={p.hostname}")
        if p.port:
            parts.append(f"port={p.port}")
        db = unquote(p.path.lstrip("/"))
        if db:
            parts.append(f"dbname='{db}'")
        if p.username:
            parts.append(f"user='{unquote(p.username)}'")
        if p.password:
            parts.append(f"password='{unquote(p.password)}'")
        for k, v in parse_qsl(p.query):
            parts.append(f"{k}={v}")
        return " ".join(parts)
    return t


def safe_label(text):
    """The input without any password – used for history and on screen."""
    t = (text or "").strip()
    t = re.sub(r"(://[^:/@]+):[^@]*@", r"\1@", t)                       # URI user:pass@
    return re.sub(r"password\s*=\s*('[^']*'|\S+)", "password=***", t)   # key=value


# libpq messages -> what to do about them
_REASONS = (
    (r"no password supplied",
     "the server needs a password – add it to the address or use a saved connection / authentication configuration"),
    (r"password authentication failed", "wrong user name or password"),
    (r"connection refused", "nothing answers on this host and port – is the server running and listening there?"),
    (r"could not translate host name|name or service not known|nodename nor servname", "unknown host name"),
    (r"database \".*\" does not exist", "the database does not exist"),
    (r"role \".*\" does not exist", "the user does not exist on this server"),
    (r"no pg_hba\.conf entry",
     "the server does not accept connections from this computer (pg_hba.conf) – or it requires SSL (sslmode=require)"),
    (r"timeout expired|timed out", "the server did not answer in time"),
    (r"ssl", "SSL problem – check sslmode"),
    (r"local user with id .* does not exist", "no user name given"),
)


class _PostgisLog:
    """Collects what the PostgreSQL provider writes to the message log while connecting – its exception
    only says "Connection failed", the reason (from libpq) goes to the log."""

    def __enter__(self):
        self.messages = []
        self._slot = lambda msg, tag, _level: self.messages.append(msg) if tag == "PostGIS" else None
        QgsApplication.messageLog().messageReceived.connect(self._slot)
        return self

    def __exit__(self, *_exc):
        try:
            QgsApplication.messageLog().messageReceived.disconnect(self._slot)
        except (TypeError, RuntimeError):
            pass

    def reason(self, fallback):
        """'wrong user name or password (FATAL: password authentication failed for user "gis")'."""
        lines = [ln.strip() for m in self.messages for ln in str(m).splitlines()
                 if ln.strip() and not ln.strip().lower().startswith("connection to database failed")]
        raw = lines[0] if lines else ""
        raw = re.sub(r"^connection to server at .*?failed:\s*", "", raw)
        raw = re.sub(r"^(FATAL|ERROR):\s+", "", raw)
        text = safe_label(raw or fallback)
        for pattern, hint in _REASONS:
            if re.search(pattern, raw or fallback, re.I):
                return f"{tr(hint)} ({text})"
        return text


def credentials(links):
    """(data source without the password, password) for one table – the password goes to the QGIS
    credential cache instead of the layer source, so it is never written into the project file."""
    uri = QgsDataSourceUri(layer_uri(links))
    password = uri.password()
    if not password:
        return uri.uri(False), ""
    uri.setPassword("")
    QgsCredentials.instance().put(uri.connectionInfo(False), uri.username(), password)
    return uri.uri(False), password


def connect(text, authcfg=""):
    """-> (QgsAbstractDatabaseProviderConnection, label). Raises RuntimeError."""
    md = _metadata()
    if md is None:
        raise RuntimeError(tr("the PostgreSQL provider is not available in this QGIS"))
    name = (text or "").strip()
    saved = md.connections()
    if name in saved:
        return saved[name], name
    uri = QgsDataSourceUri(to_libpq(name))
    if authcfg and not uri.password():
        uri.setAuthConfigId(authcfg)
    try:
        conn = md.createConnection(uri.uri(False), {})
    except Exception as e:  # noqa: BLE001 - QgsProviderConnectionException
        raise RuntimeError(safe_label(str(e)))
    label = f"{uri.host() or uri.service() or 'localhost'}/{uri.database()}"
    return conn, label


def _geom_names(table):
    out = []
    for gct in table.geometryColumnTypes():
        if QgsWkbTypes.geometryType(gct.wkbType) in _NO_GEOMETRY \
                and not table.geometryColumn():
            continue
        name = QgsWkbTypes.displayString(gct.wkbType)
        crs = gct.crs.authid() if gct.crs.isValid() else ""
        out.append(f"{name} {crs}".strip())
    return out


def list_tables(text, authcfg=""):
    """Connect and list tables. Runs fine in a worker thread. Raises RuntimeError."""
    conn, label = connect(text, authcfg)
    T = QgsAbstractDatabaseProviderConnection.TableFlag
    with _PostgisLog() as log:
        try:
            tables = conn.tables("")
        except Exception as e:  # noqa: BLE001 - QgsProviderConnectionException
            raise RuntimeError(log.reason(str(e)))
    res = ServiceResult(PG, title=label, url=safe_label(text), capabilities_url=safe_label(text))
    base_uri = conn.uri()
    for t in tables:
        schema, name = t.schema(), t.tableName()
        if schema in SYSTEM_SCHEMAS or (schema == "public" and name in POSTGIS_TABLES):
            continue
        flags = t.flags()
        raster = bool(flags & T.Raster)
        view = bool(flags & (T.View | T.MaterializedView))
        geom_col = t.geometryColumn()
        kind = "raster" if raster else ("vector" if geom_col else "table")
        gtypes = list(t.geometryColumnTypes())
        wkb = gtypes[0].wkbType if gtypes and geom_col else None
        srid = gtypes[0].crs.postgisSrid() if gtypes and geom_col and gtypes[0].crs.isValid() else 0
        pk = list(t.primaryKeyColumns())
        if view or len(pk) > 1 and geom_col in pk:
            # QGIS lists every column of a view as "primary key" – pick one sensible column
            pk = [c for c in KEY_CANDIDATES if c in pk][:1] or pk[:1]
        geoms = _geom_names(t)
        res.layers.append(LayerInfo(
            name=f"{schema}.{name}", title=name, abstract=t.comment() or "",
            crs=[g.split()[-1] for g in geoms if " " in g],
            links={"conn": base_uri, "schema": schema, "table": name, "geom": geom_col if not raster else "",
                   "key": ",".join(pk), "wkb": int(wkb) if wkb is not None else None, "srid": srid,
                   "provider": "postgresraster" if raster else "postgres", "kind": kind},
            meta={"schema": schema, "geometry": ", ".join(geoms) or tr("no geometry"),
                  "column": geom_col, "pk": ", ".join(pk), "view": view}))
    res.layers.sort(key=lambda lnk: (lnk.links["kind"] == "table", lnk.name.lower()))
    res.info = service_info.basic(res) + [s for s in (_server_info(conn),) if s.items]
    return res


def _query(conn, sql):
    """Rows of a small informative query, [] when it fails (e.g. no PostGIS, no permission)."""
    try:
        return conn.executeSql(sql)
    except Exception as e:  # noqa: BLE001 - QgsProviderConnectionException
        QgsMessageLog.logMessage(f"{sql}: {safe_label(str(e))}", "Power OGC", Qgis.MessageLevel.Info)
        return []


def _server_info(conn):
    """Server and PostGIS versions, encryption, read-only state (every query may fail independently)."""
    sec = service_info.Section(tr("Database server"), side=True)
    flags = {True: service_info.YES, False: service_info.NO}
    for label, sql, yes_no in (
            ("PostgreSQL", "SHOW server_version", False),
            ("PostGIS", "SELECT postgis_lib_version()", False),
            (tr("User"), "SELECT current_user", False),
            (tr("Encoding"), "SHOW server_encoding", False),
            (tr("Encrypted connection (SSL)"), "SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()", True),
            (tr("Database open for writing"), "SELECT NOT pg_is_in_recovery()", True)):
        rows = _query(conn, sql)
        if rows and rows[0]:
            v = rows[0][0]
            if yes_no:
                sec.add(label, "", flags[str(v).lower() in ("true", "t", "1")])
            else:
                sec.add(label, v)
    return sec


def layer_uri(links):
    """Full QGIS data source URI for one table (geometry column, type, SRID and key set)."""
    from qgis.core import Qgis
    uri = QgsDataSourceUri(links["conn"])
    uri.setDataSource(links["schema"], links["table"], links["geom"] or None, "", links["key"])
    if links.get("wkb") is not None:
        enum = getattr(Qgis, "WkbType", None) or QgsWkbTypes.Type   # QGIS 3.30+ / older
        uri.setWkbType(enum(links["wkb"]))
    if links.get("srid"):
        uri.setSrid(str(links["srid"]))
    return uri.uri(False)
