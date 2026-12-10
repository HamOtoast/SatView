#!/usr/bin/env python3
"""
satview - find the most recent real satellite image of any place on Earth.

It searches every free, public satellite catalog it knows about at once:

  * Geostationary (live)              GOES-East/West, Himawari-9, Meteosat MTG/IODC: every 10-15 min, 1-3 km
  * NASA GIBS (near real time)        MODIS/VIIRS from the last few hours
  * NASA CMR                          HLS (30 m), MODIS Aqua/Terra (250 m), VIIRS NOAA-20/21, Suomi-NPP (375 m)
  * Element84 Earth Search (AWS)      Sentinel-2 (10 m), Landsat 8/9 (30 m), Sentinel-1 radar (10 m)
  * Microsoft Planetary Computer      Sentinel-2, Landsat, Sentinel-1 (a second, independent index)
  * Copernicus Data Space (ESA/EU)    Sentinel-2 L1C/L2A, Sentinel-1, Sentinel-3 OLCI (300 m, near real time)
  * USGS LandsatLook                  Landsat 8/9 straight from USGS
  * Free commercial open data         Maxar (0.3-0.5 m), Umbra, Capella, ICEYE radar (0.25-1 m), selected places

The same searches power the map viewer: python satview.py --web

and ranks every scene that covers your point by capture time. It then
downloads a preview of the winners and writes a small HTML report.

Usage:
    python satview.py --web                 # open the Google-Maps-style viewer
    python satview.py "Eiffel Tower"
    python satview.py 40.6892,-74.0445 --days 30 --max-cloud 20
    python satview.py "Mount Fuji" --sharp-only --out fuji

No API keys needed. `requests` is required; `rasterio` is optional (lets it cut a
full-resolution 10 m true-colour chip out of the newest Sentinel-2 scene).
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import html
import json
import math
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from typing import Callable, Optional

import requests

USER_AGENT = "satview/1.0 (open-source satellite image finder)"
TIMEOUT = 45

session = requests.Session()
session.headers["User-Agent"] = USER_AGENT


# --------------------------------------------------------------------------- data


@dataclass
class Scene:
    source: str            # catalog that returned it
    mission: str           # human-friendly satellite/product name
    sensor: str            # "optical" or "radar"
    resolution_m: float    # nominal ground resolution
    datetime: dt.datetime  # capture time (UTC)
    scene_id: str
    cloud_cover: Optional[float] = None
    preview_url: Optional[str] = None   # small image anyone can download
    page_url: Optional[str] = None      # catalog page / metadata
    visual_cog: Optional[str] = None    # full-res true-colour GeoTIFF (for chips)
    extra: dict = field(default_factory=dict)

    def age(self, now: dt.datetime) -> dt.timedelta:
        return now - self.datetime

    def to_json(self) -> dict:
        d = asdict(self)
        d["datetime"] = self.datetime.isoformat()
        return d


def parse_time(s: str) -> dt.datetime:
    s = s.strip().replace("Z", "+00:00")
    # trim sub-microsecond precision some catalogs emit
    s = re.sub(r"(\.\d{6})\d+", r"\1", s)
    t = dt.datetime.fromisoformat(s)
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return t.astimezone(dt.timezone.utc)


def human_age(td: dt.timedelta) -> str:
    secs = td.total_seconds()
    if secs < 0:
        return "just now"
    if secs < 3600:
        return f"{int(secs // 60)} min ago"
    if secs < 86400 * 2:
        return f"{secs / 3600:.1f} h ago"
    return f"{secs / 86400:.1f} days ago"


# --------------------------------------------------------------------------- location


def resolve_location(text: str) -> tuple[float, float, str]:
    """'lat,lon' or a place name -> (lat, lon, label)."""
    m = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)\s*", text)
    if m:
        lat, lon = float(m.group(1)), float(m.group(2))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise SystemExit(f"Coordinates out of range: {lat}, {lon}")
        return lat, lon, "Coordinates"

    try:
        r = session.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": text, "format": "json", "limit": 1, "accept-language": "en"},
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        hits = r.json()
    except requests.RequestException as e:
        raise SystemExit(
            f"Couldn't reach the place-name service (OpenStreetMap Nominatim): {e}\n"
            "Check your internet connection, or give coordinates instead, e.g.\n"
            '    python satview.py "48.8584, 2.2945"')
    if not hits:
        raise SystemExit(
            f"Couldn't find a place called {text!r}.\n"
            "Try a fuller name (\"Springfield, Illinois\"), check the spelling, or use coordinates:\n"
            '    python satview.py "48.8584, 2.2945"   (right-click a spot in Google Maps to copy them)')
    h = hits[0]
    return float(h["lat"]), float(h["lon"]), h.get("display_name", text)


# --------------------------------------------------------------------------- STAC catalogs

STAC_COLLECTIONS = {
    # collection id: (mission label, sensor, resolution m)
    "sentinel-2-l2a": ("Sentinel-2", "optical", 10),
    "landsat-c2-l2": ("Landsat 8/9", "optical", 30),
    "sentinel-1-grd": ("Sentinel-1 SAR", "radar", 10),
}


def stac_search(api: str, collection: str, lat: float, lon: float,
                start: dt.datetime, end: dt.datetime, limit: int = 10) -> list[dict]:
    body = {
        "collections": [collection],
        "intersects": {"type": "Point", "coordinates": [lon, lat]},
        "datetime": f"{start:%Y-%m-%dT%H:%M:%SZ}/{end:%Y-%m-%dT%H:%M:%SZ}",
        "sortby": [{"field": "properties.datetime", "direction": "desc"}],
        "limit": limit,
    }
    r = session.post(f"{api}/search", json=body, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json().get("features", [])


def _asset_href(item: dict, *keys: str) -> Optional[str]:
    for k in keys:
        a = item.get("assets", {}).get(k)
        if a and str(a.get("href", "")).startswith("http"):
            return a["href"]
    return None


def _self_link(item: dict) -> Optional[str]:
    for l in item.get("links", []):
        if l.get("rel") == "self":
            return l.get("href")
    return None


def _mission_name(item: dict, default: str) -> str:
    plat = item.get("properties", {}).get("platform")
    if not plat:
        return default
    plat = str(plat).replace("_", "-").lower()
    m = re.fullmatch(r"sentinel-(\d)([a-z])", plat)
    if m:
        return f"Sentinel-{m.group(1)}{m.group(2).upper()}"
    m = re.fullmatch(r"landsat-(\d+)", plat)
    if m:
        return f"Landsat {m.group(1)}"
    return plat


def earth_search(lat, lon, start, end) -> list[Scene]:
    api = "https://earth-search.aws.element84.com/v1"
    out = []
    for coll, (label, sensor, res) in STAC_COLLECTIONS.items():
        for it in stac_search(api, coll, lat, lon, start, end):
            p = it.get("properties", {})
            out.append(Scene(
                source="Earth Search",
                mission=_mission_name(it, label),
                sensor=sensor,
                resolution_m=res,
                datetime=parse_time(p["datetime"]),
                scene_id=it["id"],
                cloud_cover=p.get("eo:cloud_cover"),
                preview_url=_asset_href(it, "thumbnail"),
                page_url=_self_link(it),
                visual_cog=_asset_href(it, "visual") if coll == "sentinel-2-l2a" else None,
            ))
    return out


def planetary_computer(lat, lon, start, end) -> list[Scene]:
    api = "https://planetarycomputer.microsoft.com/api/stac/v1"
    out = []
    for coll, (label, sensor, res) in STAC_COLLECTIONS.items():
        for it in stac_search(api, coll, lat, lon, start, end):
            p = it.get("properties", {})
            out.append(Scene(
                source="Planetary Computer",
                mission=_mission_name(it, label),
                sensor=sensor,
                resolution_m=res,
                datetime=parse_time(p["datetime"]),
                scene_id=it["id"],
                cloud_cover=p.get("eo:cloud_cover"),
                # rendered_preview is a public PNG; no token needed
                preview_url=_asset_href(it, "rendered_preview"),
                page_url=f"https://planetarycomputer.microsoft.com/api/stac/v1/collections/{coll}/items/{it['id']}",
                visual_cog=None,
                extra={"pc_collection": coll},
            ))
    return out


# --------------------------------------------------------------------------- NASA CMR

# short_name: (mission label, resolution m, GIBS true-colour layer or None)
CMR_PRODUCTS = {
    "HLSS30":  ("HLS (Sentinel-2)", 30, None),
    "HLSL30":  ("HLS (Landsat)", 30, None),
    "MOD09GA": ("MODIS Terra", 250, "MODIS_Terra_CorrectedReflectance_TrueColor"),
    "MYD09GA": ("MODIS Aqua", 250, "MODIS_Aqua_CorrectedReflectance_TrueColor"),
    "VNP09GA": ("VIIRS Suomi-NPP", 375, "VIIRS_SNPP_CorrectedReflectance_TrueColor"),
    "VJ109GA": ("VIIRS NOAA-20", 375, "VIIRS_NOAA20_CorrectedReflectance_TrueColor"),
    "VJ209GA": ("VIIRS NOAA-21", 375, "VIIRS_NOAA21_CorrectedReflectance_TrueColor"),
}

# Daily sensors cross the equator at a fixed local solar time (daytime pass).
OVERPASS_LOCAL_HOUR = {
    "MODIS Terra": 10.5, "MODIS Aqua": 13.5,
    "VIIRS Suomi-NPP": 13.5, "VIIRS NOAA-20": 13.5, "VIIRS NOAA-21": 13.5,
}


def approx_overpass(mission: str, day: dt.date, lon: float) -> dt.datetime:
    """Daily products are stamped at midnight; estimate when the satellite actually flew over."""
    utc_hour = (OVERPASS_LOCAL_HOUR.get(mission, 12) - lon / 15.0) % 24
    t = dt.datetime.combine(day, dt.time(0), dt.timezone.utc) + dt.timedelta(hours=utc_hour)
    return min(t, dt.datetime.now(dt.timezone.utc))


def gibs_snapshot_url(layer: str, day: dt.date, lat: float, lon: float,
                      half_deg: float = 1.0, size: int = 768) -> str:
    """NASA GIBS WMS true-colour image of a box around the point for that day."""
    s, n = max(-90, lat - half_deg), min(90, lat + half_deg)
    w, e = max(-180, lon - half_deg), min(180, lon + half_deg)
    # EPSG:4326 in WMS 1.3.0 uses lat,lon axis order
    params = (
        "SERVICE=WMS&REQUEST=GetMap&VERSION=1.3.0&FORMAT=image/jpeg&CRS=EPSG:4326"
        f"&LAYERS={layer}&STYLES=&TIME={day.isoformat()}"
        f"&BBOX={s},{w},{n},{e}&WIDTH={size}&HEIGHT={size}"
    )
    return "https://gibs.earthdata.nasa.gov/wms/epsg4326/best/wms.cgi?" + params


def nasa_cmr(lat, lon, start, end) -> list[Scene]:
    out = []
    for short, (label, res, gibs_layer) in CMR_PRODUCTS.items():
        r = session.get(
            "https://cmr.earthdata.nasa.gov/search/granules.json",
            params={
                "short_name": short,
                "point": f"{lon},{lat}",
                "temporal": f"{start:%Y-%m-%dT%H:%M:%SZ},{end:%Y-%m-%dT%H:%M:%SZ}",
                "sort_key": "-start_date",
                "page_size": 5,
            },
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        for g in r.json().get("feed", {}).get("entry", []):
            t = parse_time(g["time_start"])
            if short in ("MOD09GA", "MYD09GA", "VNP09GA", "VJ109GA", "VJ209GA"):
                t = approx_overpass(label, t.date(), lon)
            browse = None
            for l in g.get("links", []):
                if l.get("rel", "").endswith("/browse#") and str(l.get("href", "")).startswith("http"):
                    browse = l["href"]
                    break
            if gibs_layer:
                # MODIS/VIIRS daily tiles are huge; GIBS gives a nice crop of that day
                browse = gibs_snapshot_url(gibs_layer, t.date(), lat, lon)
            cc = g.get("cloud_cover")
            out.append(Scene(
                source="NASA CMR",
                mission=label,
                sensor="optical",
                resolution_m=res,
                datetime=t,
                scene_id=g.get("producer_granule_id") or g.get("title") or g.get("id"),
                cloud_cover=float(cc) if cc not in (None, "") else None,
                preview_url=browse,
                page_url=f"https://cmr.earthdata.nasa.gov/search/concepts/{g.get('id')}.html",
                extra={"approx_time": True} if gibs_layer else {},
            ))
    return out


def gibs_has_data(layer: str, day: dt.date, lat: float, lon: float) -> bool:
    """Ask NASA GIBS for a tiny transparent PNG at the point; any opaque pixel = imagery exists."""
    from io import BytesIO
    from PIL import Image  # optional dependency (pillow)
    d = 0.05
    r = session.get(
        "https://gibs.earthdata.nasa.gov/wms/epsg4326/best/wms.cgi",
        params={"SERVICE": "WMS", "REQUEST": "GetMap", "VERSION": "1.3.0", "FORMAT": "image/png",
                "TRANSPARENT": "TRUE", "CRS": "EPSG:4326", "LAYERS": layer, "STYLES": "",
                "TIME": day.isoformat(), "BBOX": f"{lat-d},{lon-d},{lat+d},{lon+d}",
                "WIDTH": 8, "HEIGHT": 8},
        timeout=TIMEOUT,
    )
    r.raise_for_status()
    if "image" not in r.headers.get("content-type", ""):
        return False
    im = Image.open(BytesIO(r.content)).convert("RGBA")
    alpha_max = im.getchannel("A").getextrema()[1]
    rgb_max = max(hi for _lo, hi in im.convert("RGB").getextrema())
    return alpha_max > 0 and rgb_max > 0


def nasa_gibs_nrt(lat, lon, start, end) -> list[Scene]:
    """Near-real-time MODIS/VIIRS: usually online 3-5 h after the pass, a day or two
    before the science products show up in CMR."""
    try:
        import PIL  # noqa: F401
    except ImportError:
        raise RuntimeError("install pillow to enable the near-real-time check")
    out = []
    today = end.date()
    jobs = [(label, layer, today - dt.timedelta(days=k))
            for label, _res, layer in CMR_PRODUCTS.values() if layer for k in (0, 1)]
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        found = list(ex.map(lambda j: (j, gibs_has_data(j[1], j[2], lat, lon)), jobs))
    for (label, layer, day), ok in found:
        if not ok:
            continue
        res = next(r for l, r, g in CMR_PRODUCTS.values() if l == label)
        out.append(Scene(
            source="NASA GIBS (near real time)",
            mission=label, sensor="optical", resolution_m=res,
            datetime=approx_overpass(label, day, lon),
            scene_id=f"{layer}_{day.isoformat()}",
            preview_url=gibs_snapshot_url(layer, day, lat, lon),
            page_url=f"https://worldview.earthdata.nasa.gov/?v={lon-1},{lat-1},{lon+1},{lat+1}"
                     f"&l={layer}&t={day.isoformat()}",
            extra={"approx_time": True},
        ))
    return out

# --------------------------------------------------------------------------- Copernicus, USGS

CDSE_COLLECTIONS = {
    # collection: (mission label, sensor, resolution m, look-back days)
    "sentinel-2-l1c": ("Sentinel-2", "optical", 10, None),
    "sentinel-2-l2a": ("Sentinel-2", "optical", 10, None),
    "sentinel-1-grd": ("Sentinel-1 SAR", "radar", 10, None),
    "sentinel-3-olci-1-efr-nrt": ("Sentinel-3 OLCI", "optical", 300, 5),
}


def copernicus(lat, lon, start, end) -> list[Scene]:
    """ESA/EU Copernicus Data Space: often lists new Sentinel scenes before the mirrors do."""
    api = "https://stac.dataspace.copernicus.eu/v1"
    out = []
    for coll, (label, sensor, res, days) in CDSE_COLLECTIONS.items():
        s0 = max(start, end - dt.timedelta(days=days)) if days else start
        for it in stac_search(api, coll, lat, lon, s0, end, limit=6):
            p = it.get("properties", {})
            out.append(Scene(
                source="Copernicus", mission=_mission_name(it, label), sensor=sensor,
                resolution_m=res, datetime=parse_time(p["datetime"]), scene_id=it["id"],
                cloud_cover=p.get("eo:cloud_cover"), preview_url=_asset_href(it, "thumbnail"),
                page_url=f"https://browser.dataspace.copernicus.eu/?lat={lat}&lng={lon}&zoom=11",
            ))
    return out


def usgs_landsat(lat, lon, start, end) -> list[Scene]:
    """Landsat straight from USGS (LandsatLook STAC)."""
    out = []
    for it in stac_search("https://landsatlook.usgs.gov/stac-server", "landsat-c2l2-sr", lat, lon, start, end, limit=6):
        p = it.get("properties", {})
        out.append(Scene(
            source="USGS", mission=_mission_name(it, "Landsat"), sensor="optical", resolution_m=30,
            datetime=parse_time(p["datetime"]), scene_id=it["id"], cloud_cover=p.get("eo:cloud_cover"),
            preview_url=_asset_href(it, "thumbnail", "reduced_resolution_browse"),
            page_url=f"https://landsatlook.usgs.gov/stac-server/collections/landsat-c2l2-sr/items/{it['id']}",
        ))
    return out


# --------------------------------------------------------------------------- live geostationary

# name: (sub-satellite longitude, resolution m, provider, layer, day-only)
GEOSTATIONARY = {
    "GOES-East": (-75.2, 1000, "gibs", "GOES-East_ABI_GeoColor", False),
    "GOES-West": (-137.0, 1000, "gibs", "GOES-West_ABI_GeoColor", False),
    "Meteosat-12 (MTG)": (0.0, 1000, "eumetsat", "mtg_fd:rgb_geocolour", False),
    "Meteosat (Indian Ocean)": (45.5, 3000, "eumetsat", "msg_iodc:rgb_natural", True),
    "Himawari-9": (140.7, 1000, "gibs", "Himawari_AHI_Band3_Red_Visible_1km", True),
}
HIMAWARI_NIGHT = "Himawari_AHI_Band13_Clean_Infrared"


def sun_elevation(lat: float, lon: float, t: dt.datetime) -> float:
    g = 2 * math.pi / 365 * (t.timetuple().tm_yday - 1 + t.hour / 24)
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
            + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    eqt = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                    - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    ha = math.radians((t.hour * 60 + t.minute + eqt + 4 * lon) / 4 - 180)
    el = math.asin(math.sin(math.radians(lat)) * math.sin(decl)
                   + math.cos(math.radians(lat)) * math.cos(decl) * math.cos(ha))
    return math.degrees(el)


def _geo_angle(lat, lon, sub_lon) -> float:
    c = math.cos(math.radians(lat)) * math.cos(math.radians(lon - sub_lon))
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def _gibs_latest(layer: str, tms: str) -> Optional[dt.datetime]:
    now = dt.datetime.now(dt.timezone.utc)
    a = (now - dt.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    b = (now + dt.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    r = session.get(f"https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/1.0.0/{layer}/default/{tms}/all/{a}--{b}.xml",
                    timeout=TIMEOUT)
    r.raise_for_status()
    m = re.search(r"<Domain>([^<]+)</Domain>", r.text)
    if not m:
        return None
    last = m.group(1).split(",")[-1].split("/")
    v = last[1] if len(last) >= 2 else last[0]
    return parse_time(v if "T" in v else v + "T00:00:00Z")


def _eumetsat_latest(layer: str) -> Optional[dt.datetime]:
    ws, name = layer.split(":")
    r = session.get(f"https://view.eumetsat.int/geoserver/{ws}/{name}/ows",
                    params={"service": "WMS", "request": "GetCapabilities", "version": "1.3.0"}, timeout=TIMEOUT)
    r.raise_for_status()
    m = re.search(r'<Dimension name="time"[^>]*default="([^"]+)"', r.text)
    return parse_time(m.group(1)) if m else None


def geostationary(lat, lon, start, end) -> list[Scene]:
    """Weather satellites parked over one longitude: a new full-disk picture every 10-15 minutes."""
    night = sun_elevation(lat, lon, end) < 3
    seen = {k: _geo_angle(lat, lon, v[0]) for k, v in GEOSTATIONARY.items()}
    out = []
    for name, (sub, res, kind, layer, day_only) in GEOSTATIONARY.items():
        if seen[name] > 72:
            continue
        if day_only and name != "Himawari-9" and (night or seen.get("Meteosat-12 (MTG)", 99) <= seen[name] + 10):
            continue
        if name == "Himawari-9" and night:
            layer, res = HIMAWARI_NIGHT, 2000
        if kind == "gibs":
            t = _gibs_latest(layer, "GoogleMapsCompatible_Level6" if layer == HIMAWARI_NIGHT else "GoogleMapsCompatible_Level7")
            iso = t.strftime("%Y-%m-%dT%H:%M:%SZ") if t else None
            preview = (f"https://gibs.earthdata.nasa.gov/wms/epsg4326/best/wms.cgi?SERVICE=WMS&REQUEST=GetMap"
                       f"&VERSION=1.3.0&FORMAT=image/png&CRS=EPSG:4326&LAYERS={layer}&STYLES=&TIME={iso}"
                       f"&BBOX={lat-6},{lon-6},{lat+6},{lon+6}&WIDTH=768&HEIGHT=768") if t else None
        else:
            t = _eumetsat_latest(layer)
            iso = t.strftime("%Y-%m-%dT%H:%M:%SZ") if t else None
            preview = (f"https://view.eumetsat.int/geoserver/ows?service=WMS&request=GetMap&version=1.3.0"
                       f"&layers={layer}&styles=&format=image/jpeg&crs=EPSG:4326&time={iso}"
                       f"&bbox={lat-6},{lon-6},{lat+6},{lon+6}&width=768&height=768") if t else None
        if t:
            out.append(Scene(source="Live geostationary", mission=name, sensor="optical", resolution_m=res,
                             datetime=t, scene_id=f"{layer}_{iso}", preview_url=preview, extra={"live": True}))
    return out


# --------------------------------------------------------------------------- free commercial open data

OPEN_INDEX_LOCAL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "docs", "data", "open_data_index.json")
OPEN_INDEX_URL = "https://hamotoast.github.io/SatView/data/open_data_index.json"


def open_data(lat, lon, start, end) -> list[Scene]:
    """Maxar / Umbra / Capella / ICEYE free imagery. Sparse (selected places), but sub-metre.
    Uses the index built by tools/build_open_data_index.py, so any age is included."""
    if os.path.exists(OPEN_INDEX_LOCAL):
        with open(OPEN_INDEX_LOCAL) as f:
            idx = json.load(f)
    else:
        r = session.get(OPEN_INDEX_URL, timeout=TIMEOUT * 2)
        r.raise_for_status()
        idx = r.json()
    out, pad = [], 0.003
    for provider, rows in idx["sources"].items():
        for r in rows:
            w, s_, e, n = r["b"]
            if not (w - pad <= lon <= e + pad and s_ - pad <= lat <= n + pad):
                continue
            out.append(Scene(
                source=f"{provider} Open Data", mission=f"{r['sat']} ({provider})" if provider == "Maxar" else str(r["sat"]),
                sensor=r["s"], resolution_m=float(r["g"]) if isinstance(r["g"], (int, float)) else 1.0,
                datetime=parse_time(r["t"]), scene_id=r["id"], preview_url=r.get("th"),
                page_url="https://radiantearth.github.io/stac-browser/#/external/" + re.sub(r"^https?://", "", r["u"]),
                extra={"open_data": True, **({"event": r["ev"]} if r.get("ev") else {})},
            ))
    return out


SOURCES: dict[str, Callable] = {
    "live": geostationary,
    "earth-search": earth_search,
    "planetary-computer": planetary_computer,
    "nasa": nasa_cmr,
    "nasa-nrt": nasa_gibs_nrt,
    "copernicus": copernicus,
    "usgs": usgs_landsat,
    "open-data": open_data,
}


# --------------------------------------------------------------------------- search & rank


def search_all(lat, lon, days, sources) -> tuple[list[Scene], dict[str, str]]:
    end = dt.datetime.now(dt.timezone.utc)
    start = end - dt.timedelta(days=days)
    scenes, errors = [], {}
    with cf.ThreadPoolExecutor(max_workers=len(sources)) as ex:
        futs = {ex.submit(SOURCES[s], lat, lon, start, end): s for s in sources}
        for f in cf.as_completed(futs):
            name = futs[f]
            try:
                scenes.extend(f.result())
            except Exception as e:  # one dead catalog shouldn't kill the run
                errors[name] = f"{type(e).__name__}: {e}"
    return dedupe(scenes), errors


def dedupe(scenes: list[Scene]) -> list[Scene]:
    """The same Sentinel/Landsat scene often appears in both STAC catalogs."""
    order = {"Earth Search": 0, "NASA CMR": 1}
    out: list[Scene] = []
    for s in sorted(scenes, key=lambda s: order.get(s.source, 2)):
        tol = dt.timedelta(hours=12) if s.resolution_m >= 250 else dt.timedelta(minutes=15)
        dup = next((o for o in out if o.mission == s.mission and o.sensor == s.sensor
                    and abs(o.datetime - s.datetime) <= tol), None)
        if dup:
            if s.source not in dup.extra.setdefault("also_in", []) and s.source != dup.source:
                dup.extra["also_in"].append(s.source)
            if not dup.preview_url:
                dup.preview_url = s.preview_url
            continue
        out.append(s)
    return sorted(out, key=lambda s: s.datetime, reverse=True)


def pick_highlights(scenes: list[Scene], max_cloud: float) -> dict[str, Scene]:
    def first(pred):
        return next((s for s in scenes if pred(s)), None)

    def clear(s):
        return s.sensor == "radar" or s.cloud_cover is None or s.cloud_cover <= max_cloud

    picks = {
        "Newest image of any kind": first(lambda s: True),
        "Newest detailed image (≤30 m)": first(lambda s: s.resolution_m <= 30),
        "Newest detailed optical (≤30 m, ≤{:g}% cloud)".format(max_cloud):
            first(lambda s: s.resolution_m <= 30 and s.sensor == "optical" and clear(s)),
        "Newest radar (sees through clouds & night)": first(lambda s: s.sensor == "radar"),
        "Sharpest free image (< 2 m, selected places only)": first(lambda s: s.resolution_m < 2),
    }
    return {k: v for k, v in picks.items() if v}


# --------------------------------------------------------------------------- downloads


def safe_name(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s)[:120]


def download(url: str, path: str) -> Optional[str]:
    try:
        r = session.get(url, timeout=TIMEOUT * 2)
        r.raise_for_status()
        ctype = r.headers.get("content-type", "")
        if "xml" in ctype or "html" in ctype:  # WMS errors come back as XML
            return None
        ext = ".png" if "png" in ctype else ".jpg"
        path = os.path.splitext(path)[0] + ext
        with open(path, "wb") as f:
            f.write(r.content)
        return path
    except Exception:
        return None


def chip_from_cog(cog_url: str, lat: float, lon: float, path: str, half_m: float = 2500) -> Optional[str]:
    """Cut a full-resolution true-colour square around the point (needs rasterio)."""
    try:
        import rasterio
        from rasterio.warp import transform as warp_transform
        from rasterio.windows import from_bounds
    except ImportError:
        return None
    try:
        with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_PAM_ENABLED="NO", GDAL_HTTP_USERAGENT=USER_AGENT):
            with rasterio.open(cog_url) as src:
                xs, ys = warp_transform("EPSG:4326", src.crs, [lon], [lat])
                x, y = xs[0], ys[0]
                win = from_bounds(x - half_m, y - half_m, x + half_m, y + half_m, src.transform)
                data = src.read(window=win, boundless=True, fill_value=0)
                profile = src.profile.copy()
                profile.update(driver="PNG", width=data.shape[2], height=data.shape[1],
                               count=data.shape[0], dtype=data.dtype)
                for k in ("tiled", "blockxsize", "blockysize", "compress", "interleave", "nodata"):
                    profile.pop(k, None)
                out = os.path.splitext(path)[0] + ".png"
                with rasterio.open(out, "w", **profile) as dst:
                    dst.write(data)
                return out
    except Exception:
        return None


# --------------------------------------------------------------------------- report


def write_html(path, label, lat, lon, now, highlights, images, scenes, errors):
    def row(s: Scene):
        cc = "—" if s.cloud_cover is None else f"{s.cloud_cover:.0f}%"
        link = f'<a href="{html.escape(s.page_url)}">metadata</a>' if s.page_url else ""
        return (f"<tr><td>{s.datetime:%Y-%m-%d %H:%M} UTC</td><td>{human_age(s.age(now))}</td>"
                f"<td>{html.escape(s.mission)}</td><td>{s.sensor}</td><td>{s.resolution_m:g} m</td>"
                f"<td>{cc}</td><td>{html.escape(s.source)}</td><td>{link}</td></tr>")

    grouped: dict[int, tuple[list[str], Scene]] = {}
    for title, sc in highlights.items():
        grouped.setdefault(id(sc), ([], sc))[0].append(title)
    cards = []
    for titles, s in grouped.values():
        title = " · ".join(titles)
        img = images.get(s.scene_id)
        pic = (f'<img src="{html.escape(os.path.basename(img))}" alt="">' if img
               else '<div class="noimg">no preview available</div>')
        cc = "" if s.cloud_cover is None else f" · {s.cloud_cover:.0f}% cloud"
        cards.append(
            f'<figure>{pic}<figcaption><b>{html.escape(title)}</b><br>'
            f'{html.escape(s.mission)} · {s.resolution_m:g} m{cc}<br>'
            f'{s.datetime:%Y-%m-%d %H:%M} UTC ({human_age(s.age(now))})</figcaption></figure>')

    err = "".join(f"<li>{html.escape(k)}: {html.escape(v)}</li>" for k, v in errors.items())
    doc = f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>Latest imagery: {html.escape(label)}</title>
<style>
body{{font:15px/1.5 system-ui,sans-serif;max-width:1100px;margin:2rem auto;padding:0 1rem;color:#1b1f24}}
h1{{font-size:1.5rem;margin-bottom:.2rem}} .sub{{color:#57606a;margin-top:0}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:1rem}}
figure{{margin:0;border:1px solid #d0d7de;border-radius:8px;overflow:hidden}}
figure img,.noimg{{width:100%;aspect-ratio:1;object-fit:cover;display:block;background:#f6f8fa}}
.noimg{{display:flex;align-items:center;justify-content:center;color:#8c959f}}
figcaption{{padding:.6rem .8rem;font-size:.9rem}}
table{{border-collapse:collapse;width:100%;margin-top:1.5rem;font-size:.9rem}}
th,td{{text-align:left;padding:.35rem .5rem;border-bottom:1px solid #eaeef2}}
th{{background:#f6f8fa}}
</style></head><body>
<h1>Most recent satellite images</h1>
<p class="sub">{html.escape(label)} ({lat:.5f}, {lon:.5f}) · searched {now:%Y-%m-%d %H:%M} UTC ·
<a href="https://worldview.earthdata.nasa.gov/?v={lon-1},{lat-1},{lon+1},{lat+1}">open in NASA Worldview</a></p>
<div class="grid">{''.join(cards)}</div>
<table><tr><th>Captured</th><th>Age</th><th>Satellite</th><th>Type</th><th>Resolution</th>
<th>Cloud</th><th>Catalog</th><th></th></tr>{''.join(row(s) for s in scenes)}</table>
{f'<p><b>Catalogs that failed:</b></p><ul>{err}</ul>' if err else ''}
</body></html>"""
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)


