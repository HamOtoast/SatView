# SatView

**Find the most recent real satellite image of any place on Earth, and look at it on a map.**

### 👉 Get the app

| Windows 10/11 | Mac (M1 or newer) | Linux |
|---|---|---|
| [**SatView-Windows.exe**](https://github.com/HamOtoast/SatView/releases/latest/download/SatView-Windows.exe) | [**SatView-macOS.zip**](https://github.com/HamOtoast/SatView/releases/latest/download/SatView-macOS.zip) | [**SatView-Linux.tar.gz**](https://github.com/HamOtoast/SatView/releases/latest/download/SatView-Linux.tar.gz) |
| Double-click it. If SmartScreen warns: **More info → Run anyway** | Unzip, drag to Applications, first time **right-click → Open** | `tar xzf SatView-Linux.tar.gz && ./SatView` |

The apps aren't code-signed (that costs money), so your computer asks once. Or run it from
source anywhere: `pip install pywebview && python satview_app.py`.
Prefer no install? The same viewer is on the web at **https://hamotoast.github.io/SatView/**.

Search a place (or click anywhere on the map), and SatView asks every
free, public satellite catalog what flew over that spot, newest first. Click a result to
put that image on the map, Google-Maps style. **Live sky** shows the newest weather-satellite
picture of wherever you're looking, refreshed every 10–15 minutes.

![SatView viewer](docs/screenshot.png)

---

## What it searches

From a deep search of publicly accessible satellite imagery, these are the sources
anyone can use without an account or API key:

| Kind | Satellites | Sharpness | How fresh | Source |
|---|---|---|---|---|
| **Live** (geostationary) | GOES-East, GOES-West | ~1 km | every 10 min | NOAA via [NASA GIBS](https://earthdata.nasa.gov/gibs) |
| | Meteosat-12 (MTG), Meteosat IODC | 1–3 km | every 10–15 min | [EUMETSAT](https://view.eumetsat.int) |
| | Himawari-9 | 1–2 km | every 10 min | JMA via NASA GIBS |
| **Daily** (polar orbit) | VIIRS NOAA-20, NOAA-21; MODIS Aqua | 250–375 m | once a day, online ~3–5 h after the pass | NASA GIBS / CMR |
| | Sentinel-3A/B OLCI | 300 m | daily, near real time | [Copernicus Data Space](https://dataspace.copernicus.eu) |
| **Detailed** | Sentinel-2A/B/C | 10 m | every 2–5 days | Earth Search, Planetary Computer, Copernicus |
| | Landsat 8/9, HLS | 30 m | every 8 days (2–3 with HLS) | Earth Search, Planetary Computer, USGS, NASA |
| **Radar** (sees through clouds & at night) | Sentinel-1C/D | 10 m | every 6–12 days | Earth Search, Planetary Computer, Copernicus |
| **Very high-res, free** (selected places) | Maxar WorldView / GeoEye | 0.3–0.5 m | disaster events | [Maxar Open Data](https://www.maxar.com/open-data) |
| | Umbra, Capella, ICEYE radar | 0.25–1 m | selected sites | AWS Open Data |

Also listed but **not free to view**: Copernicus Contributing Missions (e.g. Pléiades,
2 m). Their catalog entries are public, the pixels are licensed.

**Not included, because they need paid accounts:** Maxar/Vantor, Planet (PlanetScope,
SkySat), Airbus Pléiades Neo, BlackSky and similar commercial tasking. That's where
same-day sub-metre images of ordinary places come from; nothing free offers that.

MODIS Terra and VIIRS Suomi-NPP are still searched, but both stopped delivering in late 2026.

## What "most recent" really means

* The **newest image of anything** is almost always a live weather satellite from the last
  10–60 minutes. It shows clouds, smoke, snow and storms, not buildings (1–2 km pixels).
* The **newest detailed image** (10–30 m: fields, roads, big buildings) is usually 1–5 days old,
  and in cloudy places the newest *clear* one can be weeks old. Radar sees through clouds.
* **Sub-metre** images (cars, houses) are only free where Maxar/Umbra/Capella/ICEYE chose to
  release them, mostly disasters and showcase sites.
* The base map under everything (Esri World Imagery) is a sharp but **old** archive mosaic, not live.

---

## Command-line version

The same search, in a terminal, with downloads and an HTML report:

```bash
git clone https://github.com/HamOtoast/SatView
cd SatView
pip install -r requirements.txt
python satview.py "Grand Canyon"
python satview.py --web                      # open the map viewer locally
python satview.py "Grand Canyon" --web       # …already zoomed to a place
python satview.py "48.8584, 2.2945" --days 30 --max-cloud 20
python satview.py "Mount Fuji" --sharp-only --no-download
python satview.py "Nairobi" --json > nairobi.json
```

Output goes to `satview_<place>/`: `index.html` (open in a browser), `results.json` and images.
With `rasterio` installed, Sentinel-2 results are saved as a full-resolution **10 m chip**
(5 × 5 km) around your point.

`--sources` picks catalogs: `live, earth-search, planetary-computer, nasa, nasa-nrt, copernicus, usgs, open-data`.

## Troubleshooting

**"Couldn't find a place called …"**: the place name lookup (OpenStreetMap) didn't recognise it.
Add the region (`"Springfield, Illinois"`), or use coordinates: right-click any spot in
Google Maps, click the numbers to copy them, then `python satview.py "37.8199, -122.4783"`.

**`python: can't open file 'satview.py'`**: you're not in the project folder. Run `cd SatView` first
(after `git clone`), or [download the ZIP](https://github.com/HamOtoast/SatView/archive/refs/heads/main.zip),
unzip it, and open a terminal in that folder.

**`ModuleNotFoundError: No module named 'requests'`**: run `pip install -r requirements.txt`
(on some systems `pip3` / `python3`).

**Nothing found / one catalog failed**: catalogs are occasionally down; the rest still answer.
Try a bigger `--days`, or a spot on land (most detailed satellites skip open ocean).

## Project layout

```
docs/                        the web viewer (served by GitHub Pages, no build step)
  index.html  app.js  style.css
  data/open_data_index.json  index of free commercial imagery (refreshed weekly by a GitHub Action)
  vendor/leaflet/            Leaflet 1.9.4 map library (BSD-2)
satview_app.py               desktop app (native window around docs/)
satview.py                   command-line version
tools/build_open_data_index.py   crawls Maxar/Umbra/Capella/ICEYE open data catalogs
assets/                      app icon
.github/workflows/build-apps.yml builds the Windows / macOS / Linux apps on each v* tag
```

## Credits & licences

Imagery stays under its providers' terms: Copernicus Sentinel data (free, attribution),
NASA/NOAA (public domain), EUMETSAT (free for non-commercial display, attribution), JMA Himawari via NASA,
Maxar Open Data and ICEYE (CC BY-NC 4.0), Umbra and Capella (CC BY 4.0). Base maps: Esri World Imagery,
EOX Sentinel-2 cloudless (CC BY-NC-SA 4.0). Place search: © OpenStreetMap contributors (Nominatim).
Map library: [Leaflet](https://leafletjs.com).
