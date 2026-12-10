/* SatView - newest satellite imagery of anywhere, from free public catalogs.
 *
 * Everything runs in the browser: each catalog below is queried directly
 * (they all allow cross-origin requests), results are merged and ranked by
 * capture time, and the chosen image is drawn on a Leaflet map.
 */
'use strict';

// ------------------------------------------------------------------ constants

const DAYS_BACK = 60;
const GIBS = 'https://gibs.earthdata.nasa.gov/wmts/epsg3857/best';
const PC_API = 'https://planetarycomputer.microsoft.com/api';
const EARTH_SEARCH = 'https://earth-search.aws.element84.com/v1';
const CDSE = 'https://stac.dataspace.copernicus.eu/v1';
const CMR = 'https://cmr.earthdata.nasa.gov/search';
const EUMETSAT_WMS = 'https://view.eumetsat.int/geoserver/ows';
const STAC_BROWSER = 'https://radiantearth.github.io/stac-browser/#/external/';

// Geostationary satellites: they stare at one hemisphere and refresh every 10-15 min.
const GEO = [
  { key: 'goes-east', name: 'GOES-East', lon: -75.2, res: 1000, provider: 'NOAA via NASA GIBS',
    kind: 'gibs', layer: 'GOES-East_ABI_GeoColor', tms: 'GoogleMapsCompatible_Level7', ext: 'png',
    note: 'GeoColor: true colour by day, infrared clouds + city lights by night' },
  { key: 'goes-west', name: 'GOES-West', lon: -137.0, res: 1000, provider: 'NOAA via NASA GIBS',
    kind: 'gibs', layer: 'GOES-West_ABI_GeoColor', tms: 'GoogleMapsCompatible_Level7', ext: 'png',
    note: 'GeoColor: true colour by day, infrared clouds + city lights by night' },
  { key: 'mtg', name: 'Meteosat-12 (MTG)', lon: 0, res: 1000, provider: 'EUMETSAT',
    kind: 'eumetsat', layer: 'mtg_fd:rgb_geocolour',
    note: 'GeoColour: true colour by day, infrared by night' },
  { key: 'msg-iodc', name: 'Meteosat (Indian Ocean)', lon: 45.5, res: 3000, provider: 'EUMETSAT',
    kind: 'eumetsat', layer: 'msg_iodc:rgb_natural', note: 'Natural colour, daytime only' },
  { key: 'himawari', name: 'Himawari-9', lon: 140.7, res: 1000, provider: 'JMA via NASA GIBS',
    kind: 'gibs', layer: 'Himawari_AHI_Band3_Red_Visible_1km', tms: 'GoogleMapsCompatible_Level7', ext: 'png',
    note: 'Red visible band (black & white)',
    night: { layer: 'Himawari_AHI_Band13_Clean_Infrared', tms: 'GoogleMapsCompatible_Level6', res: 2000,
      note: 'Night: infrared cloud-top temperature (colder = brighter clouds)' } },
];
const DAYTIME_ONLY = new Set(['msg-iodc']);

/** Sun elevation in degrees at a place and time (NOAA approximation, good to ~1 degree). */
function sunElevation(lat, lon, t) {
  const d = (t.getTime() - Date.UTC(t.getUTCFullYear(), 0, 1)) / 86400e3;
  const g = (2 * Math.PI / 365) * d;
  const decl = 0.006918 - 0.399912 * Math.cos(g) + 0.070257 * Math.sin(g) - 0.006758 * Math.cos(2 * g) +
    0.000907 * Math.sin(2 * g) - 0.002697 * Math.cos(3 * g) + 0.00148 * Math.sin(3 * g);
  const eqt = 229.18 * (0.000075 + 0.001868 * Math.cos(g) - 0.032077 * Math.sin(g) - 0.014615 * Math.cos(2 * g) - 0.040849 * Math.sin(2 * g));
  const minutes = t.getUTCHours() * 60 + t.getUTCMinutes() + eqt + 4 * lon;
  const ha = toRad(minutes / 4 - 180);
  const el = Math.asin(Math.sin(toRad(lat)) * Math.sin(decl) + Math.cos(toRad(lat)) * Math.cos(decl) * Math.cos(ha));
  return (el * 180) / Math.PI;
}

/** Geostationary views worth showing for a point right now (best first). */
function liveChoices(lat, lon) {
  const night = sunElevation(lat, lon, new Date()) < 3;
  const seen = GEO.map((g) => ({ g, a: geoAngle(lat, lon, g.lon) })).filter((x) => x.a < 72);
  const mtg = seen.find((x) => x.g.key === 'mtg');
  return seen
    .filter((x) => !(DAYTIME_ONLY.has(x.g.key) && (night || (mtg && mtg.a <= x.a + 10))))
    .sort((a, b) => a.a - b.a)
    .map(({ g, a }) => (night && g.night ? { ...g, ...g.night, angle: a } : { ...g, angle: a }));
}

// Polar-orbiting daily imagers, served as daily global mosaics by NASA GIBS.
const DAILY = [
  { name: 'VIIRS NOAA-20', layer: 'VIIRS_NOAA20_CorrectedReflectance_TrueColor', res: 375, hour: 13.5 },
  { name: 'VIIRS NOAA-21', layer: 'VIIRS_NOAA21_CorrectedReflectance_TrueColor', res: 375, hour: 13.5 },
  { name: 'MODIS Aqua', layer: 'MODIS_Aqua_CorrectedReflectance_TrueColor', res: 250, hour: 13.5 },
  { name: 'MODIS Terra', layer: 'MODIS_Terra_CorrectedReflectance_TrueColor', res: 250, hour: 10.5 },
  { name: 'VIIRS Suomi-NPP', layer: 'VIIRS_SNPP_CorrectedReflectance_TrueColor', res: 375, hour: 13.5 },
];

