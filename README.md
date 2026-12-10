# Terra Motus

Floods and forest-clearing hotspots worldwide, each checked against satellite images and kept as dated records. Floods come from NASA EONET and are checked with Sentinel-1 radar. Hotspots come from the Global Nature Watch forest alerts and are checked with Sentinel-2 greenness. The page explains the link to infectious disease and issues no disease alerts.

Live at **https://curtishoffmann.com/terramotus/**

![Terra Motus social preview](assets/og-image.png)

## What it shows

- **Map and table.** Every current flood and forest-clearing hotspot on one world map and in one table with search, a hazard filter and sorting.
- **A page per flood.** The source agency, dates, radar status, and the first and latest radar passes after the flood, each with before, after and change images.
- **A page per hotspot.** Alerted area by day, the alert systems that detected it, and the Sentinel-2 check, with images or a plain-words reason when it can't say.
- **Method and limits.** [docs/flood-evidence.md](docs/flood-evidence.md) and [docs/forest-evidence.md](docs/forest-evidence.md).

The site is static HTML. It works without JavaScript and makes no requests to other sites. `assets/app.js` only adds search, filter and sorting.

## How it updates

| Workflow | When | Steps |
|---|---|---|
| `.github/workflows/refresh.yml` (floods) | Every 6 hours | `fetch_data.py` → `record_events.py` → `links.py` → `evidence_floods.py --new-passes-only` → `build.py --prune-images` |
| `.github/workflows/forest.yml` (forest) | Mondays 06:00 UTC | `hotspots.py` → `evidence_forest.py` → `build.py --prune-images` |

Each job commits only when something changed, as `github-actions[bot]`. A failed step commits nothing, and the next run tries again. Both jobs share one concurrency group, so they never push at the same time. Start either by hand with "Run workflow" in the Actions tab. GitHub pauses scheduled workflows after 60 days without a push by a person; re-enable them from the Actions tab if that happens.

**Key.** The forest job needs a free Global Nature Watch data key, stored as the repository secret `GFW_API_KEY`. The scripts read it from the environment or from `~/.config/terramotus/gfw-api-key`, and never print it.

## Records and replay

Every result is a line in `records/<YYYY-MM>/*.jsonl`, and lines are only ever added:

| File | One line per |
|---|---|
| `events.jsonl` | flood that is new or changed in EONET, plus the list of flood ids whenever it changes |
| `evidence.jsonl` | measurement (radar pass or Sentinel-2 check), with every input, setting and image path |
| `coverage.jsonl` | flood or hotspot per run, with its status and the reason when it can't say |
| `hotspots.jsonl` | hotspot per weekly run |
| `scans.jsonl` | weekly scan: data version, window, unreadable squares, system check |
| `links.jsonl` | published flood map found for a flood |

```bash
python3 asof.py 2026-12-09
```

`asof.py` rebuilds the whole site as it stood at the end of that day into `replay/2026-12-09/`, from the records alone. The live site keeps only the images its current pages use. Older images stay in git history.

## Running locally

```bash
pip install -r requirements-evidence.txt
python3 fetch_data.py && python3 record_events.py
python3 evidence_floods.py --new-passes-only
python3 hotspots.py && python3 evidence_forest.py
python3 build.py
```

`build.py`, `fetch_data.py`, `record_events.py`, `links.py`, `hotspots.py` and `asof.py` need only the Python standard library. The two evidence scripts need the pinned packages. Serve the folder with any static file server to view it.

## Repository layout

```
index.html, floods/, hotspots/     built pages (do not edit by hand)
build.py                           builds every page, sitemap.xml and llms.txt from the records
asof.py                            replays the site as of a past day
worldmap.py, src/world-land.txt    the map: Natural Earth land in the Equal Earth projection
fetch_data.py, record_events.py    EONET snapshot and the flood list in the records
links.py                           published flood maps (UNOSAT on HDX, Sentinel Asia)
evidence_floods.py                 Sentinel-1 radar check of each flood
hotspots.py                        weekly forest-clearing hotspots from Global Nature Watch
evidence_forest.py                 Sentinel-2 check of each hotspot
records/                           every result, dated, add-only
assets/evidence/                   current evidence images (WebP)
assets/styles.css, assets/app.js   style and the table script
data/                              current EONET snapshot and the square list for the forest scan
docs/                              method notes
.github/workflows/                 the two jobs
```

## Sources and licenses

- **Floods:** NASA EONET (events from GDACS).
- **Images:** Copernicus Sentinel-1 RTC and Sentinel-2 L2A, through Microsoft Planetary Computer.
- **Forest alerts:** Global Integrated Disturbance Alerts (UMD/GLAD and WUR, CC BY 4.0), through Global Nature Watch.
- **Forest masks:** JRC Global Forest Cover 2020; UMD tree cover 2000; SBTN Natural Lands Map v1.1.
- **Land cover:** ESA WorldCover 2021 (CC BY 4.0).
- **Map:** Natural Earth (public domain).

Code is released under the MIT License. Please credit the sources above when reusing the data.

Made by [Curtis Hoffmann](https://curtishoffmann.com/).
