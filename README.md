# Power OGC

One QGIS toolbar for OGC web services and other online sources. Paste an address,
Power OGC recognises what is behind it and lets you add the layers with one click.

![icon](icon.png)

## Supported sources

| Source | How it is added |
|---|---|
| WMS 1.1.1 / 1.3.0 | raster layer (QGIS WMS provider) |
| WMTS 1.0 (KVP and RESTful) | raster layer (QGIS WMS/WMTS provider) |
| WCS 1.0 / 1.1 / 2.0 | raster layer (GDAL WCS driver, QGIS WCS provider as fallback) |
| WFS 1.0 / 1.1 / 2.0 | vector layer (QGIS WFS provider) |
| OGC API Features / Tiles / Maps / Coverages | vector, vector tiles, raster, downloaded raster |
| XYZ tiles `…/{z}/{x}/{y}.png` | raster layer |
| Vector tiles – template, TileJSON, style.json, ArcGIS VectorTileServer | vector tile layer with style |
| INSPIRE ATOM | file browser: download and add to the map |
| CSW 2.0.2 | catalogue search; open the listed services in Power OGC |
| PostgreSQL / PostGIS | saved QGIS connection or `postgresql://…` – list of tables and views |

## Usage

1. Choose the mode (**Auto** recognises the source) and paste the address into the toolbar.
2. Press **Load**. In Auto mode all services are probed in parallel; services that do
   not answer are collected in one *Unavailable* pill.
3. Add a layer with its chip on the card, the **Add** button in the details panel, or select
   several cards (Ctrl/Shift + click) and use the selection bar.
4. **Service** tab: what the whole service supports, read from GetCapabilities or the OGC API
   documents – paging, filters, sorting, GetFeatureInfo, formats, limits, operations, provider.
   It also checks browser access (CORS) – useful for web maps, irrelevant for QGIS itself.
5. **Connections** tab: connections saved in QGIS – double-click to load, edit or delete. *Save in QGIS…* on the
   Service tab adds the loaded service to them (passwords are never saved).
6. **Settings** tab: authentication, probe timeout, WFS/OGC API paging, page size,
   feature limit, axis orientation, map extent only, ATOM folder, CSW page size.

All requests go through the QGIS network manager, so QGIS proxy, SSL and authentication
settings apply. Layers are created in the background; details are written to the
*Log Messages* panel, tab **Power OGC**.

## Requirements

QGIS 3.28 or newer (tested on 3.28, 3.34, 3.40, 3.44 and 4.4). No external Python packages.

## License

GNU General Public License v3 – see [LICENSE](LICENSE).

---

**[PL]** Wtyczka QGIS: jeden pasek narzędzi dla usług OGC (WMS, WMTS, WCS, WFS, OGC API),
kafli XYZ i wektorowych, ATOM, CSW i PostgreSQL. Wklej adres – wtyczka rozpozna źródło,
pokaże karty z warstwami i pozwoli dodać je jednym kliknięciem. Interfejs po polsku i angielsku.