// Planetary Computer render presets (their own recommended settings).
const PC_RENDER = {
  'sentinel-2-l2a': 'assets=visual&asset_bidx=visual%7C1%2C2%2C3&nodata=0',
  'landsat-c2-l2': 'assets=red&assets=green&assets=blue&nodata=0&color_formula=' +
    encodeURIComponent('gamma RGB 2.7, saturation 1.5, sigmoidal RGB 15 0.55'),
  'sentinel-1-rtc': 'expression=' + encodeURIComponent(
    '0.03 + log (10e-4 - log (0.05 / (0.02 + 2 * vv)));0.05 + exp (0.25 * (log (0.01 + 2 * vv) + log (0.02 + 5 * vh)));1 - log (0.05 / (0.045 - 0.9 * vv))') +
    '&rescale=0,.8000&rescale=0,1.000&rescale=0,1.000&asset_as_band=true',
};

// ------------------------------------------------------------------ helpers

const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const toRad = (d) => (d * Math.PI) / 180;

async function getJSON(url, opts = {}, ms = 30000) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), ms);
  try {
    const r = await fetch(url, { ...opts, signal: ctl.signal });
    if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
    return await r.json();
  } finally { clearTimeout(timer); }
}
async function getText(url, ms = 30000) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), ms);
  try {
    const r = await fetch(url, { signal: ctl.signal });
    if (!r.ok) throw new Error(`${r.status}`);
    return await r.text();
  } finally { clearTimeout(timer); }
}

function ago(t) {
  const s = (Date.now() - t.getTime()) / 1000;
  if (s < 90) return 'just now';
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400 * 2) return `${(s / 3600).toFixed(s < 36000 ? 1 : 0)} h ago`;
  if (s < 86400 * 60) return `${Math.round(s / 86400)} days ago`;
  if (s < 86400 * 730) return `${Math.round(s / (86400 * 30.4))} months ago`;
  return `${(s / (86400 * 365.25)).toFixed(1)} years ago`;
}
const fmtUTC = (t) => t.toISOString().slice(0, 16).replace('T', ' ') + ' UTC';
const fmtLocal = (t) => t.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
const fmtRes = (m) => (m >= 1000 ? `${(m / 1000).toFixed(m % 1000 ? 1 : 0)} km` : `${m} m`);
const isoDay = (d) => d.toISOString().slice(0, 10);

/** Daily imagers cross the equator at a fixed local solar time: estimate the UTC time over `lon`. */
function overpass(day, localHour, lon) {
  const t = new Date(Date.UTC(day.getUTCFullYear(), day.getUTCMonth(), day.getUTCDate()));
  t.setTime(t.getTime() + (((localHour - lon / 15) % 24 + 24) % 24) * 3600e3);
  return new Date(Math.min(t.getTime(), Date.now()));
}

/** Can a geostationary satellite at `subLon` see this point (well enough to be useful)? */
function geoAngle(lat, lon, subLon) {
  const c = Math.cos(toRad(lat)) * Math.cos(toRad(lon - subLon));
  return (Math.acos(Math.max(-1, Math.min(1, c))) * 180) / Math.PI;
}

function bboxContains(b, lat, lon, pad = 0) {
  return lon >= b[0] - pad && lon <= b[2] + pad && lat >= b[1] - pad && lat <= b[3] + pad;
}

function tileXY(lat, lon, z) {
  const n = 2 ** z;
  const x = Math.floor(((lon + 180) / 360) * n);
  const y = Math.floor(((1 - Math.asinh(Math.tan(toRad(lat))) / Math.PI) / 2) * n);
  const fx = (((lon + 180) / 360) * n - x) * 256;
  const fy = (((1 - Math.asinh(Math.tan(toRad(lat))) / Math.PI) / 2) * n - y) * 256;
  return { x, y, px: Math.floor(fx), py: Math.floor(fy) };
}

/** Load an image (CORS) and report whether the pixel at the point has real data. */
function pixelHasData(url, px, py) {
  return new Promise((resolve) => {
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.onload = () => {
      try {
        const c = document.createElement('canvas');
        c.width = c.height = 256;
        const g = c.getContext('2d', { willReadFrequently: true });
        g.drawImage(img, 0, 0);
        const x0 = Math.max(0, px - 2), y0 = Math.max(0, py - 2);
        const d = g.getImageData(x0, y0, 5, 5).data;
        let lit = 0;
        for (let i = 0; i < d.length; i += 4) if (d[i + 3] > 0 && d[i] + d[i + 1] + d[i + 2] > 24) lit++;
        resolve(lit >= 13);
      } catch { resolve(false); }
    };
    img.onerror = () => resolve(false);
    setTimeout(() => resolve(false), 20000);
    img.src = url;
  });
}

// ------------------------------------------------------------------ layers

