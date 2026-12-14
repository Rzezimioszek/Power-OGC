# -*- coding: utf-8 -*-
"""All plugin settings in one place (QgsSettings, prefix PowerOGC/)."""

from qgis.core import QgsSettings

PREFIX = "PowerOGC/"

# key: (default, type)
DEFAULTS = {
    "authcfg": ("", str),
    "timeout": (10, int),
    "ignore_getmap_url": (False, bool),
    # WFS / OGC API Features
    "wfs_paging": ("default", str),     # default (as in GetCapabilities) | on | off
    "wfs_page_size": (0, int),          # 0 = server / QGIS default
    "wfs_max_features": (0, int),       # 0 = no limit
    "bbox_only": (True, bool),          # only the current map extent (WFS, OAPIF, OAPIC)
    # axis order (WMS 1.3, WFS 1.1+/2.0, WCS)
    "invert_axis": (False, bool),
    "ignore_axis": (False, bool),
    # ATOM / CSW
    "atom_dir": ("", str),              # empty = ask every time
    "csw_max_records": (30, int),
    "csw_services_only": (True, bool),
    # UI
    "mode_key": ("", str),
    "history": ([], list),
    "splitter": (None, None),
}


_override = {}      # settings of the QGIS connection loaded now (this session only, never written)


def use(values):
    """Temporarily replace some settings; use({}) goes back to the saved ones."""
    _override.clear()
    _override.update({k: v for k, v in values.items() if k in DEFAULTS})


def get(key):
    if key in _override:
        return _override[key]
    default, typ = DEFAULTS[key]
    s = QgsSettings()
    if typ is None:
        return s.value(PREFIX + key, default)
    return s.value(PREFIX + key, default, type=typ)


def set(key, value):  # noqa: A001 - module-level API mirrors QgsSettings
    _override.pop(key, None)      # what the user has just changed wins over the connection
    QgsSettings().setValue(PREFIX + key, value)


def layer_options():
    """Options passed to the layer builders (read once per 'add' action)."""
    return {k: get(k) for k in ("bbox_only", "ignore_getmap_url", "wfs_paging", "wfs_page_size",
                                "wfs_max_features", "invert_axis", "ignore_axis")}
