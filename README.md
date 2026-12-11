# 🔥 Indonesia Fire Monitor

**A daily satellite fire-hotspot report for every Indonesian province, updated automatically from free NASA data.**

[![Live site](https://img.shields.io/badge/live%20site-roslynup.github.io-ff5a36?style=flat-square)](https://roslynup.github.io/indonesia-fire-monitor/)
[![Daily hotspot report](https://github.com/roslynup/indonesia-fire-monitor/actions/workflows/daily.yml/badge.svg)](https://github.com/roslynup/indonesia-fire-monitor/actions/workflows/daily.yml)
![Python 3.11](https://img.shields.io/badge/python-3.11-3776ab?style=flat-square)
![Data: NASA FIRMS](https://img.shields.io/badge/data-NASA%20FIRMS-0b3d91?style=flat-square)
[![License: MIT](https://img.shields.io/badge/license-MIT-97a3b8?style=flat-square)](LICENSE)

<p align="center">
  <a href="https://roslynup.github.io/indonesia-fire-monitor/">
    <img src="assets/demo.gif" width="600" alt="Choosing Sumatra, then Riau: the map zooms in and the headline and numbers update">
  </a>
</p>

<p align="center"><b><a href="https://roslynup.github.io/indonesia-fire-monitor/">→ Open the live site</a></b> · rebuilt every day at 08:00 WIB</p>

## Why this exists

Forest and land fires return to Indonesia in most dry seasons, especially where drained peatland dries out and burns, sometimes smouldering underground for weeks ([Global Forest Watch](https://www.globalforestwatch.org/topics/fires/)). Smoke from these fires causes haze that harms people's health, sometimes far across borders ([WHO](https://www.who.int/health-topics/wildfires)). Fire-management guidance stresses finding fires early, while they are still small enough to put out ([FAO](https://www.fao.org/forestry/firemanagement/en/)). NASA's FIRMS system already publishes satellite hotspots within hours ([NASA FIRMS FAQ](https://www.earthdata.nasa.gov/data/tools/firms/faq)). But it delivers raw coordinates, not provinces. This project turns them into a page anyone can read, province by province.

## What it shows

- **Indonesia-wide map** on satellite imagery. Hotspots are grouped into numbered clusters at national zoom and shown as small dots per province, coloured by detection confidence.
- **Island → Province dropdown** (Sumatra, Java, Kalimantan, Sulawesi, Bali & Nusa Tenggara, Maluku, Papua). The map zooms in, and the headline, key numbers and explanation update for that area. Each selection has a shareable link, for example `#ID-RI` for Riau.
- **Province ranking** by hotspot count, with a Google Maps link to each province's busiest ~11 km area.
- **Province hotspot table**: every hotspot with coordinates, time (WIB), regency, confidence and fire intensity. Columns are sortable, and **Download CSV** saves that province's rows.
- **Context badges**: *Day / Night* (from the satellite data) and *Repeat detection*, when the same ~1 km spot was seen on 2 or more days. Repeated detections often indicate persistent fires, typical of peat fires.
- **Regencies**: the regency or city (kabupaten/kota) of every hotspot, plus a top-5 list per province.
- **Weather context** near each province centre: days since the last day with 5 mm or more of rain, and the current wind.
- A plain-language **"What this means"** summary, mobile-friendly layout, and downloadable CSVs.

| Province selected (Riau) | Phone (375 px) |
|---|---|
| <img src="assets/screenshot-province.png" width="430" alt="Riau selected: key numbers, weather box, zoomed map and the province hotspot table"> | <img src="assets/screenshot-mobile.png" width="380" alt="The page at phone width: headline and numbers, and the zoomed Riau map with its hotspot table"> |

<details>
<summary>Desktop overview (All Indonesia)</summary>

<img src="assets/screenshot-desktop.png" width="800" alt="Headline, key number cards and the Indonesia-wide map with hotspot clusters">
</details>

## How it works

```mermaid
flowchart LR
    A["NASA FIRMS API<br/>VIIRS hotspots, last 5 days"] --> B["Python · src/monitor.py<br/>clean · assign province & regency<br/>repeat detection · weather (Open-Meteo)"]
    B --> C["GitHub Actions<br/>daily 01:00 UTC / 08:00 WIB"]
    C --> D["docs/index.html<br/>static page + embedded data"]
    D --> E["GitHub Pages<br/>live site"]
```

1. **Collect:** the last 5 days of VIIRS (375 m) hotspots from three satellites (Suomi-NPP, NOAA-20, NOAA-21), for a box around Indonesia. Five days is the most the FIRMS area API accepts in one request.
2. **Assign provinces and regencies:** a point-in-polygon test written in numpy matches each hotspot to one of 34 provinces (`geo/idn_provinces.geojson`) and to its regency (`geo/idn_regencies.geojson`, used in Python only). Hotspots outside every Indonesian province are dropped. This removes Malaysia, Brunei, Timor-Leste, Papua New Guinea, the Philippines and the open sea.
3. **Clean and enrich:** standardises confidence (low / nominal / high), converts times to WIB (UTC+7), removes duplicates, and flags repeat detections. One Open-Meteo request per run adds weather context; if it fails, the page builds without it.
4. **Store:** appends each run to `data/history.csv`, keeping 60 days, so the page can compare with the previous 5 days once the history reaches back that far.
5. **Publish:** writes a single static page to `docs/`, with no build step: data embedded as JSON, maps drawn with Leaflet 1.9.4 and Leaflet.markercluster 1.5.3. Plain scrolling scrolls the page; Ctrl + scroll or pinch zooms the map.
6. **Automate:** a GitHub Actions workflow runs every day at 08:00 WIB and commits the new report.

If FIRMS rejects a request (bad key, bad day range, outage), the script stops with an error instead of publishing an empty report, so a failed day shows up red in the Actions tab. Error messages never include the request URL, because the URL contains the key.

**Tech:** Python (pandas, numpy, requests) · Leaflet + Leaflet.markercluster · Open-Meteo API · GitHub Actions · GitHub Pages · NASA FIRMS API

<details>
<summary>Why the area API and not the country API</summary>

FIRMS also has a country endpoint (`/api/country/csv/{MAP_KEY}/{SOURCE}/IDN/{DAYS}`). When this project was built (December 2026), the FIRMS API page listed it as "Feature currently not available". The area endpoint with a box around Indonesia gives the same detections, and province assignment then removes the neighbouring countries.
</details>

## Run it yourself

1. **Get a free NASA FIRMS MAP_KEY** on the FIRMS website (API → MAP_KEY).
2. **Create a virtual environment and install** (Windows PowerShell shown; on Mac/Linux use `.venv/bin/python`):
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
3. **Run with live data.** The first line prompts for the key without saving it to a file or your shell history (on Mac/Linux: `export FIRMS_MAP_KEY=...`):
   ```powershell
   $env:FIRMS_MAP_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'FIRMS MAP_KEY' -AsSecureString)).Password
   .\.venv\Scripts\python.exe src\monitor.py --days 5
   ```
4. **View the page** through a local server (OpenStreetMap tiles refuse `file://` pages), then open http://localhost:8000:
   ```powershell
   .\.venv\Scripts\python.exe -m http.server 8000 -d docs
   ```
5. **Offline test (no key):** `python src/monitor.py --input tests/sample.csv`. It uses synthetic data and skips weather unless you add `--weather on`. It writes to `data/history.csv`, so delete that file before a real run.
6. **Automate on GitHub:**
   - Settings → Secrets and variables → Actions → New repository secret `FIRMS_MAP_KEY`
   - Settings → Pages → Source: *Deploy from a branch*, branch `main`, folder `/docs`
   - Actions → "Daily hotspot report" → **Run workflow** for the first run

## Limitations

- A hotspot is a thermal anomaly seen from orbit, not a confirmed land fire. It can also be an industrial gas flare, and thick cloud or smoke can hide real fires. **Field verification is required.**
- Province boundaries use the **34 provinces** in geoBoundaries ADM1 (boundary year 2017, simplified to about 200 m). A hotspot right on a border may be assigned to the wrong side. Hotspots offshore, or on islets lost in the simplification, are not counted.
- The boundaries predate the **2022 Papua split**: Central Papua, Highland Papua and South Papua are counted under "Papua", and Southwest Papua under "West Papua".
- Regency names come from a different, 2020 dataset (BPS/WFP/OCHA). Near borders, the regency and the province can disagree, and regencies created after 2020 are not listed separately.
- All times are shown in WIB (UTC+7), including for central (WITA) and eastern (WIT) Indonesia.
- Hotspot counts depend on the season and on cloud cover, and the dry season differs between regions. Rainy months typically show few detections.
- Weather is modelled data (Open-Meteo) for one point near each province's centre. Large provinces can have very different rain and wind elsewhere.
- "Repeat detection" uses a simple ~1 km rounding, so two nearby fires can count as one spot, and a spot on a grid edge can be missed.
- ~11 km areas are for prioritising only, not for precise location.

## Roadmap

- [ ] Land context per hotspot: peatland yes/no and land cover type (ESA WorldCover, CC BY 4.0). Skipped for now because WorldCover is a 10 m global raster and sampling it country-wide was too heavy for this version.
- [ ] Updated boundaries including the 2022 Papua provinces
- [ ] Regency-level map layer and rankings (regency names per hotspot are already done)
- [ ] Overlay peatland maps
- [ ] Per-province trend charts from the running history

## Data sources and credits

- **Hotspots:** NASA FIRMS / LANCE (VIIRS). We acknowledge the use of data and imagery from LANCE FIRMS operated by NASA's Earth Science Data and Information System (ESDIS) with funding provided by NASA Headquarters.
- **Province boundaries** (`geo/idn_provinces.geojson`): [geoBoundaries](https://www.geoboundaries.org/) gbOpen IDN ADM1 (boundaryID IDN-ADM1-65028918, 34 provinces), derived from © OpenStreetMap contributors (via Wambacher), licensed under the [Open Database License 1.0](https://opendatacommons.org/licenses/odbl/1-0/). Trimmed with `tools/prepare_boundaries.py` (rounded coordinates, Douglas-Peucker simplification).
- **Regencies and cities** (`geo/idn_regencies.geojson`): [geoBoundaries](https://www.geoboundaries.org/) gbOpen IDN ADM2 (boundaryID IDN-ADM2-22746128, 519 units, boundary year 2020), source BPS (Statistics Indonesia), World Food Programme and OCHA ROAP, licensed [CC BY 3.0 IGO](https://creativecommons.org/licenses/by/3.0/igo/). Trimmed with `tools/prepare_boundaries.py --adm2`.
- geoBoundaries citation: Runfola, D. et al. (2020) geoBoundaries: A global database of political administrative boundaries. *PLoS ONE* 15(4): e0231866.
- **Weather:** [Weather data by Open-Meteo.com](https://open-meteo.com/), CC BY 4.0 (free API for non-commercial use).
- **Map:** [Leaflet](https://leafletjs.com) and Leaflet.markercluster; imagery by Esri (World Imagery); © OpenStreetMap contributors; NASA EOSDIS GIBS (VIIRS true colour).
- **Background reading** linked from the page: Global Forest Watch, WHO, FAO, NASA Earthdata.
- Screenshots in `assets/` show the live site on 11 Dec 2026. `tests/sample.csv` is **synthetic** test data, not real detections. It includes a few points in Malaysia and Timor-Leste to check that they are dropped.

## License

The code is released under the [MIT License](LICENSE). The data keeps its own licences, listed under *Data sources and credits*: the province boundaries are ODbL 1.0, the regency boundaries CC BY 3.0 IGO, and the weather data CC BY 4.0. NASA FIRMS data and the map imagery carry their providers' terms.

## About

Built by **Habib Syahrul Ramadhan** · [LinkedIn](https://www.linkedin.com/in/habibsyahrul)