const gibsTiles = (layer, time, tms, ext, extra = {}) => {
  const max = +tms.match(/Level(\d+)/)[1];
  return L.tileLayer(`${GIBS}/${layer}/default/${time}/${tms}/{z}/{y}/{x}.${ext}`, {
    pane: 'imagery', maxNativeZoom: max, maxZoom: 20, tileSize: 256, crossOrigin: true,
    attribution: 'Imagery: <a href="https://earthdata.nasa.gov/gibs">NASA GIBS</a>', ...extra,
  });
};
const eumetsatWMS = (layer, time) => L.tileLayer.wms(EUMETSAT_WMS, {
  pane: 'imagery', layers: layer, format: 'image/png', transparent: true, version: '1.3.0',
  time, maxZoom: 20, tileSize: 512, zoomOffset: -1, minZoom: 2, attribution: 'Imagery: <a href="https://view.eumetsat.int">EUMETSAT</a>',
});
const pcTiles = (collection, item) => L.tileLayer(
  `${PC_API}/data/v1/item/tiles/WebMercatorQuad/{z}/{x}/{y}@1x.png?collection=${collection}&item=${encodeURIComponent(item)}&${PC_RENDER[collection]}`,
  { pane: 'imagery', minZoom: 8, maxZoom: 20, maxNativeZoom: 16, crossOrigin: true,
    attribution: 'Imagery: <a href="https://planetarycomputer.microsoft.com">Microsoft Planetary Computer</a>' });

/** Latest available time of a GIBS sub-daily layer, from its DescribeDomains document. */
async function gibsLatest(layer, tms) {
  const now = new Date();
  const from = new Date(now.getTime() - 2 * 86400e3).toISOString().slice(0, 19) + 'Z';
  const to = new Date(now.getTime() + 3600e3).toISOString().slice(0, 19) + 'Z';
  const xml = await getText(`${GIBS}/1.0.0/${layer}/default/${tms}/all/${from}--${to}.xml`);
  const dom = (xml.match(/<Domain>([^<]+)<\/Domain>/) || [])[1];
  if (!dom) return null;
  const last = dom.split(',').pop().split('/');
  const v = last.length >= 2 ? last[1] : last[0];
  return new Date(v.length === 10 ? v + 'T00:00:00Z' : v);
}
async function eumetsatLatest(layer) {
  const [ws, name] = layer.split(':');
  const xml = await getText(`https://view.eumetsat.int/geoserver/${ws}/${name}/ows?service=WMS&request=GetCapabilities&version=1.3.0`);
  const m = xml.match(/<Dimension name="time"[^>]*default="([^"]+)"/);
  return m ? new Date(m[1]) : null;
}

// ------------------------------------------------------------------ sources

/** Every source returns an array of scene objects:
 *  { id, sat, family, kind: 'live'|'daily'|'detailed'|'vhr', sensor: 'optical'|'radar',
 *    res, time: Date, approx, cloud, catalogs: [], thumb, footprint (GeoJSON), bbox,
 *    makeLayer: () => L.Layer | null, links: [{label, href}], note } */

async function srcGeostationary(lat, lon) {
  const out = [];
  await Promise.all(liveChoices(lat, lon).map(async (g) => {
    const t = g.kind === 'gibs' ? await gibsLatest(g.layer, g.tms) : await eumetsatLatest(g.layer);
    if (!t) return;
    const iso = t.toISOString().slice(0, 19) + 'Z';
    out.push({
      id: `${g.key}-${iso}`, sat: g.name, family: g.key, kind: 'live', sensor: 'optical', res: g.res, time: t,
      catalogs: [g.provider], note: g.note, thumbIcon: '🌐',
      makeLayer: () => (g.kind === 'gibs' ? gibsTiles(g.layer, iso, g.tms, g.ext) : eumetsatWMS(g.layer, iso)),
      links: g.kind === 'gibs'
        ? [{ label: 'NASA Worldview', href: `https://worldview.earthdata.nasa.gov/?v=${lon - 15},${lat - 10},${lon + 15},${lat + 10}&l=${g.layer}&t=${iso}` }]
        : [{ label: 'EUMETView', href: 'https://view.eumetsat.int/productviewer?v=default' }],
      geo: g,
    });
  }));
  return out;
}

async function srcDaily(lat, lon) {
  const out = [];
  const today = new Date();
  const days = [0, 1, 2].map((k) => new Date(today.getTime() - k * 86400e3));
  const { x, y, px, py } = tileXY(lat, lon, 8);
  await Promise.all(DAILY.map(async (d) => {
    for (const day of days) {
      const url = `${GIBS}/${d.layer}/default/${isoDay(day)}/GoogleMapsCompatible_Level9/8/${y}/${x}.jpg`;
      if (await pixelHasData(url, px, py)) {
        const t = overpass(day, d.hour, lon);
        out.push({
          id: `${d.layer}-${isoDay(day)}`, sat: d.name, family: d.layer, kind: 'daily', sensor: 'optical',
          res: d.res, time: t, approx: true, catalogs: ['NASA GIBS'], thumbIcon: '🌍',
          note: 'Daily swath; time is the usual overpass time, ± ~1 h',
          makeLayer: () => gibsTiles(d.layer, isoDay(day), 'GoogleMapsCompatible_Level9', 'jpg'),
          links: [{ label: 'NASA Worldview', href: `https://worldview.earthdata.nasa.gov/?v=${lon - 3},${lat - 2},${lon + 3},${lat + 2}&l=${d.layer}&t=${isoDay(day)}` }],
        });
        return; // newest day found for this satellite
      }
    }
  }));
  return out;
}