# --------------------------------------------------------------------------- web viewer

VIEWER_URL = "https://hamotoast.github.io/SatView/"


def open_viewer(location: Optional[str]) -> int:
    """Serve docs/ locally (works offline from GitHub) and open it, or fall back to the hosted copy."""
    import functools
    import http.server
    import threading
    import webbrowser

    frag = ""
    if location:
        lat, lon, _ = resolve_location(location)
        frag = f"#{lat:.5f},{lon:.5f}"
    docs = os.path.join(os.path.dirname(os.path.abspath(__file__)), "docs")
    if not os.path.exists(os.path.join(docs, "index.html")):
        webbrowser.open(VIEWER_URL + frag)
        print(f"Opened {VIEWER_URL + frag}")
        return 0
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=docs)
    handler.log_message = lambda *args: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    url = f"http://127.0.0.1:{srv.server_address[1]}/{frag}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"SatView viewer running at {url}\n(press Ctrl+C to stop)")
    webbrowser.open(url)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    return 0


# --------------------------------------------------------------------------- CLI


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Find the most recent satellite image of any place on Earth.")
    ap.add_argument("location", nargs="?", help='place name ("Grand Canyon") or "lat,lon"')
    ap.add_argument("--web", action="store_true", help="open the map viewer in your browser")
    ap.add_argument("--days", type=int, default=45, help="how far back to search (default 45)")
    ap.add_argument("--max-cloud", type=float, default=30, help="cloud %% for the 'clear' pick (default 30)")
    ap.add_argument("--sharp-only", action="store_true", help="ignore coarse MODIS/VIIRS (≥250 m) imagery")
    ap.add_argument("--sources", default=",".join(SOURCES), help=f"comma list from: {', '.join(SOURCES)}")
    ap.add_argument("--out", default=None, help="output folder (default: satview_<place>)")
    ap.add_argument("--no-download", action="store_true", help="just list results")
    ap.add_argument("--json", action="store_true", help="print results as JSON")
    ap.add_argument("--top", type=int, default=15, help="rows to print (default 15)")
    a = ap.parse_args(argv)

    if a.web:
        return open_viewer(a.location)
    if not a.location:
        ap.error('give a place, e.g.  python satview.py "Eiffel Tower"   (or --web for the map viewer)')

    sources = [s.strip() for s in a.sources.split(",") if s.strip()]
    bad = [s for s in sources if s not in SOURCES]
    if bad:
        ap.error(f"unknown source(s): {bad}")

    lat, lon, label = resolve_location(a.location)
    now = dt.datetime.now(dt.timezone.utc)
    print(f"📍 {label}\n   ({lat:.5f}, {lon:.5f}) — searching the last {a.days} days in: {', '.join(sources)}\n",
          file=sys.stderr)

    scenes, errors = search_all(lat, lon, a.days, sources)
    if a.sharp_only:
        scenes = [s for s in scenes if s.resolution_m <= 30]
    for name, e in errors.items():
        print(f"⚠️  {name} failed: {e}", file=sys.stderr)
    if not scenes:
        print("No imagery found. Try a larger --days.", file=sys.stderr)
        return 1

    highlights = pick_highlights(scenes, a.max_cloud)

    if a.json:
        print(json.dumps({
            "location": {"label": label, "lat": lat, "lon": lon},
            "searched_at": now.isoformat(),
            "highlights": {k: v.to_json() for k, v in highlights.items()},
            "scenes": [s.to_json() for s in scenes],
            "errors": errors,
        }, indent=2))
    else:
        print("★ Highlights")
        for title, s in highlights.items():
            cc = "" if s.cloud_cover is None else f", {s.cloud_cover:.0f}% cloud"
            print(f"  {title}:\n     {s.mission} ({s.resolution_m:g} m{cc}) — "
                  f"{s.datetime:%Y-%m-%d %H:%M} UTC, {human_age(s.age(now))}")
        print("\n(~ = approximate overpass time for daily MODIS/VIIRS imagery)")
        print(f"All scenes, newest first ({len(scenes)} found, showing {min(a.top, len(scenes))}):")
        print(f"  {'Captured (UTC)':<17} {'Age':>14}  {'Satellite':<18} {'Type':<7} {'Res':>6} {'Cloud':>6}  Catalog")
        for s in scenes[: a.top]:
            cc = "" if s.cloud_cover is None else f"{s.cloud_cover:.0f}%"
            tilde = "~" if s.extra.get("approx_time") else " "
            print(f"  {s.datetime:%Y-%m-%d %H:%M}{tilde}{human_age(s.age(now)):>14}  {s.mission:<18} "
                  f"{s.sensor:<7} {s.resolution_m:>4g} m {cc:>6}  {s.source}")

    if a.no_download:
        return 0

    out = a.out or "satview_" + safe_name(a.location.split(",")[0].strip().lower())
    os.makedirs(out, exist_ok=True)
    images: dict[str, str] = {}
    for s in {id(s): s for s in highlights.values()}.values():
        base = os.path.join(out, safe_name(f"{s.datetime:%Y%m%d_%H%M}_{s.mission}"))
        path = None
        if s.visual_cog:
            path = chip_from_cog(s.visual_cog, lat, lon, base + "_10m_chip")
        if not path and s.preview_url:
            path = download(s.preview_url, base + "_preview")
        if path:
            images[s.scene_id] = path

    with open(os.path.join(out, "results.json"), "w") as f:
        json.dump({"location": {"label": label, "lat": lat, "lon": lon},
                   "searched_at": now.isoformat(),
                   "scenes": [s.to_json() for s in scenes], "errors": errors}, f, indent=2)
    report = os.path.join(out, "index.html")
    write_html(report, label, lat, lon, now, highlights, images, scenes, errors)
    print(f"\n🖼  Saved {len(images)} image(s) and a report: {os.path.abspath(report)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
