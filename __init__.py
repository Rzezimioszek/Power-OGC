# -*- coding: utf-8 -*-
"""Power OGC – QGIS plugin entry point."""


def classFactory(iface):  # pylint: disable=invalid-name
    from qgis.core import QgsApplication
    from .i18n import set_language
    set_language(QgsApplication.locale())   # Polish for "pl*", English otherwise
    from .power_ogc import PowerOGC
    return PowerOGC(iface)