function stacBody(collection, lat, lon, limit = 8, days = DAYS_BACK) {
  const end = new Date();
  const start = new Date(end.getTime() - days * 86400e3);
  return JSON.stringify({
    collections: [collection],
    intersects: { type: 'Point', coordinates: [lon, lat] },
    datetime: `${start.toISOString().slice(0, 19)}Z/${end.toISOString().slice(0, 19)}Z`,
    sortby: [{ field: 'properties.datetime', direction: 'desc' }],
    limit,
  });
}
async function stacSearch(api, collection, lat, lon, limit, days) {
  const d = await getJSON(`${api}/search`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: stacBody(collection, lat, lon, limit, days),
  });
  return d.features || [];
}

function satName(platform, fallback) {
  if (!platform) return fallback;
  const p = String(platform).toLowerCase().replace(/_/g, '-');
  let m = p.match(/^sentinel-(\d)([a-z])$/);
  if (m) return `Sentinel-${m[1]}${m[2].toUpperCase()}`;
  m = p.match(/^landsat-(\d+)$/);
  if (m) return `Landsat ${m[1]}`;
  if (p.startsWith('pleiades')) return 'Pléiades ' + p.replace('pleiades', '').replace(/^-/, '').toUpperCase();
  return platform;
}
const httpHref = (a) => (a && /^https?:/.test(a.href) ? a.href : null);
const familyOf = (sat) => (/sentinel-2|hls s30/i.test(sat) ? 's2' : /landsat|hls l30/i.test(sat) ? 'landsat' : /sentinel-1/i.test(sat) ? 's1' : sat);

function stacScene(f, catalog, kind, sensor, res, fallbackSat) {
  const p = f.properties || {};
  const sat = satName(p.platform || p.constellation, fallbackSat);
  return {
    id: `${catalog}:${f.id}`, stacId: f.id, sat, family: familyOf(sat), kind, sensor,
    res: p.gsd && p.gsd < res ? Math.round(p.gsd * 10) / 10 : res,
    time: new Date(p.datetime || p.start_datetime), cloud: p['eo:cloud_cover'] ?? null,
    catalogs: [catalog], footprint: f.geometry, bbox: f.bbox,
    thumb: httpHref(f.assets?.thumbnail) || httpHref(f.assets?.rendered_preview), links: [],
  };
}

async function srcEarthSearch(lat, lon) {
  const cols = [['sentinel-2-l2a', 'optical', 10, 'Sentinel-2'], ['landsat-c2-l2', 'optical', 30, 'Landsat'],
    ['sentinel-1-grd', 'radar', 10, 'Sentinel-1']];
  const res = await Promise.allSettled(cols.map(([c, s, r, n]) => stacSearch(EARTH_SEARCH, c, lat, lon, 8)
    .then((fs) => fs.map((f) => {
      const sc = stacScene(f, 'Earth Search', 'detailed', s, r, n);
      sc.links.push({ label: 'STAC item', href: `${EARTH_SEARCH}/collections/${c}/items/${f.id}` });
      return sc;
    }))));
  return res.flatMap((r) => (r.status === 'fulfilled' ? r.value : []));
}

async function srcPlanetaryComputer(lat, lon) {
  const cols = [['sentinel-2-l2a', 'optical', 10, 'Sentinel-2'], ['landsat-c2-l2', 'optical', 30, 'Landsat'],
    ['sentinel-1-rtc', 'radar', 10, 'Sentinel-1']];
  const res = await Promise.allSettled(cols.map(([c, s, r, n]) => stacSearch(`${PC_API}/stac/v1`, c, lat, lon, 8)
    .then((fs) => fs.map((f) => {
      const sc = stacScene(f, 'Planetary Computer', 'detailed', s, r, n);
      sc.thumb = `${PC_API}/data/v1/item/preview.png?collection=${c}&item=${encodeURIComponent(f.id)}&${PC_RENDER[c]}&max_size=256`;
      sc.makeLayer = () => pcTiles(c, f.id);
      sc.tiles = 'full';
      sc.links.push({ label: 'Planetary Computer', href: `https://planetarycomputer.microsoft.com/explore?c=${lon.toFixed(4)},${lat.toFixed(4)}&z=11&d=${c}` });
      return sc;
    }))));
  return res.flatMap((r) => (r.status === 'fulfilled' ? r.value : []));
}

async function srcCopernicus(lat, lon) {
  const cols = [
    ['sentinel-2-l1c', 'detailed', 'optical', 10, 'Sentinel-2', 8, DAYS_BACK],
    ['sentinel-2-l2a', 'detailed', 'optical', 10, 'Sentinel-2', 8, DAYS_BACK],
    ['sentinel-1-grd', 'detailed', 'radar', 10, 'Sentinel-1', 6, DAYS_BACK],
    ['sentinel-3-olci-1-efr-nrt', 'daily', 'optical', 300, 'Sentinel-3', 4, 5],
    ['ccm-optical', 'vhr', 'optical', 2, 'Commercial (CCM)', 5, 3650],
  ];
  const res = await Promise.allSettled(cols.map(([c, kind, s, r, n, lim, days]) => stacSearch(CDSE, c, lat, lon, lim, days)
    .then((fs) => fs.map((f) => {
      const sc = stacScene(f, 'Copernicus', kind, s, r, n);
      sc.links.push({ label: 'Copernicus Browser', href: `https://browser.dataspace.copernicus.eu/?lat=${lat}&lng=${lon}&zoom=11` });
      if (c === 'ccm-optical') {
        sc.licensed = true;
        sc.note = 'Commercial image listed by the Copernicus Contributing Missions: the catalog entry is public, the pixels are licensed.';
      }
      if (c.startsWith('sentinel-3')) sc.note = 'Sentinel-3 OLCI, 300 m, near real time';
      return sc;
    }))));
  return res.flatMap((r) => (r.status === 'fulfilled' ? r.value : []));
}

