"""Make the trimmed province file geo/idn_provinces.geojson from geoBoundaries.

Run once (the output is committed, so the daily job never downloads boundaries):
    python tools/prepare_boundaries.py path/to/geoBoundaries-IDN-ADM1_simplified.geojson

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


def trim(src: dict, tol: float, decimals: int) -> dict:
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
        iso = f["properties"]["shapeISO"]
        feats.append({"type": "Feature",
                      "properties": {"name": f["properties"]["shapeName"], "iso": iso, "island": ISLAND_OF[iso]},
                      "geometry": {"type": "MultiPolygon", "coordinates": out}})
    return {"type": "FeatureCollection", "features": feats}


if __name__ == "__main__":
    src = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    out = trim(src, TOLERANCE, DECIMALS)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8")
    n = sum(len(r) for f in out["features"] for p in f["geometry"]["coordinates"] for r in p)
    print(f"Wrote {OUT} ({OUT.stat().st_size / 1e6:.2f} MB, {len(out['features'])} provinces, {n} vertices)")
