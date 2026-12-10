# Flood evidence: method and limits

`evidence_floods.py` measures how much a flood darkened the ground in Sentinel-1 radar images. It records the result with every input, date and setting used.

## What it measures

- **Data:** Sentinel-1 radiometrically terrain corrected backscatter (VV) from Microsoft Planetary Computer, in decibels.
- **After:** two passes on or after the flood's first observation in EONET, each picked from the passes whose images cover at least 80% of the outline (or the best-covering pass, if none covers that much):
  - **first:** the earliest such pass, nearest the flood's peak
  - **latest:** the most recent such pass, showing whether water remains

  When both are the same pass, it's measured once and the record lists both roles.
- **Before:** for each after-pass, up to four passes from its own orbit in the 90 days before the flood, ending three days before it, each covering at least half the outline. The script keeps their median.
- **Drop:** before minus after. Standing water is smooth and returns little signal, so flooded ground usually drops by several decibels.
- **Land context:** shares of ESA WorldCover 2021 land types inside the flood outline.
- **Grid:** 10 m pixels, coarser for large outlines (up to 60 m) so the grid stays at most 2048 pixels square. Coarse grids read the images' built-in reduced copies. Outlines larger than about 120 km are cropped around their center; passes are chosen by how well they cover the part measured, and the share measured is recorded.

## Coverage status

Every flood gets one of four statuses:

| Status | Meaning |
|---|---|
| `measured` | at least two passes before and one after, and half the outline readable in both |
| `waiting_for_pass` | no pass yet after the flood, which began 14 days ago or less |
| `cannot_say` | a reason is recorded: no pass after the flood, too few passes before it, or too little readable |
| `outside_coverage` | no Sentinel-1 pass over the outline in the window |

A low drop with `measured` means the radar saw little change. `cannot_say` means the radar can't answer.

## Why flooded area isn't reported

Before any result, the area figure was tested against flood maps made from other satellites:

- **Cutoff chosen on three maps** (Padidan, Pakistan, 2022; Ubon Ratchathani, Thailand, 2019): a drop of 3.0 dB agreed best, at F1 0.72 to 0.85 (1.0 is perfect).
- **Tested on a held-out map** (Attapeu, Laos, 2018, Radarsat-2): F1 0.29, and an area estimate four times the mapped area. That misses the bar set in advance (F1 0.5 or better, area within 50%).

So the page shows the change map and the median drop but no flooded area in hectares. Even on the training maps, the estimate ran 29% to 73% high.

The main cause is the season. In wet-season rice country, fields that fill with water in a normal year also darken in radar, so a 90-day "before" window catches the season as well as the flood. Comparing against the same weeks of earlier years would address this, and is a candidate for a later version.

## Other limits

- **Towns.** Mud and water between buildings barely change 10 m radar, so damage inside towns doesn't show. Agency maps from UNOSAT and Sentinel Asia (see `links.py`) are the source for that.
- **Steep terrain and dense forest** reduce what radar can see.
- **Revisit time.** Sentinel-1 passes over a given place every 6 to 12 days, and processed images can take days to appear. That is what `waiting_for_pass` reflects.
- **Outlines.** They come from GDACS through EONET. They vary in size and quality, and some arrive with latitude and longitude swapped; impossible pairs are swapped back.

## Records

- **Measurements:** `records/<YYYY-MM>/evidence.jsonl` and `coverage.jsonl`, one JSON line per measurement, only ever added to.
  - Each evidence line names its role in `after_pass` (`first`, `latest` or both). The current figure for a flood and role is the newest line that lists that role.
  - Each coverage line gives the date, orbit and status of both after-passes under `after_passes`.
- **Agency map links:** `records/<YYYY-MM>/links.jsonl`.
- **Images:** WebP images at most 384 pixels on the longest side, in `assets/evidence/<event id>/<after-pass date>/`. The full grid is averaged down, so single speckles soften; the red line is the flood outline. Records from 7 and 8 December point to earlier PNG versions.

## Sources

- Copernicus Sentinel-1 data, processed and served by Microsoft Planetary Computer
- ESA WorldCover 2021 (CC BY 4.0)
- Flood outlines from GDACS via NASA EONET
- Calibration maps from UNOSAT (UNITAR, via the Humanitarian Data Exchange) and from AIT Geoinformatics Center for Sentinel Asia (ALOS-2 data from JAXA)