async function srcHLS(lat, lon) {
  const out = [];
  const end = new Date();
  const start = new Date(end.getTime() - DAYS_BACK * 86400e3);
  await Promise.all([['HLSS30', 'HLS S30 (Sentinel-2)', 'HLS_S30_Nadir_BRDF_Adjusted_Reflectance'],
    ['HLSL30', 'HLS L30 (Landsat)', 'HLS_L30_Nadir_BRDF_Adjusted_Reflectance']].map(async ([short, name, layer]) => {
    const q = new URLSearchParams({
      short_name: short, point: `${lon},${lat}`, sort_key: '-start_date', page_size: '6',
      temporal: `${start.toISOString().slice(0, 19)}Z,${end.toISOString().slice(0, 19)}Z`,
    });
    const d = await getJSON(`${CMR}/granules.json?${q}`);
    for (const g of d.feed?.entry || []) {
      const t = new Date(g.time_start);
      out.push({
        id: `cmr:${g.id}`, sat: name, family: familyOf(name), kind: 'detailed', sensor: 'optical', res: 30, time: t,
        cloud: g.cloud_cover != null ? +g.cloud_cover : null, catalogs: ['NASA CMR'],
        makeLayer: () => gibsTiles(layer, isoDay(t), 'GoogleMapsCompatible_Level12', 'png'), tiles: 'full',
        links: [{ label: 'NASA Earthdata', href: `${CMR}/concepts/${g.id}.html` }],
      });
    }
  }));
  return out;
}

let openIndex = null;
async function srcOpenData(lat, lon) {
  if (!openIndex) openIndex = await getJSON('data/open_data_index.json', {}, 60000);
  const out = [];
  for (const [provider, list] of Object.entries(openIndex.sources)) {
    for (const r of list) {
      if (!bboxContains(r.b, lat, lon, 0.003)) continue;
      const [w, s, e, n] = r.b;
      out.push({
        id: `open:${r.id}`, sat: provider === 'Maxar' ? `${r.sat} (Maxar)` : `${provider} ${String(r.sat).replace(/^\w+-?/, '').trim() || ''}`.trim(),
        family: `open-${r.id}`, kind: 'vhr', sensor: r.s, res: typeof r.g === 'number' ? r.g : 1, time: new Date(r.t),
        catalogs: [`${provider} Open Data`], thumb: r.th || null, bbox: r.b,
        footprint: { type: 'Polygon', coordinates: [[[w, s], [e, s], [e, n], [w, n], [w, s]]] },
        note: provider === 'Maxar'
          ? `Free disaster-response imagery${r.ev ? ` (${r.ev.replace(/-/g, ' ')})` : ''}. Open in STAC Browser to view full resolution.`
          : 'Free commercial radar scene. Open in STAC Browser to view or download.',
        links: [{ label: 'View in STAC Browser', href: STAC_BROWSER + r.u.replace(/^https?:\/\//, '') }],
      });
    }
  }
  return out;
}

const SOURCES = [
  ['Live geostationary', srcGeostationary],
  ['Daily imagers', srcDaily],
  ['Planetary Computer', srcPlanetaryComputer],
  ['Earth Search', srcEarthSearch],
  ['Copernicus', srcCopernicus],
  ['NASA HLS', srcHLS],
  ['Free commercial data', srcOpenData],
];

// ------------------------------------------------------------------ merge & rank

const RANK = (s) => (s.tiles === 'full' ? 0 : s.makeLayer ? 1 : s.thumb ? 2 : 3);

/** The same pass shows up in several catalogs (and as L1C, L2A, HLS, RTC...). Keep one entry. */
function merge(scenes) {
  const out = [];
  for (const s of scenes.sort((a, b) => RANK(a) - RANK(b))) {
    const tol = s.kind === 'detailed' ? 20 * 60e3 : 0;
    const dup = tol && out.find((o) => o.kind === s.kind && o.family === s.family && Math.abs(o.time - s.time) <= tol);
    if (!dup) { out.push(s); continue; }
    for (const c of s.catalogs) if (!dup.catalogs.includes(c)) dup.catalogs.push(c);
    dup.links.push(...s.links.filter((l) => !dup.links.some((x) => x.label === l.label)));
    if (dup.cloud == null && s.cloud != null) dup.cloud = s.cloud;
    if (!dup.thumb && s.thumb) dup.thumb = s.thumb;
    if (!dup.footprint && s.footprint) { dup.footprint = s.footprint; dup.bbox = s.bbox; }
    if (/HLS/.test(dup.sat) && !/HLS/.test(s.sat)) dup.sat = s.sat; // prefer the satellite's own name
    if (s.time < dup.time && !/HLS/.test(s.sat)) dup.time = s.time;
  }
  return out.sort((a, b) => b.time - a.time);
}

// ------------------------------------------------------------------ map

const map = L.map('map', { zoomControl: false, worldCopyJump: true, minZoom: 2 }).setView([25, 0], 3);
map.createPane('imagery').style.zIndex = 350;
map.createPane('labels').style.zIndex = 380;
map.getPane('labels').style.pointerEvents = 'none';
L.control.zoom({ position: 'bottomright' }).addTo(map);
L.control.scale({ position: 'bottomright', imperial: true }).addTo(map);

const bases = {
  'Satellite map (Esri, archive)': L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}', {
    maxZoom: 20, maxNativeZoom: 19,
    attribution: 'Base map: Esri, Maxar, Earthstar Geographics (an archive mosaic, not live)',
  }),
  'Sentinel-2 cloudless 2024 (EOX)': L.tileLayer('https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless-2024_3857/default/g/{z}/{y}/{x}.jpg', {
    maxZoom: 20, maxNativeZoom: 15,
    attribution: '<a href="https://s2maps.eu">Sentinel-2 cloudless</a> by EOX IT Services GmbH (contains modified Copernicus Sentinel data 2024)',
  }),
  'Night lights (NASA Black Marble)': L.tileLayer(`${GIBS}/VIIRS_Black_Marble/default/2016-01-01/GoogleMapsCompatible_Level8/{z}/{y}/{x}.png`, {
    maxZoom: 20, maxNativeZoom: 8, attribution: 'NASA Black Marble via GIBS',
  }),
};
bases['Satellite map (Esri, archive)'].addTo(map);
const labels = L.tileLayer('https://services.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}', {
  pane: 'labels', maxZoom: 20, maxNativeZoom: 19, attribution: 'Labels: Esri',
}).addTo(map);
L.control.layers(bases, { 'Place names': labels }, { position: 'topright' }).addTo(map);

