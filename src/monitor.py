"""Indonesia Fire Monitor.

Pulls near-real-time fire hotspots for Indonesia from NASA FIRMS, assigns each one to a
province (geoBoundaries ADM1), keeps a running history, and publishes a one-page daily data
story to docs/ for GitHub Pages: headline, key numbers, a Leaflet map, a province ranking and an
Island -> Province selector that updates the page in the browser.

Usage:
    FIRMS_MAP_KEY=xxxx python src/monitor.py --days 5     # live data
    python src/monitor.py --input tests/sample.csv        # offline / test run
"""

from __future__ import annotations

import argparse
import html as htmllib
import io
import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
DOCS_DIR = ROOT / "docs"
HISTORY_CSV = DATA_DIR / "history.csv"
HISTORY_KEEP_DAYS = 60  # keeps the committed history file small; enough for period comparisons
REPO_URL = "https://github.com/roslynup/indonesia-fire-monitor"
# Link previews (Open Graph / Twitter cards). docs/og-image.jpg is a committed 1200x630 image served by Pages.
SITE_URL = "https://roslynup.github.io/indonesia-fire-monitor/"
OG_IMAGE = "og-image.jpg"
OG_TITLE = "Indonesia Fire Monitor"
OG_DESCRIPTION = ("Daily NASA satellite fire hotspots for every Indonesian province: map, rankings "
                  "and local context, updated at 08:00 WIB.")
OG_IMAGE_ALT = "Indonesia Fire Monitor: map of fire hotspot clusters across Indonesia on satellite imagery"

# Province outlines: geoBoundaries gbOpen IDN ADM1 (OpenStreetMap-derived, ODbL 1.0, boundary year 2017),
# trimmed by tools/prepare_boundaries.py.
PROVINCES_GEOJSON = ROOT / "geo" / "idn_provinces.geojson"
# Regencies/cities (kabupaten/kota): geoBoundaries gbOpen IDN ADM2 (BPS, WFP, OCHA ROAP; 2020; CC BY 3.0 IGO).
# Used only here in Python to name each hotspot's regency; the geometry is never sent to the page.
REGENCIES_GEOJSON = ROOT / "geo" / "idn_regencies.geojson"
GEOBOUNDARIES_URL = "https://www.geoboundaries.org/"

# FIRMS download. The FIRMS country endpoint is listed as "currently not available" on the API page,
# so we use the area endpoint with a box around Indonesia; points outside every Indonesian province
# (Malaysia, Brunei, Timor-Leste, Papua New Guinea, the Philippines, open sea) are then dropped.
IDN_BBOX = (94.5, -11.5, 141.5, 6.5)  # west, south, east, north
SOURCES = ["VIIRS_SNPP_NRT", "VIIRS_NOAA20_NRT", "VIIRS_NOAA21_NRT"]
FIRMS_URL = "https://firms.modaps.eosdis.nasa.gov/api/area/csv/{key}/{source}/{bbox}/{days}"
MAX_DAYS = 5  # the FIRMS area API accepts 1-5 days

GRID_DEG = 0.1  # ~11 km cells used to find clusters inside a province
KEEP_COLUMNS = ["latitude", "longitude", "acq_date", "acq_time", "satellite",
                "confidence", "frp", "daynight", "source"]

WIB = timezone(timedelta(hours=7), "WIB")  # fixed offset, no daylight saving
WIB_LABEL = "WIB (UTC+7)"
CONF_TEXT = {"high": "High", "nominal": "Medium", "low": "Low", "unknown": "Unknown"}
CONF_CODE = {"high": 0, "nominal": 1, "low": 2, "unknown": 2}
DOT_COLORS = {"high": "#ff3b30", "nominal": "#ff9f0a", "low": "#9aa4b2", "unknown": "#9aa4b2"}

# Island groups in display order, and the group of every province (by ISO 3166-2 code).
ISLANDS = ["Sumatra", "Java", "Kalimantan", "Sulawesi", "Bali & Nusa Tenggara", "Maluku", "Papua"]
ISLAND_OF = {
    **{f"ID-{c}": "Sumatra" for c in ["AC", "SU", "SB", "RI", "KR", "JA", "BE", "SS", "BB", "LA"]},
    **{f"ID-{c}": "Java" for c in ["BT", "JK", "JB", "JT", "YO", "JI"]},
    **{f"ID-{c}": "Kalimantan" for c in ["KB", "KT", "KS", "KI", "KU"]},
    **{f"ID-{c}": "Sulawesi" for c in ["SA", "GO", "ST", "SR", "SN", "SG"]},
    **{f"ID-{c}": "Bali & Nusa Tenggara" for c in ["BA", "NB", "NT"]},
    **{f"ID-{c}": "Maluku" for c in ["MA", "MU"]},
    **{f"ID-{c}": "Papua" for c in ["PA", "PB"]},
}

WHY_CARDS = [
    ("Causes",
     "Most fires in Indonesia are started by people, often to clear land. Drained peatland dries out in the "
     "dry season and burns easily, sometimes smouldering underground for weeks. Dry El Niño years make fires "
     "more likely.",
     "Global Forest Watch: fires", "https://www.globalforestwatch.org/topics/fires/"),
    ("Impacts",
     "Smoke from peat fires causes haze that harms breathing and health, sometimes far across borders. "
     "It closes schools, disrupts flights, and releases large amounts of carbon stored in the peat.",
     "WHO: wildfires and health", "https://www.who.int/health-topics/wildfires"),
    ("Prevention",
     "Widely recommended measures include keeping peatland wet, not using fire to clear land, "
     "and spotting fires early so they can be put out while they are still small.",
     "FAO: fire management", "https://www.fao.org/forestry/firemanagement/en/"),
]
FIRMS_FAQ = "https://www.earthdata.nasa.gov/data/tools/firms/faq"


# ---------------------------------------------------------------- fetch
def fetch_firms(map_key: str, days: int) -> pd.DataFrame:
    """Download hotspots from every VIIRS source and stack them.

    Stops with an error if FIRMS rejects a request (bad key, bad day range, outage),
    so a failed run never publishes an empty "0 hotspots" report. Error messages
    never include the request URL, because it contains the MAP_KEY.
    """
    bbox = ",".join(str(v) for v in IDN_BBOX)
    frames = []
    for source in SOURCES:
        url = FIRMS_URL.format(key=map_key, source=source, bbox=bbox, days=days)
        try:
            resp = requests.get(url, timeout=120)
        except requests.RequestException as exc:
            raise SystemExit(f"Could not reach NASA FIRMS for {source}: {type(exc).__name__}") from None
        text = resp.text.strip()
        if (resp.status_code != 200 or not text or text.lower().startswith(("invalid", "error"))
                or not text.startswith("latitude")):
            raise SystemExit(f"NASA FIRMS rejected {source} (HTTP {resp.status_code}): {text[:200]}")
        df = pd.read_csv(io.StringIO(text))
        df["source"] = source
        frames.append(df)
        print(f"[ok] {source}: {len(df)} rows")
    return pd.concat(frames, ignore_index=True)


# ---------------------------------------------------------------- weather
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
RAIN_MM = 5.0        # "significant rain" = at least this much in one day
RAIN_LOOKBACK = 30   # days of daily rainfall requested
COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]


def province_centre(feature: dict) -> tuple[float, float]:
    """Mean of the vertices of the province's largest polygon (lat, lon): a simple 'near the centre' point."""
    rings = max((p[0] for p in _polygons(feature)), key=len)
    return float(rings[:, 1].mean()), float(rings[:, 0].mean())


