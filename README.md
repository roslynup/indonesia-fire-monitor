# Indonesia Fire Monitor

Automated daily fire-hotspot report for all of Indonesia, by island group and province, built on free NASA satellite data.

**Live report:** https://roslynup.github.io/indonesia-fire-monitor/

## Problem

Land and peat fires return to Indonesia almost every dry season, in different provinces at different times. NASA FIRMS satellite hotspot data is free and near-real-time, but it arrives as raw CSV rows with coordinates only. It does not say which province a hotspot is in, so it is hard to see where activity is concentrated or to share a view of a single province.

## What this does

1. **Collects:** pulls the last 5 days of VIIRS (375 m) hotspots from three satellites (Suomi-NPP, NOAA-20, NOAA-21) for a box around Indonesia. Five days is the most the FIRMS area API accepts in one request.
2. **Assigns provinces:** each hotspot is matched to one of 34 provinces (`geo/idn_provinces.geojson`, from geoBoundaries) using a point-in-polygon test written in numpy. Hotspots outside every Indonesian province are dropped. This covers Malaysia, Brunei, Timor-Leste, Papua New Guinea, the Philippines and the open sea.
3. **Cleans:** standardises confidence labels (low / nominal / high), parses detection times (shown in WIB, UTC+7), and removes duplicates.
4. **Stores:** appends each run to `data/history.csv`, keeping the last 60 days. Once the history covers the previous 5 days, the page shows the change against that period.
5. **Publishes:** writes a single static page to `docs/` for GitHub Pages. It has no build step: the data is embedded as JSON, and the map is drawn with Leaflet 1.9.4. At national and island level, nearby hotspots are grouped into numbered clusters (Leaflet.markercluster 1.5.3). A selected province shows each hotspot as a small dot. Plain scrolling keeps scrolling the page; Ctrl + scroll (or pinch) zooms the map. An **Island → Province** selector zooms the map and swaps the headline, key numbers, explanation and table for that area. The table ranks provinces, or for a single province lists its busiest ~11 km areas, with Google Maps links. Each selection has a shareable URL (for example `#ID-RI` for Riau).
6. **Automates:** a GitHub Actions workflow runs every day at 08:00 WIB and commits the new report.

```
NASA FIRMS API ──► monitor.py ──► assign province (geoBoundaries) ──► clean ──► history.csv
                                    │
                                    └─► per-region headline, numbers, ranking ──► docs/index.html ──► GitHub Pages
          ▲
   GitHub Actions (daily cron)
```

## Tech

Python (pandas, numpy, requests) · Leaflet · GitHub Actions (scheduled CI) · GitHub Pages · NASA FIRMS API

## Setup

1. Get a free **MAP_KEY** from NASA FIRMS (FIRMS website → "API" → "MAP_KEY").
2. Run locally (Windows PowerShell shown; on Mac/Linux use `.venv/bin/python` and `export FIRMS_MAP_KEY=...`):
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   # Prompts for the key without saving it to a file or your shell history:
   $env:FIRMS_MAP_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'FIRMS MAP_KEY' -AsSecureString)).Password
   .\.venv\Scripts\python.exe src\monitor.py --days 5
   ```
   Open the page through a local server, because OpenStreetMap tiles refuse `file://` pages. Run `.\.venv\Scripts\python.exe -m http.server 8000 -d docs`, then open http://localhost:8000.
3. Offline test (no key needed): `python src/monitor.py --input tests/sample.csv`. This writes synthetic rows to `data/history.csv`. Delete `data/history.csv` before a real run.
4. Automate on GitHub:
   - Repo → Settings → Secrets and variables → Actions → New repository secret: `FIRMS_MAP_KEY`
   - Repo → Settings → Pages → Source: *Deploy from a branch*, branch `main`, folder `/docs`
   - Actions tab → "Daily hotspot report" → **Run workflow** for the first run

If FIRMS rejects a request (bad key, bad day range, outage), the script stops with an error instead of publishing an empty report, so a failed day shows up red in the Actions tab. Error messages never include the request URL, because the URL contains the key.

### Why the area API and not the country API

FIRMS also has a country endpoint (`/api/country/csv/{MAP_KEY}/{SOURCE}/IDN/{DAYS}`). When this project was built (December 2026), the FIRMS API page listed it as "Feature currently not available". The area endpoint with a box around Indonesia gives the same detections. Province assignment then removes the neighbouring countries.

## Limitations

- A hotspot is a thermal anomaly seen from orbit, not a confirmed land fire. It can also be an industrial gas flare, and thick cloud or smoke can hide real fires. **Field verification is required.**
- Province boundaries are geoBoundaries IDN ADM1, boundary year **2017**, simplified to about 200 m. A hotspot right on a border may be assigned to the wrong side. Hotspots offshore, or on islets lost in the simplification, are not counted.
- The boundaries predate the **2022 Papua split**: Central Papua, Highland Papua and South Papua are counted under "Papua", and Southwest Papua (2022) under "West Papua".
- All times are shown in WIB (UTC+7), including for central (WITA) and eastern (WIT) Indonesia.
- Hotspot counts depend on the season and on cloud cover, and the dry season differs between regions. Rainy months typically show few detections.
- ~11 km areas are for prioritising only, not for precise location.

## Roadmap

- [ ] Updated boundaries including the 2022 Papua provinces
- [ ] District (kabupaten) breakdown using ADM2 boundaries
- [ ] Overlay peatland and plantation concession maps
- [ ] Per-province trend charts from the running history

## Data & attribution

- Hotspot data: NASA FIRMS / LANCE (VIIRS). We acknowledge the use of data and imagery from LANCE FIRMS operated by NASA's Earth Science Data and Information System (ESDIS) with funding provided by NASA Headquarters.
- Province boundaries (`geo/idn_provinces.geojson`): [geoBoundaries](https://www.geoboundaries.org/) gbOpen IDN ADM1 (boundaryID IDN-ADM1-65028918, 34 provinces), derived from © OpenStreetMap contributors (via Wambacher) and licensed under the [Open Database License 1.0](https://opendatacommons.org/licenses/odbl/1-0/). Trimmed with `tools/prepare_boundaries.py` (rounded coordinates, Douglas-Peucker simplification). Citation: Runfola, D. et al. (2020) geoBoundaries: A global database of political administrative boundaries. *PLoS ONE* 15(4): e0231866.
- Map: [Leaflet](https://leafletjs.com); imagery by Esri (World Imagery); © OpenStreetMap contributors; NASA EOSDIS GIBS (VIIRS true colour).
- Background reading linked from the page: Global Forest Watch, WHO, FAO, NASA Earthdata.

`tests/sample.csv` is **synthetic** test data, not real detections. It includes a few points in Malaysia and Timor-Leste to check that they are dropped.