/** Centre a point in the part of the map the side panel / bottom sheet doesn't cover. */
function focus(lat, lon, zoom) {
  const panel = $('#panel').getBoundingClientRect();
  const mobile = window.innerWidth <= 720;
  const dx = mobile ? 0 : panel.width / 2;
  const dy = mobile ? panel.height / 2 : 0;
  const z = zoom ?? map.getZoom();
  const pt = map.project([lat, lon], z).add([-dx, dy]); // point ends up left-panel-right / above-the-sheet
  map.setView(map.unproject(pt, z), z);
}

let pin = null;
let footprint = null;
let imagery = null;
let current = { lat: null, lon: null, label: '', scenes: [], filter: 'all', active: null };

// ------------------------------------------------------------------ UI: search

async function geocode(q) {
  const m = q.match(/^\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)\s*$/);
  if (m) {
    const lat = +m[1], lon = +m[2];
    if (Math.abs(lat) <= 90 && Math.abs(lon) <= 180) return [{ lat, lon, label: `${lat.toFixed(5)}, ${lon.toFixed(5)}` }];
  }
  const d = await getJSON(`https://nominatim.openstreetmap.org/search?format=jsonv2&limit=5&q=${encodeURIComponent(q)}`);
  return d.map((h) => ({ lat: +h.lat, lon: +h.lon, label: h.display_name.split(',').slice(0, 3).join(','), bb: h.boundingbox, type: h.type }));
}

$('#search').addEventListener('submit', async (e) => {
  e.preventDefault();
  const q = $('#q').value.trim();
  if (!q) return;
  const sug = $('#suggest');
  sug.hidden = true;
  try {
    const hits = await geocode(q);
    if (!hits.length) { sug.innerHTML = '<li>No place found. Try another spelling, or paste coordinates like 48.8584, 2.2945</li>'; sug.hidden = false; return; }
    go(hits[0]); // like Google Maps: jump to the best match…
    $('#q').blur();
    if (hits.length > 1) { // …and keep the other matches one click away
      sug.innerHTML = '<li class="sub" aria-disabled="true">Not the right place? Other matches:</li>' +
        hits.slice(1).map((h, i) => `<li data-i="${i + 1}" role="option">${esc(h.label.split(',')[0])}<div class="sub">${esc(h.label.split(',').slice(1).join(',').trim())}</div></li>`).join('');
      sug.onclick = (ev) => { const li = ev.target.closest('li[data-i]'); if (li) { sug.hidden = true; go(hits[+li.dataset.i]); } };
      $('#q').onfocus = () => { sug.hidden = false; };
    }
  } catch (err) {
    sug.innerHTML = `<li>Place search failed (${esc(err.message)}). You can still click the map.</li>`;
    sug.hidden = false;
  }
});
document.addEventListener('click', (e) => { if (!e.target.closest('#top')) $('#suggest').hidden = true; });

map.on('click', (e) => {
  const ll = e.latlng.wrap();
  go({ lat: ll.lat, lon: ll.lng, label: null, keepView: true });
});

function go(place) {
  const { lat, lon } = place;
  if (!place.keepView) focus(lat, lon, Math.max(map.getZoom(), 11));
  if (pin) pin.remove();
  pin = L.marker([lat, lon], { icon: L.divIcon({ className: '', html: '<div class="pin"></div>', iconSize: [18, 18], iconAnchor: [9, 9] }), keyboard: false }).addTo(map);
  history.replaceState(null, '', `#${lat.toFixed(5)},${lon.toFixed(5)}`);
  runSearch(lat, lon, place.label);
}

// ------------------------------------------------------------------ UI: results

const FILTERS = [
  ['all', 'All', () => true],
  ['live', 'Live', (s) => s.kind === 'live'],
  ['daily', 'Daily', (s) => s.kind === 'daily'],
  ['detailed', '10–30 m', (s) => s.kind === 'detailed'],
  ['radar', 'Radar', (s) => s.sensor === 'radar'],
  ['vhr', 'Under 2 m', (s) => s.kind === 'vhr'],
];