def fetch_weather(provinces: dict) -> dict:
    """Days since significant rain and current wind near each province centre, from Open-Meteo (one request).

    Never raises: on any problem it prints a warning and returns {}, so the page builds without weather.
    """
    isos = [ft["properties"]["iso"] for ft in provinces["features"]]
    centres = [province_centre(ft) for ft in provinces["features"]]
    params = {"latitude": ",".join(f"{c[0]:.3f}" for c in centres),
              "longitude": ",".join(f"{c[1]:.3f}" for c in centres),
              "daily": "precipitation_sum", "current": "wind_speed_10m,wind_direction_10m",
              "past_days": RAIN_LOOKBACK, "forecast_days": 1, "timezone": "Asia/Jakarta"}
    try:
        resp = requests.get(OPEN_METEO_URL, params=params, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        data = data if isinstance(data, list) else [data]
        out = {}
        for iso, d in zip(isos, data):
            days, rain = d["daily"]["time"], d["daily"]["precipitation_sum"]
            today = date.fromisoformat(days[-1])
            wet = [date.fromisoformat(t) for t, r in zip(days, rain) if r is not None and r >= RAIN_MM]
            cur = d.get("current", {})
            out[iso] = {"last_rain": wet[-1].isoformat() if wet else None,
                        "days_since_rain": (today - wet[-1]).days if wet else None,
                        "wind_kmh": cur.get("wind_speed_10m"), "wind_dir": cur.get("wind_direction_10m"),
                        "time": cur.get("time", "")}
        print(f"[ok] Open-Meteo weather for {len(out)} provinces")
        return out
    except Exception as exc:  # weather is optional context; never break the daily report
        print(f"[warn] Weather skipped (Open-Meteo): {type(exc).__name__}")
        return {}


def weather_html(w: dict | None) -> str:
    if not w:
        return ""
    if w["days_since_rain"] is None:
        rain = f"no day with {RAIN_MM:g} mm or more of rain in the past {RAIN_LOOKBACK} days"
    else:
        n = w["days_since_rain"]
        when = "today" if n == 0 else "yesterday" if n == 1 else f"{n} days ago"
        rain = f"last day with {RAIN_MM:g} mm or more of rain: <b>{when}</b> ({date.fromisoformat(w['last_rain']):%d %b})"
    wind = ""
    if w["wind_kmh"] is not None and w["wind_dir"] is not None:
        frm = COMPASS[round(w["wind_dir"] / 45) % 8]
        wind = f" · Wind now: <b>{w['wind_kmh']:.0f} km/h from the {frm}</b>"
    t = w["time"].replace("T", " ")
    return (f'<div class="wx"><span class="wx-h">Weather context, near the province centre</span>'
            f'<span>Rain: {rain}{wind}</span>'
            f'<span class="muted">Open-Meteo model data{(", " + t + " WIB") if t else ""}. '
            f'“Significant rain” here means {RAIN_MM:g} mm or more in one day.</span></div>')


# ---------------------------------------------------------------- clean
def clean(df: pd.DataFrame) -> pd.DataFrame:
    """Keep useful columns, normalise confidence, drop duplicates."""
    if df.empty:
        out = pd.DataFrame(columns=KEEP_COLUMNS + ["confidence_label"])
        out["detected_at"] = pd.Series(dtype="datetime64[ns, UTC]")
        return out
    df = df.copy()
    if "source" not in df:
        df["source"] = "UNKNOWN"
    df = df[[c for c in KEEP_COLUMNS if c in df.columns]]

    def label(v) -> str:
        s = str(v).strip().lower()
        if s in {"h", "high"}:
            return "high"
        if s in {"n", "nominal"}:
            return "nominal"
        if s in {"l", "low"}:
            return "low"
        try:
            n = float(s)
        except ValueError:
            return "unknown"
        return "high" if n >= 80 else "nominal" if n >= 30 else "low"

    df["confidence_label"] = df["confidence"].map(label)
    t = df["acq_time"].astype(int).astype(str).str.zfill(4)
    df["detected_at"] = pd.to_datetime(df["acq_date"].astype(str) + " " + t, format="%Y-%m-%d %H%M", utc=True)
    df = df.drop_duplicates(subset=["latitude", "longitude", "detected_at", "source"])
    return df.sort_values("detected_at").reset_index(drop=True)


# ---------------------------------------------------------------- provinces
def load_provinces() -> dict:
    return json.loads(PROVINCES_GEOJSON.read_text(encoding="utf-8"))


def _polygons(feature: dict) -> list[list[np.ndarray]]:
    """Every polygon of a feature as a list of rings (outer ring first, then holes)."""
    g = feature["geometry"]
    coords = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
    return [[np.asarray(ring, dtype=float) for ring in poly] for poly in coords]


def inside_feature(lon: np.ndarray, lat: np.ndarray, feature: dict) -> np.ndarray:
    """Vectorised even-odd ray casting; inside if inside any polygon of the feature (holes excluded)."""
    result = np.zeros(len(lon), dtype=bool)
    for rings in _polygons(feature):
        outer = rings[0]
        cand = ((lon >= outer[:, 0].min()) & (lon <= outer[:, 0].max())
                & (lat >= outer[:, 1].min()) & (lat <= outer[:, 1].max()) & ~result)
        idx = np.flatnonzero(cand)
        for chunk in np.array_split(idx, max(1, len(idx) // 2000 + 1)):
            if not len(chunk):
                continue
            x, y = lon[chunk][:, None], lat[chunk][:, None]
            crossings = np.zeros(len(chunk), dtype=int)
            for ring in rings:
                xi, yi = ring[:, 0], ring[:, 1]
                xj, yj = np.roll(xi, 1), np.roll(yi, 1)
                straddles = (yi > y) != (yj > y)
                with np.errstate(divide="ignore", invalid="ignore"):
                    x_cross = (xj - xi) * (y - yi) / (yj - yi) + xi
                crossings += (straddles & (x < x_cross)).sum(axis=1)
            result[chunk] |= crossings % 2 == 1
    return result


def feature_bbox(feature: dict) -> tuple[float, float, float, float]:
    pts = np.vstack([r for poly in _polygons(feature) for r in poly])
    return pts[:, 0].min(), pts[:, 1].min(), pts[:, 0].max(), pts[:, 1].max()


def assign_provinces(df: pd.DataFrame, provinces: dict) -> pd.DataFrame:
    """Add province name, ISO code and island group; drop hotspots outside every Indonesian province."""
    if df.empty:
        return df.assign(province=pd.Series(dtype=str), iso=pd.Series(dtype=str), island=pd.Series(dtype=str))
    lon, lat = df["longitude"].to_numpy(float), df["latitude"].to_numpy(float)
    iso = np.full(len(df), "", dtype=object)
    for ft in provinces["features"]:
        w, s, e, n = feature_bbox(ft)
        cand = np.flatnonzero((lon >= w) & (lon <= e) & (lat >= s) & (lat <= n) & (iso == ""))
        if len(cand):
            hit = inside_feature(lon[cand], lat[cand], ft)
            iso[cand[hit]] = ft["properties"]["iso"]
    names = {ft["properties"]["iso"]: ft["properties"]["name"] for ft in provinces["features"]}
    out = df.assign(iso=iso)
    out = out[out["iso"] != ""].copy()
    out["province"] = out["iso"].map(names)
    out["island"] = out["iso"].map(ISLAND_OF)
    return out.reset_index(drop=True)


def assign_regencies(df: pd.DataFrame) -> pd.DataFrame:
    """Add the regency/city name of each hotspot ("" if none matches, e.g. right on the coast)."""
    out = df.assign(regency="")
    if df.empty or not REGENCIES_GEOJSON.exists():
        return out
    regs = json.loads(REGENCIES_GEOJSON.read_text(encoding="utf-8"))
    lon, lat = df["longitude"].to_numpy(float), df["latitude"].to_numpy(float)
    name = np.full(len(df), "", dtype=object)
    for ft in regs["features"]:
        w, s, e, n = feature_bbox(ft)
        cand = np.flatnonzero((lon >= w) & (lon <= e) & (lat >= s) & (lat <= n) & (name == ""))
        if len(cand):
            name[cand[inside_feature(lon[cand], lat[cand], ft)]] = ft["properties"]["name"]
    out["regency"] = name
    return out


def regencies_html(sub: pd.DataFrame) -> str:
    """Top regencies/cities by hotspot count within one province."""
    if sub.empty or "regency" not in sub:
        return ""
    counts = sub["regency"].replace("", np.nan).dropna().value_counts().head(5)
    if counts.empty:
        return ""
    rows = "".join(f"<tr><td class='n'>{i}</td><td>{esc(n)}</td><td class='n'>{c:,}</td>"
                   f"<td class='n'>{round(c / len(sub) * 100)}%</td></tr>"
                   for i, (n, c) in enumerate(counts.items(), start=1))
    return ("<h3 class='sub-h'>Top regencies and cities</h3><div class='table-wrap'><table><thead><tr><th>#</th>"
            "<th>Regency / city</th><th>Hotspots</th><th>Share</th></tr></thead>"
            f"<tbody>{rows}</tbody></table></div><h3 class='sub-h'>Busiest ~11 km areas</h3>")


def simplify(ring: np.ndarray, tol: float) -> np.ndarray:
    """Douglas-Peucker on one ring (iterative, numpy per segment)."""
    if len(ring) <= 4:
        return ring
    keep = np.zeros(len(ring), dtype=bool)
    keep[0] = keep[-1] = True
    stack = [(0, len(ring) - 1)]
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        p, q = ring[a], ring[b]
        seg = ring[a + 1:b]
        d = q - p
        norm = np.hypot(*d)
        dist = (np.hypot(*(seg - p).T) if norm == 0
                else np.abs(d[0] * (seg[:, 1] - p[1]) - d[1] * (seg[:, 0] - p[0])) / norm)
        i = int(np.argmax(dist))
        if dist[i] > tol:
            m = a + 1 + i
            keep[m] = True
            stack += [(a, m), (m, b)]
    return ring[keep]


def outlines_for_page(provinces: dict, tol: float = 0.01) -> dict:
    """A lighter copy of the outlines for drawing on the page (outer rings only, ~1 km detail)."""
    feats = []
    for ft in provinces["features"]:
        polys = []
        for rings in _polygons(ft):
            r = simplify(rings[0], tol).round(2)
            if len(r) >= 4:
                polys.append([r.tolist()])
        feats.append({"type": "Feature", "properties": {"iso": ft["properties"]["iso"]},
                      "geometry": {"type": "MultiPolygon", "coordinates": polys}})
    return {"type": "FeatureCollection", "features": feats}


# ---------------------------------------------------------------- history
def update_history(new: pd.DataFrame, as_of: date) -> pd.DataFrame:
    """Append today's pull to the running history without duplicates; keep the last HISTORY_KEEP_DAYS days."""
    if HISTORY_CSV.exists():
        old = pd.read_csv(HISTORY_CSV)
        old["detected_at"] = pd.to_datetime(old["detected_at"], utc=True)
        all_rows = pd.concat([old, new], ignore_index=True) if not new.empty else old
    else:
        all_rows = new
    all_rows = all_rows.drop_duplicates(subset=["latitude", "longitude", "detected_at", "source"])
    if not all_rows.empty:
        all_rows = all_rows[wib_dates(all_rows) > as_of - timedelta(days=HISTORY_KEEP_DAYS)]
    all_rows = all_rows.sort_values("detected_at").reset_index(drop=True)
    DATA_DIR.mkdir(exist_ok=True)
    all_rows.to_csv(HISTORY_CSV, index=False)
    return all_rows


# ---------------------------------------------------------------- analyse
def wib_dates(df: pd.DataFrame) -> pd.Series:
    return df["detected_at"].dt.tz_convert(WIB).dt.date


def grid_cells(df: pd.DataFrame) -> pd.DataFrame:
    """~11 km grid cells with at least one hotspot, busiest first (ties: high-confidence, then intensity)."""
    cols = ["cell_lat", "cell_lon", "hotspots", "high_conf", "max_frp"]
    if df.empty:
        return pd.DataFrame(columns=cols)
    g = df.assign(cell_lat=(df["latitude"] // GRID_DEG) * GRID_DEG + GRID_DEG / 2,
                  cell_lon=(df["longitude"] // GRID_DEG) * GRID_DEG + GRID_DEG / 2)
    cells = (g.groupby(["cell_lat", "cell_lon"])
               .agg(hotspots=("latitude", "size"),
                    high_conf=("confidence_label", lambda s: int((s == "high").sum())),
                    max_frp=("frp", "max"))
               .reset_index())
    cells["cell_lat"] = cells["cell_lat"].round(2)
    cells["cell_lon"] = cells["cell_lon"].round(2)
    return cells.sort_values(["hotspots", "high_conf", "max_frp"], ascending=False).reset_index(drop=True)


def stats_of(df: pd.DataFrame) -> dict:
    conf = df["confidence_label"]
    return {"total": len(df),
            "high": int((conf == "high").sum()),
            "nominal": int((conf == "nominal").sum()),
            "low": int(conf.isin(["low", "unknown"]).sum())}


def province_table(df: pd.DataFrame) -> pd.DataFrame:
    """Hotspots per province with confidence counts, intensity and the busiest ~11 km area."""
    cols = ["province", "iso", "island", "hotspots", "high", "nominal", "low", "max_frp", "busiest_lat", "busiest_lon"]
    if df.empty:
        return pd.DataFrame(columns=cols)
    rows = []
    for (iso, name, island), g in df.groupby(["iso", "province", "island"]):
        s = stats_of(g)
        top = grid_cells(g).iloc[0]
        rows.append([name, iso, island, s["total"], s["high"], s["nominal"], s["low"],
                     round(float(g["frp"].max()), 1), top.cell_lat, top.cell_lon])
    return (pd.DataFrame(rows, columns=cols)
              .sort_values(["hotspots", "high", "max_frp"], ascending=False).reset_index(drop=True))


REPEAT_DEG = 0.01  # ~1 km spots for "repeat detection"


def repeat_flags(df: pd.DataFrame) -> pd.Series:
    """True where the same ~1 km spot (lat/lon rounded to 0.01°) was detected on 2+ different WIB days."""
    if df.empty:
        return pd.Series(dtype=bool)
    spot = (df["latitude"] / REPEAT_DEG).round().astype(int).astype(str) + ":" + \
           (df["longitude"] / REPEAT_DEG).round().astype(int).astype(str)
    n_days = pd.Series(wib_dates(df).values, index=df.index).groupby(spot).transform("nunique")
    return n_days >= 2


def daily_summary(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(columns=["date_wib", "total", "high", "nominal", "low"])
    daily = (df.assign(date_wib=wib_dates(df)).groupby(["date_wib", "confidence_label"]).size()
               .unstack(fill_value=0).reset_index())
    for col in ["high", "nominal", "low"]:
        if col not in daily:
            daily[col] = 0
    daily["total"] = daily[["high", "nominal", "low"]].sum(axis=1)
    return daily[["date_wib", "total", "high", "nominal", "low"]].sort_values("date_wib")


# ---------------------------------------------------------------- text helpers
def esc(s: str) -> str:
    return htmllib.escape(str(s))


def gmaps_url(lat: float, lon: float) -> str:
    return f"https://www.google.com/maps/search/?api=1&query={lat:.5f},{lon:.5f}"


def plain_coord(lat: float, lon: float) -> str:
    return f"{abs(lat):.2f}° {'N' if lat >= 0 else 'S'}, {abs(lon):.2f}° {'E' if lon >= 0 else 'W'}"


def plural(n: int, word: str) -> str:
    return f"{n:,} {word}" if n == 1 else f"{n:,} {word}s"


def fire(n: int) -> str:
    return f'<span class="fire">{n:,}</span>'


def headline(scope: str, name: str, total: int, days: int, top: dict | None) -> str:
    """scope: 'all' | 'island' | 'province'. `top` is the busiest province (all/island) or ~11 km cell (province)."""
    where = "across Indonesia" if scope == "all" else f"in {esc(name)}"
    if not total:
        return f"No fire hotspots detected {where} in the last {days} days"
    noun = "fire hotspot" if total == 1 else "fire hotspots"
    lead = f"{fire(total)} {noun} detected {where} in the last {days} days"
    if top is None or top["n"] < 3:  # no real concentration to point at
        return lead if total == 1 else lead + ", scattered with no clear cluster"
    if scope == "province":
        return lead + f", most clustered near {plain_coord(top['lat'], top['lon'])}"
    return lead + f", most in {esc(top['name'])} ({top['n']:,})"


def delta_text(cur: int, prev: int | None, days: int) -> str:
    if prev is None:
        return "No earlier period to compare yet"
    if prev == 0:
        return f"Same as previous {days} days" if cur == 0 else f"Up from 0 in previous {days} days"
    pct = round((cur - prev) / prev * 100)
    if pct == 0:
        return f"About the same as previous {days} days ({prev:,})"
    return f"{'▲' if pct > 0 else '▼'} {abs(pct)}% vs previous {days} days ({prev:,})"


def meaning(scope: str, name: str, s: dict, groups: pd.Series, prev: dict | None,
            counts: list[tuple[date, int]], days: int) -> list[str]:
    """2-3 plain sentences: concentration, confidence share, trend. No claims about causes.

    `groups` is hotspots per province (all/island) or per ~11 km cell (province), busiest first.
    """
    total, high = s["total"], s["high"]
    where = "Indonesia" if scope == "all" else name
    if not total:
        return [f"Satellites did not detect any hotspots in {esc(where)} in this period. "
                "That can mean a quiet spell, but thick cloud can also hide fires from the satellite."]
    out = []
    unit = "area" if scope == "province" else "province"
    unit_desc = "areas (each about 11 km across)" if scope == "province" else "provinces"
    n = len(groups)
    if total < 10:
        out.append(f"With only {plural(total, 'hotspot')}, there is no clear pattern yet.")
    elif n == 1:
        out.append(f"All hotspots fall in a single {unit}" + (" about 11 km across." if unit == "area" else "."))
    else:
        k = min(3, n - 1) if n <= 3 else 3
        share = round(groups.head(k).sum() / total * 100)
        tail = ("so activity is concentrated in a few places" if share >= 50 else
                "so activity is partly clustered" if share >= 25 else
                "so activity is spread across many places")
        out.append(f"Of the {n} {unit_desc} with at least one hotspot, the {k} busiest hold {share}% "
                   f"of all detections, {tail}.")
    if high == 0:
        out.append("None of the hotspots were high-confidence detections: all are weaker heat signals "
                   "that need more checking on the ground.")
    elif high == total:
        out.append("All hotspots were high-confidence, meaning the satellite saw a strong, clear heat signal.")
    else:
        out.append(f"{round(high / total * 100)}% of hotspots were high-confidence, meaning the satellite saw a "
                   "strong, clear heat signal; the rest are weaker signals that need more checking on the ground.")
    if prev is not None:
        p = prev["total"]
        if p == 0:
            out.append(f"There were no hotspots in the previous {days} days, so activity has picked up.")
        else:
            pct = round((total - p) / p * 100)
            if abs(pct) < 10:
                out.append(f"That is about the same as the previous {days} days ({p:,}).")
            else:
                out.append(f"That is {abs(pct)}% {'more' if pct > 0 else 'fewer'} than the previous {days} days "
                           f"({p:,}), so activity is {'rising' if pct > 0 else 'falling'}.")
    elif days >= 2:
        half = days // 2
        first = sum(c for _, c in counts[:half])
        last = sum(c for _, c in counts[-half:])
        trend = ("Daily counts were higher in the second half of the period than in the first" if last > first * 1.2
                 else "Daily counts were lower in the second half of the period than in the first" if last < first * 0.8
                 else "Daily counts were fairly steady across the period")
        out.append(f"{trend}; cloud cover also affects daily counts, so short-term changes should be read with care.")
    return out


# ---------------------------------------------------------------- HTML pieces
def sparkline(counts: list[tuple[date, int]]) -> str:
    w, h, gap = 168, 40, 4
    n = len(counts)
    bw = (w - gap * (n - 1)) / n
    top = max((c for _, c in counts), default=0) or 1
    bars = []
    for i, (day, c) in enumerate(counts):
        bh = max(2.0, c / top * (h - 2))
        bars.append(f'<rect class="{"" if c else "zero"}" x="{i * (bw + gap):.1f}" y="{h - bh:.1f}" '
                    f'width="{bw:.1f}" height="{bh:.1f}" rx="2"><title>{day:%d %b}: {c:,}</title></rect>')
    label = ", ".join(f"{d:%d %b} {c}" for d, c in counts)
    return (f'<svg class="spark" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" '
            f'aria-label="Hotspots per day: {label}">{"".join(bars)}</svg>'
            f'<div class="spark-cap">{counts[0][0]:%d %b} – {counts[-1][0]:%d %b}, per day ({WIB_LABEL})</div>')


def kpi(label: str, value: int, delta: str, extra: str = "") -> str:
    return (f'<div class="kpi"><div class="label">{label}</div><div class="num">{value:,}</div>'
            f'<div class="delta">{delta}</div>{extra}</div>')


def confidence_card(s: dict) -> str:
    """One card with the High / Medium / Low breakdown, so a zero never stands alone as a big number."""
    total = s["total"] or 1
    levels = (("high", "High"), ("nominal", "Medium"), ("low", "Low"))
    bar = "".join(f'<span style="width:{s[k] / total * 100:.1f}%;background:{DOT_COLORS[k]}"></span>'
                  for k, _ in levels if s[k])
    rows = "".join(f'<li><i class="dot" style="background:{DOT_COLORS[k]}"></i>{name}<b>{s[k]:,}</b></li>'
                   for k, name in levels)
    return (f'<div class="kpi"><div class="label">By detection confidence</div>'
            f'<div class="stack" role="img" aria-label="High {s["high"]}, medium {s["nominal"]}, '
            f'low {s["low"]}">{bar}</div><ul class="conf">{rows}</ul>'
            '<div class="delta">Medium and low are weaker signals that need more checking.</div></div>')


def ranking_html(prov: pd.DataFrame, total: int) -> str:
    if prov.empty:
        return "<p class='muted'>No hotspots in this selection, so nothing to rank.</p>"
    rows = "".join(
        f"<tr data-iso='{r.iso}'><td class='n'>{i}</td>"
        f"<td><button class='link' data-iso='{r.iso}'>{esc(r.province)}</button>"
        f"<div class='sub'>{esc(r.island)}</div></td>"
        f"<td class='n'>{r.hotspots:,}</td><td class='n'>{round(r.hotspots / total * 100)}%</td>"
        f"<td class='n'>{r.high:,}</td><td class='n'>{r.max_frp:.1f}</td>"
        f'<td><a class="btn" href="{gmaps_url(r.busiest_lat, r.busiest_lon)}" target="_blank" rel="noopener">'
        "Busiest area ↗</a></td></tr>"
        for i, r in enumerate(prov.itertuples(), start=1))
    return ("<div class='table-wrap'><table><thead><tr><th>#</th><th>Province</th><th>Hotspots</th><th>Share</th>"
            "<th>High confidence</th><th>Max intensity (MW)</th><th>Google Maps</th></tr></thead>"
            f"<tbody>{rows}</tbody></table></div>")


def cells_html(cells: pd.DataFrame) -> str:
    if cells.empty:
        return "<p class='muted'>No hotspots in this province, so no areas to check.</p>"
    rows = "".join(
        f"<tr><td class='n'>{i}</td><td class='n'>{r.cell_lat:.2f}, {r.cell_lon:.2f}</td>"
        f"<td class='n'>{r.hotspots:,}</td><td class='n'>{r.high_conf:,}</td><td class='n'>{r.max_frp:.1f}</td>"
        f'<td><a class="btn" href="{gmaps_url(r.cell_lat, r.cell_lon)}" target="_blank" rel="noopener">'
        "Google Maps ↗</a></td></tr>"
        for i, r in enumerate(cells.itertuples(), start=1))
    return ("<div class='table-wrap'><table><thead><tr><th>#</th><th>Centre coordinates</th><th>Hotspots</th>"
            "<th>High confidence</th><th>Max intensity (MW)</th><th>Google Maps</th></tr></thead>"
            f"<tbody>{rows}</tbody></table></div>")


# ---------------------------------------------------------------- regions
def build_regions(cur: pd.DataFrame, prev_df: pd.DataFrame | None, provinces: dict,
                  start: date, days: int, weather: dict | None = None) -> dict:
    """Pre-render headline, numbers, explanation and table for every selectable region."""
    feats = {ft["properties"]["iso"]: ft for ft in provinces["features"]}
    bboxes = {iso: feature_bbox(ft) for iso, ft in feats.items()}
    cd = wib_dates(cur) if not cur.empty else pd.Series(dtype=object)

    def union_bbox(isos):
        b = np.array([bboxes[i] for i in isos])
        return [round(b[:, 1].min(), 2), round(b[:, 0].min(), 2), round(b[:, 3].max(), 2), round(b[:, 2].max(), 2)]

    def region(scope: str, key: str, name: str, mask: pd.Series, isos: list[str]) -> dict:
        sub = cur[mask]
        s = stats_of(sub)
        sd = cd[mask] if len(cd) else cd
        counts = [(start + timedelta(days=i), int((sd == start + timedelta(days=i)).sum())) for i in range(days)]
        prev = None
        if prev_df is not None:
            pm = (prev_df["iso"].isin(isos)) if scope != "all" else pd.Series(True, index=prev_df.index)
            prev = stats_of(prev_df[pm])
        if scope == "province":
            cells = grid_cells(sub)
            groups = cells["hotspots"]
            top = ({"n": int(cells.iloc[0].hotspots), "lat": cells.iloc[0].cell_lat, "lon": cells.iloc[0].cell_lon}
                   if len(cells) else None)
            third = kpi("Areas with hotspots (~11 km)", len(cells),
                        delta_text(len(cells), None if prev is None else len(grid_cells(prev_df[prev_df["iso"] == key])), days),
                        f'<div class="delta">{"The 10 busiest are" if len(cells) > 10 else "All are"} listed below.</div>'
                        if len(cells) else "")
            table_title = f"Where to look first in {esc(name)}"
            table = regencies_html(sub) + cells_html(cells.head(10))
            note = ("The 10 areas with the most hotspots in this province (ties broken by high-confidence detections). "
                    "Each area is about 11 km across and the coordinates are its centre.")
        else:
            prov = province_table(sub)
            groups = prov["hotspots"]
            top = {"n": int(prov.iloc[0].hotspots), "name": prov.iloc[0].province} if len(prov) else None
            third = kpi("Provinces with hotspots", len(prov), f"of {len(isos)} provinces in "
                        + ("Indonesia" if scope == "all" else esc(name)),
                        f'<div class="delta">Busiest: {esc(top["name"])}</div>' if top else "")
            table_title = "Provinces ranked by hotspots" + ("" if scope == "all" else f" in {esc(name)}")
            table = ranking_html(prov, max(s["total"], 1))
            note = ("Click a province name to zoom to it. “Busiest area” opens Google Maps at the centre of the "
                    "~11 km area with the most hotspots in that province.")
        return {
            "scope": scope, "name": name, "bbox": union_bbox(isos),
            "headline": headline(scope, name, s["total"], days, top),
            "kpis": (kpi(f"Hotspots, last {days} days", s["total"],
                         delta_text(s["total"], prev["total"] if prev else None, days), sparkline(counts))
                     + confidence_card(s) + third),
            "meaning": "".join(f"<p>{t}</p>" for t in meaning(scope, name, s, groups, prev, counts, days)),
            "table_title": table_title, "table": table, "note": note,
            "weather": weather_html((weather or {}).get(key)) if scope == "province" else "",
        }

    all_isos = list(feats)
    regions = {"ALL": region("all", "ALL", "All Indonesia", pd.Series(True, index=cur.index), all_isos)}
    for isl in ISLANDS:
        isos = [i for i in all_isos if ISLAND_OF[i] == isl]
        regions[f"isl:{isl}"] = region("island", isl, isl, cur["island"] == isl, isos)
    for iso in all_isos:
        name = feats[iso]["properties"]["name"]
        regions[iso] = region("province", iso, name, cur["iso"] == iso, [iso])
    return regions


# ---------------------------------------------------------------- page
CSS = """
:root{--bg:#0a0f1a;--panel:#111a2b;--line:#1f2b40;--text:#e8ecf3;--muted:#97a3b8;--fire:#ff5a36}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--text);font-family:'Figtree',system-ui,-apple-system,sans-serif;
 line-height:1.6;-webkit-font-smoothing:antialiased;overflow-x:hidden}
a{color:var(--text)}
.wrap{max-width:1080px;margin:0 auto;padding:0 24px}
.fire{color:var(--fire)}
.muted{color:var(--muted)}
header{padding:56px 0 36px}
.eyebrow{font-size:13px;letter-spacing:.08em;text-transform:uppercase;color:var(--muted)}
.eyebrow b{color:var(--text);font-weight:600}
.picker{display:flex;flex-wrap:wrap;gap:12px;margin:22px 0 0}
.picker label{display:flex;flex-direction:column;gap:4px;font-size:12px;letter-spacing:.06em;text-transform:uppercase;
 color:var(--muted);min-width:0}
.picker select{font:inherit;font-size:16px;text-transform:none;letter-spacing:0;color:var(--text);background:var(--panel);
 border:1px solid #33425e;border-radius:12px;padding:10px 40px 10px 14px;min-width:220px;max-width:100%;appearance:none;
 background-image:linear-gradient(45deg,transparent 50%,var(--muted) 50%),linear-gradient(135deg,var(--muted) 50%,transparent 50%);
 background-position:calc(100% - 20px) 55%,calc(100% - 15px) 55%;background-size:5px 5px;background-repeat:no-repeat}
.picker select:focus{outline:2px solid #5b6f94;outline-offset:1px}
h1{font-size:clamp(28px,4.6vw,50px);line-height:1.12;font-weight:800;letter-spacing:-.02em;margin:22px 0 0;max-width:24ch}
.kpis{display:grid;grid-template-columns:repeat(3,1fr);gap:16px;margin:0 0 48px}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:22px 24px;min-width:0}
.kpi .label{color:var(--muted);font-size:14px}
.kpi .num{font-size:clamp(42px,6vw,60px);font-weight:800;color:var(--fire);line-height:1.05;margin:6px 0 8px;
 font-variant-numeric:tabular-nums}
.kpi .delta{font-size:13px;color:var(--muted)}
.spark{display:block;margin-top:14px;max-width:100%;height:auto}
.spark rect{fill:#51627f}.spark rect.zero{fill:#26324a}
.spark-cap{font-size:12px;color:var(--muted);margin-top:4px}
.stack{display:flex;height:12px;border-radius:6px;overflow:hidden;background:#26324a;margin:16px 0 12px}
.conf{list-style:none;padding:0;margin:0}
.conf li{display:flex;align-items:center;gap:10px;padding:3px 0;font-size:15px}
.conf li b{margin-left:auto;font-size:24px;font-weight:800;font-variant-numeric:tabular-nums}
section{margin:0 0 64px}
h2{font-size:clamp(22px,2.6vw,28px);font-weight:800;letter-spacing:-.01em;margin:0 0 18px}
.legend{display:flex;flex-wrap:wrap;gap:8px 22px;font-size:14px;color:var(--muted);margin:0 0 12px}
.legend span{display:inline-flex;align-items:center;gap:8px}
.legend i{display:inline-block}
.dot{width:11px;height:11px;border-radius:50%;display:inline-block}
.bline{width:22px;border-top:2px solid #e8ecf3;opacity:.6}
.bsel{width:22px;border-top:3px solid #ffffff}
.map-box{position:relative}
.wx{display:flex;flex-direction:column;gap:4px;background:var(--panel);border:1px solid var(--line);border-radius:16px;
 padding:16px 24px;margin:-32px 0 48px;font-size:15px}
.wx-h{font-size:14px;color:var(--muted)}.wx .muted{font-size:13px}
.pt-tools{display:flex;align-items:center;gap:14px;flex-wrap:wrap;margin:0 0 12px}
button.btn{font:inherit;font-size:13px;font-weight:600;color:var(--text);background:none;cursor:pointer}
#pt th button{font:inherit;color:inherit;background:none;border:0;padding:0;cursor:pointer;text-transform:inherit;letter-spacing:inherit}
#pt th button::after{content:" ↕";opacity:.4}
#pt th button.asc::after{content:" ↑";opacity:1}#pt th button.desc::after{content:" ↓";opacity:1}
.badge{display:inline-block;padding:1px 8px;border:1px solid #33425e;border-radius:999px;font-size:12px;color:var(--muted);white-space:nowrap}
.badge.rep{border-color:#9aa4b2;color:var(--text)}
#pt td{white-space:nowrap}
#map{width:100%;height:70vh;min-height:380px;border:1px solid var(--line);border-radius:16px;background:#05080f}
.leaflet-container{font-family:'Figtree',system-ui,sans-serif}
.map-hint{position:absolute;inset:0;z-index:1000;display:flex;align-items:center;justify-content:center;pointer-events:none;
 background:rgba(5,8,15,.55);color:#fff;font-size:18px;font-weight:600;border-radius:16px;opacity:0;transition:opacity .25s}
.map-hint.on{opacity:1}
.cl{display:flex;align-items:center;justify-content:center;border-radius:50%;background:rgba(17,26,43,.82);
 border:2px solid rgba(232,236,243,.75);color:#fff;font-weight:700;font-size:12px;font-variant-numeric:tabular-nums}
.leaflet-popup-content{font-size:13px;line-height:1.5}
.map-note{font-size:13px;color:var(--muted);margin:10px 0 0}
.lead p{font-size:clamp(17px,1.8vw,19px);max-width:62ch;margin:0 0 14px}
.table-wrap{overflow-x:auto;border:1px solid var(--line);border-radius:16px}
table{border-collapse:collapse;width:100%;font-size:15px}
th{font-size:12px;letter-spacing:.06em;text-transform:uppercase;color:var(--muted);font-weight:600;text-align:left;
 padding:12px 16px;background:var(--panel);border-bottom:1px solid var(--line);white-space:nowrap}
td{padding:12px 16px;border-bottom:1px solid var(--line)}
tr:last-child td{border-bottom:0}
td.n{font-variant-numeric:tabular-nums;white-space:nowrap}
td .sub{font-size:12px;color:var(--muted)}
.sub-h{font-size:17px;margin:22px 0 10px}.sub-h:first-child{margin-top:0}
button.link{font:inherit;color:var(--text);background:none;border:0;padding:0;text-decoration:underline;
 text-underline-offset:3px;cursor:pointer;text-align:left}
.btn{display:inline-block;padding:6px 14px;border:1px solid #33425e;border-radius:999px;text-decoration:none;
 font-size:13px;font-weight:600;white-space:nowrap}
.btn:hover{border-color:var(--muted);background:#16223a}
.note{font-size:14px;color:var(--muted);margin:12px 0 0;max-width:70ch}
.cards{display:grid;grid-template-columns:repeat(3,1fr);gap:16px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:24px;display:flex;flex-direction:column}
.card h3{font-size:18px;margin:0 0 8px}
.card p{color:var(--muted);margin:0 0 18px;flex:1}
.card a{font-weight:600;font-size:14px}
.pipe{list-style:none;padding:0;margin:0;display:flex;gap:32px}
.pipe li{flex:1;background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:18px 20px;position:relative}
.pipe li:not(:last-child)::after{content:"→";position:absolute;right:-25px;top:50%;transform:translateY(-50%);
 color:var(--muted);font-size:20px}
.pipe b{display:block;font-size:16px}
.pipe span{color:var(--muted);font-size:14px}
footer{border-top:1px solid var(--line);padding:36px 0 64px;color:var(--muted);font-size:14px}
footer .cols{display:grid;grid-template-columns:repeat(3,1fr);gap:28px}
footer h3{color:var(--text);font-size:15px;margin:0 0 6px}
footer p{margin:0 0 10px}
@media (max-width:860px){
 .pipe{flex-direction:column}
 .pipe li:not(:last-child)::after{content:"↓";right:auto;left:50%;top:auto;bottom:-29px;transform:translateX(-50%)}
}
@media (max-width:600px){
 .wrap{padding:0 16px}
 header{padding:32px 0 24px}
 .picker{flex-direction:column}
 .picker select{width:100%;min-width:0}
 .kpis,.cards,footer .cols{grid-template-columns:1fr}
 #map{height:62vh}
 td,th{padding:10px 12px}
}
"""

JS = """
const D = JSON.parse(document.getElementById('data').textContent);
const $ = id => document.getElementById(id);
const islandSel = $('island'), provSel = $('province');
const COLORS = ['#ff3b30', '#ff9f0a', '#9aa4b2'], CONF = ['High', 'Medium', 'Low'];

// Map: plain scroll keeps scrolling the page; Ctrl (or Cmd) + scroll zooms the map; pinch and +/- also zoom.
const map = L.map('map', {preferCanvas: true, scrollWheelZoom: true, wheelPxPerZoomLevel: 120});
const hint = $('map-hint'); let hintTimer;
document.querySelector('.map-box').addEventListener('wheel', e => {
  if (e.ctrlKey || e.metaKey) return;          // let Leaflet zoom (it also blocks browser page zoom)
  e.stopPropagation();                          // keep the event away from Leaflet; the page scrolls as usual
  hint.classList.add('on'); clearTimeout(hintTimer);
  hintTimer = setTimeout(() => hint.classList.remove('on'), 1200);
}, {capture: true, passive: true});
L.control.scale().addTo(map);
const esri = L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}', {
  maxZoom: 18, attribution: 'Tiles &copy; Esri &mdash; Source: Esri, Maxar, Earthstar Geographics, and the GIS User Community'}).addTo(map);
const osm = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
  maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'});
const gibs = L.tileLayer('https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/VIIRS_SNPP_CorrectedReflectance_TrueColor/default/' + D.gibs_date + '/GoogleMapsCompatible_Level9/{z}/{y}/{x}.jpg', {
  maxZoom: 12, maxNativeZoom: 9, attribution: 'Imagery: NASA EOSDIS GIBS / Worldview'});

const outlines = L.geoJSON(D.outlines, {
  attribution: 'Boundaries: <a href="https://www.geoboundaries.org/">geoBoundaries</a> (&copy; OpenStreetMap contributors, ODbL)',
  style: () => ({color: '#e8ecf3', weight: 1, opacity: .55, fill: false}), interactive: false}).addTo(map);
const byIso = {};
outlines.eachLayer(l => { byIso[l.feature.properties.iso] = l; });

// Clusters with counts at national/island zoom; individual small dots from province zoom (9) inwards.
const dots = L.markerClusterGroup({
  disableClusteringAtZoom: 9, maxClusterRadius: 45, chunkedLoading: true, showCoverageOnHover: false,
  spiderfyOnMaxZoom: false,
  iconCreateFunction: c => { const n = c.getChildCount(), s = n < 10 ? 26 : n < 100 ? 32 : n < 1000 ? 40 : 48;
    return L.divIcon({html: n.toLocaleString('en'), className: 'cl', iconSize: [s, s]}); }});
const R = L.canvas({padding: .5});
const badges = p => '<span class="badge">' + (p[6] === 'N' ? 'Night' : 'Day') + '</span>' +
  (p[7] ? ' <span class="badge rep">Repeat detection</span>' : '');
const regName = p => p[8] >= 0 ? D.regencies[p[8]] : '';
function makeDot(p) {  // p = [lat, lon, conf, frp, time, iso, D/N, repeat, regency]
  return L.circleMarker([p[0], p[1]], {renderer: R, radius: 3, color: COLORS[p[2]], fillColor: COLORS[p[2]],
    fillOpacity: .9, weight: .5})
   .bindPopup(() => '<b>Hotspot</b> · ' + (regName(p) ? regName(p) + ', ' : '') + D.names[p[5]] +
     '<br>Location: ' + p[0].toFixed(5) + ', ' + p[1].toFixed(5) +
     '<br>Detected: ' + p[4] + ' WIB (UTC+7)<br>Confidence: ' + CONF[p[2]] + '<br>Fire intensity (MW): ' + p[3] +
     '<br>Context: ' + badges(p) + (p[7] ? '<br><small>Repeated detections often indicate persistent fires, typical of peat fires.</small>' : '') +
     '<br><a href="https://www.google.com/maps/search/?api=1&query=' + p[0] + ',' + p[1] + '" target="_blank" rel="noopener">Open in Google Maps</a>');
}
// Province hotspot table: only the selected province's rows are rendered; the CSV is built in the browser.
let ptRows = [], ptKey = null, sortK = 't', sortDir = -1;
const SORT = {lat: p => p[0], lon: p => p[1], t: p => p[4], reg: p => regName(p), conf: p => -p[2], frp: p => p[3]};
function renderPT() {
  const f = SORT[sortK];
  ptRows.sort((a, b) => { const x = f(a), y = f(b); return (x < y ? -1 : x > y ? 1 : 0) * sortDir; });
  document.querySelectorAll('#pt th button').forEach(b => b.className = b.dataset.k === sortK ? (sortDir > 0 ? 'asc' : 'desc') : '');
  document.querySelector('#pt tbody').innerHTML = ptRows.map(p =>
    '<tr><td class="n">' + p[0].toFixed(5) + '</td><td class="n">' + p[1].toFixed(5) + '</td><td class="n">' + p[4] +
    '</td><td>' + (regName(p) || '–') + '</td><td>' + CONF[p[2]] + '</td><td class="n">' + p[3].toFixed(1) + '</td><td>' + badges(p) +
    '</td><td><a class="btn" href="https://www.google.com/maps/search/?api=1&query=' + p[0] + ',' + p[1] +
    '" target="_blank" rel="noopener">Google Maps ↗</a></td></tr>').join('');
}
function showPT(key) {
  const sec = $('pt-sec');
  if (!byIso[key]) { sec.hidden = true; ptKey = null; return; }
  ptKey = key; ptRows = D.points.filter(p => p[5] === key);
  $('pt-title').textContent = 'Hotspots in ' + D.names[key];
  $('pt-count').textContent = ptRows.length.toLocaleString('en') + (ptRows.length === 1 ? ' hotspot' : ' hotspots') + ', last ' + D.days + ' days';
  $('pt-csv').disabled = !ptRows.length;
  sec.hidden = false; renderPT();
}
document.querySelector('#pt thead').addEventListener('click', e => {
  const b = e.target.closest('button[data-k]'); if (!b) return;
  if (sortK === b.dataset.k) sortDir = -sortDir; else { sortK = b.dataset.k; sortDir = sortK === 'reg' ? 1 : -1; }
  renderPT();
});
$('pt-csv').addEventListener('click', () => {
  const q = v => /[",\\n]/.test(v) ? '"' + String(v).replace(/"/g, '""') + '"' : v;
  const lines = [['latitude', 'longitude', 'detected_wib', 'regency', 'province', 'confidence', 'intensity_mw', 'day_night', 'repeat_detection'].join(',')]
    .concat(ptRows.map(p => [p[0].toFixed(5), p[1].toFixed(5), p[4], q(regName(p)), q(D.names[p[5]]), CONF[p[2]], p[3],
      p[6] === 'N' ? 'night' : 'day', p[7] ? 'yes' : 'no'].join(',')));
  const url = URL.createObjectURL(new Blob([lines.join('\\n') + '\\n'], {type: 'text/csv'}));
  const a = Object.assign(document.createElement('a'), {href: url, download: 'hotspots_' + D.names[ptKey].replace(/\\W+/g, '_') + '_' + D.as_of + '.csv'});
  document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
});
dots.addLayers(D.points.map(makeDot));
// "Hotspots" overlay: the clusters for Indonesia / island views, the selected province's own dots otherwise.
const hotspots = L.layerGroup([dots]).addTo(map);
function showDots(key) {
  hotspots.clearLayers();
  hotspots.addLayer(byIso[key] ? L.layerGroup(D.points.filter(p => p[5] === key).map(makeDot)) : dots);
}
L.control.layers({'Satellite imagery (Esri)': esri, 'Street map (OpenStreetMap)': osm,
  ['NASA daily satellite image (' + D.gibs_date + ')']: gibs},
  {'Hotspots': hotspots, 'Province boundaries': outlines}, {collapsed: true}).addTo(map);

// Selector
function fillProvinces(island) {
  const list = D.provinces.filter(p => island === 'ALL' || p.island === island);
  provSel.innerHTML = '<option value="">' + (island === 'ALL' ? 'All provinces' : 'All of ' + island) + '</option>' +
    list.map(p => '<option value="' + p.iso + '">' + p.name + '</option>').join('');
}
let selected = null;
function show(key, fly) {
  const r = D.regions[key] || D.regions.ALL;
  $('headline').innerHTML = r.headline;
  $('kpis').innerHTML = r.kpis;
  $('weather').innerHTML = r.weather || '';
  $('meaning').innerHTML = r.meaning;
  $('table-title').innerHTML = r.table_title;
  $('table').innerHTML = r.table;
  $('table-note').textContent = r.note;
  if (selected) selected.setStyle({color: '#e8ecf3', weight: 1, opacity: .55});
  selected = byIso[key] || null;
  showDots(key);
  showPT(key);
  if (selected) { selected.setStyle({color: '#ffffff', weight: 3, opacity: 1}); selected.bringToFront(); }
  const b = r.bbox;
  if (fly) map.flyToBounds([[b[0], b[1]], [b[2], b[3]]], {padding: [20, 20], duration: .8});
  else map.fitBounds([[b[0], b[1]], [b[2], b[3]]], {padding: [20, 20]});
  history.replaceState(null, '', key === 'ALL' ? location.pathname : '#' + encodeURIComponent(key));
}
function current() { return provSel.value || (islandSel.value === 'ALL' ? 'ALL' : 'isl:' + islandSel.value); }
islandSel.addEventListener('change', () => { fillProvinces(islandSel.value); show(current(), true); });
provSel.addEventListener('change', () => show(current(), true));
$('table').addEventListener('click', e => {
  const b = e.target.closest('button[data-iso]'); if (!b) return;
  const iso = b.dataset.iso;
  islandSel.value = D.provinces.find(p => p.iso === iso).island; fillProvinces(islandSel.value);
  provSel.value = iso; show(iso, true);
  $('map').scrollIntoView({behavior: 'smooth', block: 'center'});
});
// Start from the URL hash if it names a region (shareable links), else all of Indonesia.
let start = decodeURIComponent(location.hash.slice(1));
if (!D.regions[start]) start = 'ALL';
if (start.startsWith('isl:')) { islandSel.value = start.slice(4); fillProvinces(islandSel.value); }
else if (start !== 'ALL') { const p = D.provinces.find(p => p.iso === start); islandSel.value = p.island; fillProvinces(p.island); provSel.value = start; }
else fillProvinces('ALL');
show(start, false);
"""


def write_report(cur: pd.DataFrame, history: pd.DataFrame, provinces: dict, as_of: date, days: int,
                 weather: dict | None = None) -> None:
    start = as_of - timedelta(days=days - 1)
    if not cur.empty:
        d = wib_dates(cur)
        cur = cur[(d >= start) & (d <= as_of)].reset_index(drop=True)

    # The previous period comes from the running history, only if the history reaches back that far.
    prev_start, prev_end = start - timedelta(days=days), start - timedelta(days=1)
    prev_df = None
    if not history.empty:
        hd = wib_dates(history)
        if hd.min() <= prev_start:
            prev_df = history[(hd >= prev_start) & (hd <= prev_end)]

    regions = build_regions(cur, prev_df, provinces, start, days, weather)
    prov_list = sorted(({"iso": ft["properties"]["iso"], "name": ft["properties"]["name"],
                         "island": ft["properties"]["island"]} for ft in provinces["features"]),
                       key=lambda p: (ISLANDS.index(p["island"]), p["name"]))
    names = {p["iso"]: p["name"] for p in prov_list}
    if not cur.empty:
        cur = cur.assign(repeat_detection=repeat_flags(cur).values,
                         detected_wib=cur["detected_at"].dt.tz_convert(WIB).dt.strftime("%Y-%m-%d %H:%M"))
        if "regency" not in cur:
            cur["regency"] = ""
    regencies = sorted({str(x) for x in cur.get("regency", []) if isinstance(x, str) and x})
    reg_idx = {n: i for i, n in enumerate(regencies)}
    # Point = [lat, lon, confidence code, intensity MW, time WIB, province ISO, D/N, repeat 0/1, regency index or -1]
    points = [[round(float(r.latitude), 5), round(float(r.longitude), 5), CONF_CODE[r.confidence_label],
               round(float(r.frp), 1), r.detected_wib, r.iso, "N" if str(r.daynight).upper() == "N" else "D",
               int(r.repeat_detection), reg_idx.get(r.regency, -1) if isinstance(r.regency, str) else -1]
              for r in cur.itertuples()] if not cur.empty else []
    gibs_date = str(cur["acq_date"].max()) if not cur.empty else as_of.isoformat()
    data = {"regions": regions, "provinces": prov_list, "names": names, "points": points, "regencies": regencies,
            "gibs_date": gibs_date, "days": days, "as_of": as_of.isoformat(), "outlines": outlines_for_page(provinces)}
    data_json = json.dumps(data, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")

    DOCS_DIR.mkdir(exist_ok=True)
    (DOCS_DIR / ".nojekyll").write_text("", encoding="utf-8")
    if not (DOCS_DIR / OG_IMAGE).exists():
        print(f"[warn] docs/{OG_IMAGE} is missing, so link previews will have no image")
    cols = ["latitude", "longitude", "detected_at", "detected_wib", "confidence_label", "frp", "daynight",
            "repeat_detection", "source", "regency", "province", "iso", "island"]
    cur.reindex(columns=cols).to_csv(DOCS_DIR / "hotspots_latest.csv", index=False)
    province_table(cur).to_csv(DOCS_DIR / "province_summary.csv", index=False)
    daily_summary(cur).to_csv(DOCS_DIR / "daily_summary.csv", index=False)

    r0 = regions["ALL"]
    island_opts = "".join(f'<option value="{esc(i)}">{esc(i)}</option>' for i in ISLANDS)
    updated = datetime.now(WIB).strftime("%d %b %Y, %H:%M")
    plain = r0["headline"].replace('<span class="fire">', "").replace("</span>", "")
    cards = "".join(
        f'<div class="card"><h3>{t}</h3><p>{body}</p>'
        f'<a href="{url}" target="_blank" rel="noopener">Learn more: {src} ↗</a></div>'
        for t, body, src, url in WHY_CARDS)

    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">
<meta name="description" content="{esc(plain)}. Daily satellite fire-hotspot report for Indonesia, by province.">
<title>Indonesia Fire Monitor</title>
<link rel="canonical" href="{SITE_URL}">
<meta property="og:type" content="website">
<meta property="og:site_name" content="{OG_TITLE}">
<meta property="og:title" content="{OG_TITLE}">
<meta property="og:description" content="{esc(OG_DESCRIPTION)}">
<meta property="og:url" content="{SITE_URL}">
<meta property="og:image" content="{SITE_URL}{OG_IMAGE}">
<meta property="og:image:secure_url" content="{SITE_URL}{OG_IMAGE}">
<meta property="og:image:type" content="image/jpeg">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="{esc(OG_IMAGE_ALT)}">
<meta property="og:locale" content="en_US">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{OG_TITLE}">
<meta name="twitter:description" content="{esc(OG_DESCRIPTION)}">
<meta name="twitter:image" content="{SITE_URL}{OG_IMAGE}">
<meta name="twitter:image:alt" content="{esc(OG_IMAGE_ALT)}">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Figtree:wght@400;600;800&display=swap" rel="stylesheet">
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" crossorigin="">
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/leaflet.markercluster/1.5.3/MarkerCluster.css" crossorigin="anonymous">
<style>{CSS}</style></head><body>
<div class="wrap">

<header>
 <div class="eyebrow"><b>Indonesia Fire Monitor</b> · Updated {updated} {WIB_LABEL}</div>
 <div class="picker" role="group" aria-label="Choose an area">
  <label>Island group<select id="island"><option value="ALL">All Indonesia</option>{island_opts}</select></label>
  <label>Province<select id="province"><option value="">All provinces</option></select></label>
 </div>
 <h1 id="headline" aria-live="polite">{r0["headline"]}</h1>
</header>

<div class="kpis" id="kpis">{r0["kpis"]}</div>
<div id="weather"></div>

<section aria-label="Map">
 <div class="legend">
  <span><i class="dot" style="background:{DOT_COLORS['high']}"></i>High confidence</span>
  <span><i class="dot" style="background:{DOT_COLORS['nominal']}"></i>Medium</span>
  <span><i class="dot" style="background:{DOT_COLORS['low']}"></i>Low</span>
  <span><i class="bline"></i>Province boundary</span>
  <span><i class="bsel"></i>Selected province</span>
 </div>
 <div class="map-box"><div id="map" role="region" aria-label="Map of fire hotspots in Indonesia"></div>
 <div class="map-hint" id="map-hint" aria-hidden="true">Use Ctrl + scroll to zoom the map</div></div>
 <p class="map-note">Circles with numbers group nearby hotspots; zoom in (Ctrl + scroll, pinch, or the + button)
 to see each one. Click a dot for details. Change the background or hide layers with the layers button in the
 top-right corner of the map. Times are shown in {WIB_LABEL} for all of Indonesia.</p>
</section>

<section id="pt-sec" hidden>
 <h2 id="pt-title">Hotspots in this province</h2>
 <div class="pt-tools"><button class="btn" id="pt-csv" type="button">Download CSV</button><span class="muted" id="pt-count"></span></div>
 <div class="table-wrap"><table id="pt"><thead><tr>
  <th><button data-k="lat">Latitude</button></th><th><button data-k="lon">Longitude</button></th>
  <th><button data-k="t">Date/time (WIB)</button></th><th><button data-k="reg">Regency</button></th>
  <th><button data-k="conf">Confidence</button></th><th><button data-k="frp">Intensity (MW)</button></th>
  <th>Context</th><th>Google Maps</th></tr></thead><tbody></tbody></table></div>
 <p class="note"><span class="badge">Day</span> / <span class="badge">Night</span>: whether the satellite passed over in
 daytime or at night (from the FIRMS data). <span class="badge rep">Repeat detection</span>: the same spot (about 1 km)
 was also detected on at least one other day in this period. Repeated detections often indicate persistent fires,
 typical of peat fires. Click a column heading to sort.</p>
</section>

<section class="lead">
 <h2>What this means</h2>
 <div id="meaning">{r0["meaning"]}</div>
</section>

<section>
 <h2 id="table-title">{r0["table_title"]}</h2>
 <div id="table">{r0["table"]}</div>
 <p class="note" id="table-note">{r0["note"]}</p>
 <p class="note">Fire intensity (fire radiative power) is the heat a fire gives off, in megawatts (MW): higher
 means a bigger or hotter fire.</p>
</section>

<section>
 <h2>Why it matters</h2>
 <div class="cards">{cards}</div>
</section>

<section>
 <h2>How this works</h2>
 <ol class="pipe">
  <li><b>NASA FIRMS</b><span>Satellites detect heat from fires (VIIRS sensors, 375 m detail)</span></li>
  <li><b>Python</b><span>Cleans the data and assigns each hotspot to a province</span></li>
  <li><b>GitHub Actions</b><span>Runs automatically every day at 08:00 WIB</span></li>
  <li><b>This page</b><span>Rebuilt and published on GitHub Pages</span></li>
 </ol>
</section>

</div>
<footer><div class="wrap cols">
 <div>
  <h3>What is a hotspot?</h3>
  <p>A spot about 375 m across that a satellite recorded as unusually hot as it passed overhead, around
  1–2 pm and 1–2 am local time. It usually marks an active fire, but it can also be another heat source,
  such as an industrial gas flare. <a href="{FIRMS_FAQ}" target="_blank" rel="noopener">NASA FIRMS FAQ ↗</a></p>
 </div>
 <div>
  <h3>Limitations</h3>
  <p>Thick cloud or smoke can hide fires, and small or short fires can be missed. Hotspots are assigned to
  provinces using simplified 2017 boundaries, so one right on a border may land on the wrong side, and
  hotspots offshore (for example gas flares at sea) are not counted. The boundaries predate the 2022 split of
  Papua into new provinces, so Papua and West Papua appear as their 2017 areas. Always check on the ground
  before acting.</p>
  <p>Download: <a href="hotspots_latest.csv">hotspots</a> · <a href="province_summary.csv">provinces</a> ·
  <a href="daily_summary.csv">daily summary</a></p>
 </div>
 <div>
  <h3>Data &amp; credits</h3>
  <p>Hotspots: NASA FIRMS / LANCE (VIIRS). We acknowledge the use of data and imagery from LANCE FIRMS operated
  by NASA's Earth Science Data and Information System (ESDIS) with funding provided by NASA Headquarters.</p>
  <p>Province boundaries: <a href="{GEOBOUNDARIES_URL}" target="_blank" rel="noopener">geoBoundaries</a>
  (Runfola et al. 2020, <i>PLoS ONE</i> 15(4): e0231866), Indonesia ADM1, from © OpenStreetMap contributors,
  ODbL 1.0. Regencies and cities: geoBoundaries Indonesia ADM2, from BPS (Statistics Indonesia), WFP and OCHA ROAP,
  CC BY 3.0 IGO.</p>
  <p><a href="https://open-meteo.com/" target="_blank" rel="noopener">Weather data by Open-Meteo.com</a>
  (CC BY 4.0), model data near each province centre.</p>
  <p>Map: <a href="https://leafletjs.com" target="_blank" rel="noopener">Leaflet</a>; imagery by Esri;
  © OpenStreetMap contributors; NASA EOSDIS GIBS.</p>
  <p><a href="{REPO_URL}" target="_blank" rel="noopener">Source code on GitHub ↗</a></p>
 </div>
</div></footer>
<script type="application/json" id="data">{data_json}</script>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js" crossorigin=""></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/leaflet.markercluster/1.5.3/leaflet.markercluster.js" crossorigin="anonymous"></script>
<script>{JS}</script>
</body></html>"""
    (DOCS_DIR / "index.html").write_text(page, encoding="utf-8")
    print(f"Page: {DOCS_DIR / 'index.html'} ({len(page) / 1e6:.2f} MB, {len(points)} points)")


# ---------------------------------------------------------------- main
def main() -> None:
    p = argparse.ArgumentParser(description="Indonesia Fire Monitor")
    p.add_argument("--days", type=int, default=int(os.getenv("DAYS", "5")),
                   help="Number of days to look back (1-5, the FIRMS area API limit)")
    p.add_argument("--input", help="Local CSV for an offline test run")
    p.add_argument("--weather", choices=["auto", "on", "off"], default="auto",
                   help="Fetch Open-Meteo weather context (auto: on for live runs, off with --input)")
    args = p.parse_args()
    days = max(1, min(args.days, MAX_DAYS))

    if args.input:
        raw = pd.read_csv(args.input)
    else:
        key = os.getenv("FIRMS_MAP_KEY")
        if not key:
            raise SystemExit("Set FIRMS_MAP_KEY first (see README).")
        raw = fetch_firms(key, days)

    provinces = load_provinces()
    cleaned = clean(raw)
    latest = assign_regencies(assign_provinces(cleaned, provinces))
    print(f"Inside Indonesian provinces: {len(latest)} of {len(cleaned)} hotspots in the download box")
    # Live runs end the period today (WIB); offline test files end at their last detection.
    as_of = wib_dates(latest).max() if args.input and not latest.empty else datetime.now(WIB).date()
    history = update_history(latest, as_of)
    use_weather = args.weather == "on" or (args.weather == "auto" and not args.input)
    weather = fetch_weather(provinces) if use_weather else {}
    write_report(latest, history, provinces, as_of, days, weather)
    print(f"Done: {len(latest)} hotspots")


if __name__ == "__main__":
    main()
