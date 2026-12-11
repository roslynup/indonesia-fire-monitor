"""Make the trimmed boundary files in geo/ from geoBoundaries.

Run once (the outputs are committed, so the daily job never downloads boundaries):
    python tools/prepare_boundaries.py path/to/geoBoundaries-IDN-ADM1_simplified.geojson
    python tools/prepare_boundaries.py --adm2 path/to/geoBoundaries-IDN-ADM2_simplified.geojson

ADM2 (regencies/cities, used only in Python to name the regency of each hotspot):
https://www.geoboundaries.org/api/current/gbOpen/IDN/ADM2/ - source BPS (Statistics Indonesia), WFP and
OCHA ROAP, boundary year 2020, licensed CC BY 3.0 IGO.

Source: geoBoundaries gbOpen IDN ADM1 (https://www.geoboundaries.org/api/current/gbOpen/IDN/ADM1/),
"simplifiedGeometryGeoJSON" download. OpenStreetMap-derived, ODbL 1.0, boundary year 2017.
This script rounds coordinates and simplifies each ring further (Douglas-Peucker), keeping only
the province name, ISO code and island group.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from monitor import ISLAND_OF, simplify  # noqa: E402  (shared with the daily script)

OUT = ROOT / "geo" / "idn_provinces.geojson"
OUT_ADM2 = ROOT / "geo" / "idn_regencies.geojson"
TOLERANCE = 0.002  # degrees (~220 m); keeps borders accurate enough for province assignment
DECIMALS = 3       # ~110 m


def clean_ring(ring: list, tol: float, decimals: int) -> list | None:
    arr = simplify(np.asarray(ring, dtype=float), tol).round(decimals)
    arr = arr[np.r_[True, np.any(np.diff(arr, axis=0) != 0, axis=1)]]  # drop repeated points
    if len(arr) < 4:
        return None
    if not np.array_equal(arr[0], arr[-1]):
        arr = np.vstack([arr, arr[:1]])
    return arr.tolist()


def trim(src: dict, tol: float, decimals: int, adm2: bool = False) -> dict:
    feats = []
    for f in src["features"]:
        g = f["geometry"]
        polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
        out = []
        for poly in polys:
            outer = clean_ring(poly[0], tol, decimals)
            if outer is None:  # islet smaller than the tolerance
                continue
            holes = [h for h in (clean_ring(r, tol, decimals) for r in poly[1:]) if h]
            out.append([outer] + holes)
        if adm2:
            if out:
                feats.append({"type": "Feature", "properties": {"name": f["properties"]["shapeName"]},
                              "geometry": {"type": "MultiPolygon", "coordinates": out}})
            continue
        iso = f["properties"]["shapeISO"]
        feats.append({"type": "Feature",
                      "properties": {"name": f["properties"]["shapeName"], "iso": iso, "island": ISLAND_OF[iso]},
                      "geometry": {"type": "MultiPolygon", "coordinates": out}})
    return {"type": "FeatureCollection", "features": feats}


if __name__ == "__main__":
    adm2 = sys.argv[1] == "--adm2"
    src = json.loads(Path(sys.argv[-1]).read_text(encoding="utf-8"))
    out = trim(src, 0.003 if adm2 else TOLERANCE, DECIMALS, adm2)
    dest = OUT_ADM2 if adm2 else OUT
    dest.parent.mkdir(exist_ok=True)
    dest.write_text(json.dumps(out, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    n = sum(len(r) for f in out["features"] for p in f["geometry"]["coordinates"] for r in p)
    print(f"Wrote {dest} ({dest.stat().st_size / 1e6:.2f} MB, {len(out['features'])} features, {n} vertices)")