let searchToken = 0;
async function runSearch(lat, lon, label) {
  const token = ++searchToken;
  current = { ...current, lat, lon, scenes: [], active: null };
  clearImagery();
  $('#intro').hidden = true;
  $('#results').hidden = false;
  $('#place').innerHTML = `${esc(label || 'Selected point')}<span class="coords">${lat.toFixed(5)}, ${lon.toFixed(5)}</span>`;
  if (!label) reverseName(lat, lon, token);
  renderList();

  let pending = SOURCES.length;
  const failed = [];
  const status = () => {
    $('#status').innerHTML = pending
      ? `<span class="spin"></span>Searching ${pending} of ${SOURCES.length} catalogs…`
      : `${current.scenes.length} images found · searched ${SOURCES.length - failed.length} catalogs` +
        (failed.length ? ` · <span title="${esc(failed.join(', '))}">${failed.length} didn't answer</span>` : '');
  };
  status();
  let raw = [];
  await Promise.all(SOURCES.map(async ([name, fn]) => {
    try {
      const r = await fn(lat, lon);
      if (token !== searchToken) return;
      raw = raw.concat(r);
      current.scenes = merge(raw.map((s) => ({ ...s, catalogs: [...s.catalogs], links: [...(s.links || [])] })));
    } catch (e) {
      console.warn(name, e);
      failed.push(name);
    }
    if (token !== searchToken) return;
    pending--;
    status();
    renderList();
  }));
}

async function reverseName(lat, lon, token) {
  try {
    const d = await getJSON(`https://nominatim.openstreetmap.org/reverse?format=jsonv2&zoom=10&lat=${lat}&lon=${lon}`);
    if (token !== searchToken || !d.display_name) return;
    $('#place').innerHTML = `${esc(d.display_name.split(',').slice(0, 3).join(','))}<span class="coords">${lat.toFixed(5)}, ${lon.toFixed(5)}</span>`;
  } catch { /* ocean or offline: keep coordinates */ }
}

function highlights(scenes) {
  const first = (f) => scenes.find(f);
  return [
    ['Newest image', first(() => true)],
    ['Newest detailed (10–30 m)', first((s) => s.kind === 'detailed')],
    ['Newest clear detailed', first((s) => s.kind === 'detailed' && s.sensor === 'optical' && s.cloud != null && s.cloud <= 25)],
    ['Sharpest free (< 2 m)', first((s) => s.kind === 'vhr' && !s.licensed)],
  ].filter(([, s]) => s);
}

function thumbHTML(s) {
  const icon = s.thumbIcon || (s.sensor === 'radar' ? '📡' : s.kind === 'vhr' ? '🔎' : '🛰');
  return s.thumb
    ? `<div class="thumb"><img loading="lazy" src="${esc(s.thumb)}" alt="" onerror="this.parentNode.textContent='${icon}'"></div>`
    : `<div class="thumb">${icon}</div>`;
}

function tagsHTML(s) {
  const t = [];
  if (s.kind === 'live') t.push('<span class="tag live">LIVE</span>');
  if (s.kind === 'vhr') t.push(`<span class="tag vhr">${s.licensed ? 'licensed' : 'free'} · ${fmtRes(s.res)}</span>`);
  else t.push(`<span class="tag">${fmtRes(s.res)}</span>`);
  if (s.sensor === 'radar') t.push('<span class="tag radar">radar</span>');
  if (s.cloud != null) t.push(`<span class="tag cloud">${Math.round(s.cloud)}% cloud</span>`);
  if (s.makeLayer) t.push(`<span class="tag map">${s.tiles === 'full' ? 'full-res on map' : 'on map'}</span>`);
  return `<div class="tags">${t.join('')}</div>`;
}

function renderList() {
  const scenes = current.scenes;
  const hl = highlights(scenes);
  $('#highlights').innerHTML = hl.map(([k, s]) => `<button class="hl" data-id="${esc(s.id)}">
      <div class="k">${esc(k)}</div><div class="age">${ago(s.time)}</div>
      <div class="m">${esc(s.sat)} · ${fmtRes(s.res)}${s.cloud != null ? ` · ${Math.round(s.cloud)}% cloud` : ''}</div></button>`).join('');
  $('#filters').innerHTML = FILTERS.map(([k, lbl, f]) => {
    const n = scenes.filter(f).length;
    return `<button class="chip" role="tab" data-f="${k}" aria-selected="${current.filter === k}">${lbl}<span class="n">${n}</span></button>`;
  }).join('');
  const f = FILTERS.find(([k]) => k === current.filter)[2];
  const shown = scenes.filter(f);
  $('#list').innerHTML = shown.length
    ? shown.map((s) => `<li class="item${current.active === s.id ? ' active' : ''}" data-id="${esc(s.id)}">
        ${thumbHTML(s)}
        <div><div class="t1"><span class="sat">${esc(s.sat)}</span><span class="ago">${s.approx ? '~' : ''}${ago(s.time)}</span></div>
        <div class="t2">${fmtUTC(s.time)} · ${esc(s.catalogs.join(', '))}</div>${tagsHTML(s)}</div></li>`).join('')
    : `<li class="empty">${current.scenes.length ? 'Nothing in this category here.' : 'Waiting for catalogs…'}</li>`;
}

$('#filters').addEventListener('click', (e) => {
  const b = e.target.closest('[data-f]');
  if (b) { current.filter = b.dataset.f; renderList(); }
});
$('#list').addEventListener('click', (e) => { const li = e.target.closest('[data-id]'); if (li) show(li.dataset.id); });
$('#highlights').addEventListener('click', (e) => { const b = e.target.closest('[data-id]'); if (b) show(b.dataset.id); });

