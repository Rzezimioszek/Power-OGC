# -*- coding: utf-8 -*-
"""Safe XML parsing for documents fetched from the network (same approach as Power EZiUDP).

defusedxml is used when available. Otherwise documents declaring entities (<!ENTITY ...>)
are rejected, which blocks "billion laughs" and XXE attacks. A plain <!DOCTYPE> without
entities is allowed (WMS 1.1.1 uses it); expat never fetches external DTDs.
"""
import re
import xml.etree.ElementTree as _ET  # nosec B405 - parsing only through fromstring() below

try:  # pragma: no cover - depends on the QGIS Python environment
    from defusedxml import ElementTree as _DEFUSED
    from defusedxml import DefusedXmlException as _DefusedError
except ImportError:  # pragma: no cover
    _DEFUSED = None
    _DefusedError = None

ParseError = _ET.ParseError
_ENTITY_DECL = re.compile(rb"<!ENTITY", re.IGNORECASE)


def fromstring(data):
    """ElementTree.fromstring with entity protection. Raises ParseError."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    if _DEFUSED is not None:
        try:
            return _DEFUSED.fromstring(data)
        except _DefusedError as e:
            raise ParseError(f"XML rejected for security reasons: {e}")
    if _ENTITY_DECL.search(data):
        raise ParseError("XML declares entities – rejected for security reasons")
    return _ET.fromstring(data)  # nosec B314 - entities blocked above
