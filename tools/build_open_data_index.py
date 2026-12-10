#!/usr/bin/env python3
"""
Crawl the free commercial satellite "open data" programs (static STAC catalogs on AWS)
and write one compact index the viewer and CLI can search by location:

    docs/data/open_data_index.json

Sources
  * Umbra   - X-band SAR, down to ~0.25 m   (CC BY 4.0)
  * Capella - X-band SAR, down to ~0.5 m    (CC BY 4.0)
  * ICEYE   - X-band SAR, down to ~0.5 m    (CC BY-NC 4.0)
  * Maxar / Vantor Open Data - optical, ~0.3-0.5 m, disaster events (CC BY-NC 4.0)

These catalogs have no search API, so the only way to know what exists at a
place is to walk them. Run it now and then (a GitHub Action runs it weekly).
"""

from __future__ import annotations

import concurrent.futures as cf
import json
import os
import sys
import threading
import time
from urllib.parse import urljoin

import requests

S = requests.Session()
S.headers["User-Agent"] = "satview-indexer/1.0"
OUT = os.path.join(os.path.dirname(__file__), "..", "docs", "data", "open_data_index.json")

SOURCES = {
    "Umbra": "https://s3.us-west-2.amazonaws.com/umbra-open-data-catalog/stac/catalog.json",
    # Capella publishes the same items under several groupings; one is enough.
    "Capella": "https://capella-open-data.s3.us-west-2.amazonaws.com/stac/"
               "capella-open-data-by-product-type/catalog.json",
    "ICEYE": "https://s3.us-west-2.amazonaws.com/iceye-open-data-catalog/catalog.json",
    "Maxar": "https://s3.us-west-2.amazonaws.com/maxar-opendata/events/catalog.json",
}
DEFAULTS = {
    "Umbra": ("radar", 0.5), "Capella": ("radar", 0.5), "ICEYE": ("radar", 1.0), "Maxar": ("optical", 0.5),
}


def get(url: str, tries: int = 4):
    for k in range(tries):
        try:
            r = S.get(url, timeout=60)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            return r.json()
        except Exception:
            if k == tries - 1:
                print(f"  ! giving up on {url}", file=sys.stderr)
                return None
            time.sleep(2 ** k)


def _bbox(obj) -> list[float] | None:
    if obj.get("bbox"):
        b = obj["bbox"]
        return [round(b[0], 5), round(b[1], 5), round(b[-3 if len(b) == 6 else 2], 5),
                round(b[-2 if len(b) == 6 else 3], 5)]
    ext = obj.get("extent", {}).get("spatial", {}).get("bbox")
    if ext:
        b = ext[0]
        return [round(b[0], 5), round(b[1], 5), round(b[2], 5), round(b[3], 5)]
    return None


def _thumb(obj, base) -> str | None:
    for k, a in (obj.get("assets") or {}).items():
        roles = a.get("roles") or []
        if "thumbnail" in roles or k.lower() in ("thumbnail", "preview", "overview"):
            href = urljoin(base, a["href"])
            if href.startswith("http") and href.lower().split("?")[0].endswith((".png", ".jpg", ".jpeg", ".webp")):
                return href
    return None


def record(provider, obj, url) -> dict | None:
    p = obj.get("properties", {})
    t = p.get("datetime") or p.get("start_datetime")
    if not t:
        iv = obj.get("extent", {}).get("temporal", {}).get("interval")
        t = iv[0][1] or iv[0][0] if iv else None
    bb = _bbox(obj)
    if not t or not bb:
        return None
    if (bb[2] - bb[0]) > 5 or (bb[3] - bb[1]) > 5:  # catalog-wide summary records, not scenes
        return None
    sensor, gsd = DEFAULTS[provider]
    gsd = p.get("gsd") or p.get("sar:resolution_range") or gsd
    platform = p.get("platform") or p.get("constellation") or provider
    if provider == "Maxar":
        platform = {"102": "WorldView-3", "103": "WorldView-2", "104": "WorldView-3",
                    "105": "GeoEye-1", "106": "Legion", "10A": "WorldView-Legion"}.get(obj["id"][:3], "Maxar")
    rec = {
        "p": provider, "id": obj["id"], "t": str(t).replace(" ", "T")[:19] + "Z", "b": bb,
        "s": sensor, "g": round(float(gsd), 2) if isinstance(gsd, (int, float)) else gsd,
        "sat": platform, "u": url,
    }
    th = _thumb(obj, url)
    if th:
        rec["th"] = th
    if obj.get("_event"):
        rec["ev"] = obj["_event"]
    return rec