// ------------------------------------------------------------------ UI: show an image

function clearImagery() {
  if (imagery) { imagery.remove(); imagery = null; }
  if (footprint) { footprint.remove(); footprint = null; }
  $('#viewing').hidden = true;
}

function show(id) {
  const s = current.scenes.find((x) => x.id === id);
  if (!s) return;
  setLive(false);
  clearImagery();
  current.active = id;
  renderList();

  if (s.footprint) {
    footprint = L.geoJSON(s.footprint, { style: { color: '#fbbc04', weight: 2, fill: !s.makeLayer, fillOpacity: 0.08, dashArray: s.makeLayer ? '6 6' : null } }).addTo(map);
  }
  if (s.makeLayer) {
    imagery = s.makeLayer().addTo(map);
    imagery.setOpacity(+$('#v-opacity').value);
    const z = s.kind === 'live' ? 7 : s.kind === 'daily' ? 9 : 13;
    if (map.getZoom() < z - 3 || map.getZoom() > z + 6) focus(current.lat, current.lon, z);
    else if (s.tiles === 'full' && map.getZoom() < 10) focus(current.lat, current.lon, 12);
  } else if (footprint) {
    const mobile = window.innerWidth <= 720;
    const ph = $('#panel').getBoundingClientRect();
    map.fitBounds(footprint.getBounds(), {
      maxZoom: 15,
      paddingTopLeft: mobile ? [20, 120] : [ph.width + 40, 40],
      paddingBottomRight: mobile ? [20, ph.height + 20] : [40, 40],
    });
  }

  const links = (s.links || []).map((l) => `<a href="${esc(l.href)}" target="_blank" rel="noopener">${esc(l.label)}</a>`).join(' · ');
  const preview = !s.makeLayer && s.thumb
    ? `<div style="margin-top:6px"><img src="${esc(s.thumb)}" alt="" style="max-width:100%;max-height:200px;border-radius:6px" onerror="this.remove()"></div>` : '';
  $('#v-title').textContent = `${s.sat} · ${fmtRes(s.res)}`;
  $('#v-meta').innerHTML =
    `<div>${s.approx ? '≈ ' : ''}${fmtLocal(s.time)} (${ago(s.time)})</div>` +
    `<div class="m-hide">${fmtUTC(s.time)}${s.cloud != null ? ` · ${Math.round(s.cloud)}% cloud (whole scene)` : ''}</div>` +
    `<div class="m-hide">${esc(s.catalogs.join(', '))}</div>` +
    (s.note ? `<div class="m-hide"><i>${esc(s.note)}</i></div>` : '') +
    (!s.makeLayer ? '<div><i>Can’t be drawn on the map here: its outline is in yellow.</i></div>' : '') +
    (links ? `<div>${links}</div>` : '') + preview;
  $('#v-opacity').parentElement.hidden = !s.makeLayer;
  $('#viewing').hidden = false;
}

$('#v-close').addEventListener('click', () => { clearImagery(); current.active = null; renderList(); });
$('#v-opacity').addEventListener('input', (e) => imagery && imagery.setOpacity(+e.target.value));

// ------------------------------------------------------------------ live sky

let live = { on: false, layer: null, key: null, timer: null };

async function updateLive() {
  if (!live.on) return;
  const c = map.getCenter().wrap();
  const best = liveChoices(c.lat, c.lng)[0];
  if (!best) return;
  const g = { x: best };
  try {
    const t = g.x.kind === 'gibs' ? await gibsLatest(g.x.layer, g.x.tms) : await eumetsatLatest(g.x.layer);
    if (!live.on || !t) return;
    const iso = t.toISOString().slice(0, 19) + 'Z';
    const key = `${g.x.key}-${iso}`;
    if (key !== live.key) {
      const nl = g.x.kind === 'gibs' ? gibsTiles(g.x.layer, iso, g.x.tms, g.x.ext) : eumetsatWMS(g.x.layer, iso);
      nl.addTo(map);
      if (live.layer) { const old = live.layer; nl.once('load', () => old.remove()); setTimeout(() => old.remove(), 8000); }
      live.layer = nl;
      live.key = key;
    }
    $('#live').innerHTML = `<span class="dot"></span> Live: ${esc(g.x.name)} · ${ago(t)}`;
  } catch (e) { console.warn('live', e); }
}
function setLive(on) {
  live.on = on;
  $('#live').classList.toggle('on', on);
  clearInterval(live.timer);
  if (on) {
    clearImagery();
    if (map.getZoom() > 8) map.setZoom(6);
    updateLive();
    live.timer = setInterval(updateLive, 5 * 60e3);
  } else {
    if (live.layer) live.layer.remove();
    live.layer = null; live.key = null;
    $('#live').innerHTML = '<span class="dot"></span> Live sky';
  }
}
$('#live').addEventListener('click', () => setLive(!live.on));
map.on('moveend', () => live.on && updateLive());

// ------------------------------------------------------------------ mobile sheet + startup

$('#grip').addEventListener('click', () => $('#panel').classList.toggle('tall'));
setInterval(() => current.scenes.length && renderList(), 60e3); // keep "x min ago" fresh

(function start() {
  const m = location.hash.match(/^#(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)/);
  if (m) go({ lat: +m[1], lon: +m[2], label: null });
})();
