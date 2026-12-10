# SatView

Finds the **most recent real satellite image of any place on Earth** by searching
several free public catalogs at once, ranking every scene that covers the point by
capture time, and saving previews plus an HTML report.

```
python satview.py "Grand Canyon"

★ Highlights
  Newest image of any kind:
     Sentinel-1D (10 m) — 2026-12-10 13:26 UTC, 7.6 h ago
  Newest detailed optical (≤30 m, ≤30% cloud):
     Sentinel-2A (10 m, 0% cloud) — 2026-12-09 18:24 UTC, 26.6 h ago
  ...
```

## Install & run

```bash
pip install -r requirements.txt     # requests; rasterio and pillow are optional extras
python satview.py "Eiffel Tower"
python satview.py 40.6892,-74.0445 --days 30 --max-cloud 20
python satview.py "Mount Fuji" --sharp-only --no-download
python satview.py "Nairobi" --json > nairobi.json
```

No accounts or API keys are needed. Output goes to `satview_<place>/`: `index.html`
(open it in a browser), `results.json`, and the images.

## What it searches

| Catalog | Satellites | Resolution | Typical delay |
|---|---|---|---|
| Element84 Earth Search (AWS) | Sentinel-2 A/B/C, Landsat 8/9, Sentinel-1 radar | 10–30 m | hours–1 day |
| Microsoft Planetary Computer | same missions (second, independent index) | 10–30 m | hours–1 day |
| NASA CMR | HLS, MODIS Terra/Aqua, VIIRS SNPP/NOAA-20/NOAA-21 | 30–375 m | 1–3 days |
| NASA GIBS (near real time) | MODIS / VIIRS today and yesterday | 250–375 m | ~3–5 hours |

### The four highlights

* **Newest image of any kind:** usually a MODIS/VIIRS pass from a few hours ago.
  It shows clouds and weather at 250–375 m, not buildings.
* **Newest detailed image (≤30 m):** Sentinel-2, Landsat or Sentinel-1.
* **Newest detailed optical, mostly cloud-free:** the one you probably want to *look at*.
  Cloud % is for the whole scene, so the exact spot can still be cloudy (or clear).
* **Newest radar:** Sentinel-1 sees through clouds and at night, but radar images look
  grey and grainy, not like photos.

With `rasterio` installed, Sentinel-2 picks are saved as a full-resolution **10 m
true-colour chip** (5 × 5 km) centred on your point. Without it you get the
catalog's scene thumbnail.

## Limits

* Free satellites revisit every 2–5 days at 10 m, so "most recent detailed" is often a
  day or more old, and cloudy places can go weeks without a clear view.
* Sub-metre imagery (Maxar, Planet SkySat, Airbus) is commercial and needs paid
  accounts. It isn't searched here.
* MODIS/VIIRS times are estimates from each satellite's fixed overpass time, marked `~`.
* MODIS Terra and Aqua are near end of life. If they stop delivering, the VIIRS satellites
  still cover the same need.
* Place names are looked up with OpenStreetMap Nominatim. Please keep usage light
  (about one lookup per second), or pass `lat,lon` directly.