def capture_key(r: dict) -> str:
    """Capella publishes one capture as several products (SLC, GEO, GEC, CPHD, SICD, SIDD)."""
    if r["p"] == "Capella":
        parts = r["id"].split("_")
        if len(parts) >= 7:
            return "_".join(parts[:3] + parts[4:])
    return r["id"]


PRODUCT_RANK = {"GEO": 0, "GEC": 1, "SIDD": 2, "SICD": 3, "SLC": 4, "CPHD": 5}


def crawl(provider: str, root: str) -> list[dict]:
    out, seen, lock = [], set(), threading.Lock()

    def visit(url: str, depth: int, event: str | None):
        if depth > 8:
            return []
        with lock:
            if url in seen:
                return []
            seen.add(url)
        d = get(url)
        if not d:
            return []
        nxt = []
        # Maxar: stop at acquisition collections (one per satellite pass) instead of
        # walking tens of thousands of map tiles. Their extent is what we need.
        if provider == "Maxar" and "acquisition_collections" in url:
            d["_event"] = event
            r = record(provider, d, url)
            if r:
                with lock:
                    out.append(r)
            return []
        if d.get("type") == "Feature":
            r = record(provider, d, url)
            if r:
                with lock:
                    out.append(r)
            return []
        if provider == "Maxar" and depth == 1:
            event = d.get("id")
        for l in d.get("links", []):
            if l.get("rel") in ("child", "item"):
                nxt.append((urljoin(url, l["href"]), depth + 1, event))
        return nxt

    frontier = [(root, 0, None)]
    with cf.ThreadPoolExecutor(32) as ex:
        while frontier:
            results = list(ex.map(lambda a: visit(*a), frontier))
            frontier = [x for r in results for x in r]
            print(f"  {provider}: {len(out)} scenes, {len(frontier)} to fetch", file=sys.stderr)
    uniq = {}
    for r in out:
        k = capture_key(r)
        prev = uniq.get(k)
        rank = lambda x: (PRODUCT_RANK.get(x["id"].split("_")[3], 9) if x["p"] == "Capella" else 0, "th" not in x)
        if prev is None or rank(r) < rank(prev):
            if prev and "th" in prev and "th" not in r:
                r["th"] = prev["th"]
            uniq[k] = r
        elif "th" in r and "th" not in prev:
            prev["th"] = r["th"]
    return list(uniq.values())


def main():
    only = sys.argv[1:] or list(SOURCES)
    old = {}
    if os.path.exists(OUT):
        with open(OUT) as f:
            old = json.load(f).get("sources", {})
    sources = dict(old)
    for name in only:
        print(f"Crawling {name} ...", file=sys.stderr)
        items = crawl(name, SOURCES[name])
        if items:  # keep the previous copy if a catalog is temporarily down
            sources[name] = sorted(items, key=lambda r: r["t"], reverse=True)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w") as f:
        json.dump({"built": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "sources": sources},
                  f, separators=(",", ":"))
    for k, v in sources.items():
        print(f"{k}: {len(v)} scenes, newest {v[0]['t'] if v else '-'}", file=sys.stderr)
    print(f"wrote {os.path.abspath(OUT)} ({os.path.getsize(OUT) // 1024} KB)", file=sys.stderr)


if __name__ == "__main__":
    main()
