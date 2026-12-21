# Forest clearing: method and limits

Terra Motus tracks forest clearing in two parts. `hotspots.py` finds the places where forest-clearing alerts concentrate each week. `evidence_forest.py` then checks each place in Sentinel-2 images. Both record every input, date and setting they used.

## Why forest clearing is on the map

Clearing tropical forest changes how people, animals, insects and pathogens meet.

- **Malaria:** across 795 Amazon municipalities from 2003 to 2015, a 10% rise in deforestation was followed by a 3.3% rise in malaria incidence (MacDonald and Mordecai 2019, [doi:10.1073/pnas.1905315116](https://doi.org/10.1073/pnas.1905315116)).
- **Ebola:** outbreaks along the edge of the African rainforest were associated with loss of closed forest in the previous two years (Olivero et al. 2017, [doi:10.1038/s41598-017-14727-9](https://doi.org/10.1038/s41598-017-14727-9)).
- **Spillover in general:** a model of pathogen transmission between wildlife and people put the highest spillover risk at intermediate levels of habitat loss, while forest is still being broken up (Faust et al. 2018, [doi:10.1111/ele.12904](https://doi.org/10.1111/ele.12904)).

These studies link clearing to risk at the scale of regions and years. A hotspot on this page is a place where that kind of change is happening now. It says nothing about disease there.

## Finding hotspots (`hotspots.py`, method `alert_hotspots`, version 4)

- **Alerts:** Global Integrated Disturbance Alerts (`gfw_integrated_dist_alerts`) from Global Nature Watch, which combine DIST-ALERT, GLAD-L, GLAD-S2 and RADD. They are daily, 10 m and CC BY 4.0. Reading them needs a free data key.
- **Window:** the 28 days ending on the data version's date.
- **Alerts counted:** all five of these must hold:
  - confidence high or highest
  - inside JRC Global Forest Cover 2020
  - at least 50% tree cover in 2000 (University of Maryland)
  - seen by at least one forest system (GLAD-L, GLAD-S2 or RADD) in the window
  - inside natural forest in the SBTN Natural Forests map (class 1)
- **Why each filter:**
  - The tree-cover floor keeps out woodland and savanna fires.
  - The forest-system rule keeps out places flagged only by DIST-ALERT, which in the first worldwide test were all fire, logging or leaf fall.
  - The natural-forest rule keeps out timber plantation harvests, such as those in South Africa and Eswatini.
  - In practice, these rules limit hotspots to the tropics, where the forest systems run.
- **Square list:** the first step reads only 5-degree squares that had any alert in the forest mask during the past year, listed in `data/alert-squares.json`. The list is rebuilt every 92 days.
- **Scan:** squares of 5 degrees worldwide, then 1 degree inside the busiest, then 0.1 degree (about 11 km) inside the busiest of those. Touching 0.1-degree squares with at least 5 ha each join into one place, and a place needs 10 ha. Each of four regions lists its 20 busiest places.
- **Gaps:** the service fails on some squares. A failed square is read again as smaller squares, the readable parts count, and the parts still unreadable are recorded in the scan record.
- **System check:** each run totals what each forest system saw in each region. A region is marked when a system that saw at least 1,000 ha there in any run of the last 56 days now sees less than a fifth of that. Its hotspots then list the system under `missing_systems`.
  - On 9 December 2026, GLAD-L for Asia and the Pacific returned nothing for all of 2026. A day earlier it had returned 706 ha for one square of central Kalimantan.
  - Runs from before the check count as a lower bound: the sum over their hotspots.
- **Ids:** a hotspot keeps its id while it shares squares with a hotspot whose last alert falls inside the window.

## Checking a hotspot (`evidence_forest.py`, method `ndvi_drop`, version 2)

- **Place:** the hotspot's busiest 0.1-degree square, on a 10 m grid.
- **Alerted pixels:** the pixels counted by the hotspot rule, each with its own alert date, read from the alert service. All alert pixels of any kind in the window are read too, to keep them out of the comparison.
- **Images:** Sentinel-2 L2A from Microsoft Planetary Computer, no key.
  - Clear pixels are those the scene classification marks as vegetation or bare ground.
  - Each 1 km block must also pass a haze test: the darkest tenth of its canopy pixels must have blue reflectance under 0.03. Canopy is dark in blue, while thin cloud and smoke brighten it. In after images, canopy means pixels that were forest in the before images, however green they look now, since heavy haze lowers greenness too. Blocks with too few canopy pixels, such as bare dry-season ground, aren't judged. Version 1 relied on the scene classification alone, which let haze through.
  - Reflectance is corrected for the +1000 offset that images from processing baseline 04.00 (2022) onward carry. Without the correction, forest greenness reads about 0.3 too low.
- **Before:** up to four of the clearest days from the same season a year earlier, from 30 days before the first alert to 30 days after the check, both minus 365 days. The median NDVI.
  - Dry season is compared with dry season and wet with wet. Version 1 used 120 to 30 days before the first alert, which in Zambia and Madagascar compared bare dry-season trees with the first rains.
  - If the same season has no clear day, the check falls back to 120 to 30 days before the first alert, and the record says `"before_baseline": "recent"`.
  - Ground cleared between a year ago and the alert, without an alert of its own, would show as a drop here too.
- **After:** up to six of the clearest days after the first alert. An alerted pixel uses only clear observations dated after its own alert.
- **Comparison forest:** pixels that meet all three conditions:
  - before NDVI of at least 0.6
  - no alert of any kind within 30 m
  - in the same or a neighboring 1 km block as the counted alerts
- **Result:** the mean NDVI drop on the alerted pixels, minus the mean drop on the comparison forest.
  - The comparison removes change that affects the whole scene, such as haze, smoke or the season.
  - Step 3 set the pass mark before any result: at least 80% of measured hotspots should show an excess drop of 0.10 or more.

### Status

| Status | Meaning |
|---|---|
| `measured` | at least 100 alerted pixels and 1,000 comparison pixels clear both before and after |
| `cannot_say` | a reason is recorded: no clear day since the first alert, too few clear pixels, or a reading failure |
| `outside_coverage` | no Sentinel-2 scene over the square in the before window |

## First result (9 December 2026, version 1)

- **Pass mark 1, missed:** 38 of 51 measured hotspots (75%) showed an excess drop of 0.10 or more. The mark, set in advance, was 80%.
  - The page therefore shows hotspots as alerts. The Sentinel-2 result appears beside each one as supporting evidence, not as confirmation.
- **Pass mark 2, met:** all 54 hotspots got a status. 51 were `measured` and 3 `cannot_say`.
- **Pass mark 3, missed:** the hotspot run and this check together took 39 minutes, over the 30-minute mark.
- **Ten of the 13 misses fell in two groups:**
  - **Seasonal dry forest:** four squares in Zambia and one in southwest Madagascar. The before images come from the dry season, when the trees are bare or burned. After the rains began, the nearby forest gained greenness, so the comparison was not like for like.
  - **Haze and thin cloud:** three squares in Pará and Amazonas and two in Papua New Guinea. The scene classification let thin cloud and smoke through as clear ground, so the nearby forest also lost 0.17 to 0.41.
  - **The other three:** one each in Colombia's Chocó and on the Liberia border, where neither the alerts nor the nearby forest changed much, and one in Papua New Guinea that missed by 0.01.

Version 2 answers these two groups. To keep the test fair, it is scored on the next weekly run with the same marks, not on these hotspots.

## Scored result (14 December 2026, version 2)

The first scheduled weekly run scored version 2 with the same marks. The window was 17 November to 14 December, with alert data version v20261214.1.

- **Pass mark 1, met:** 30 of 34 measured hotspots (88%) showed an excess drop of 0.10 or more, against the 80% set in advance.
- **Pass mark 2, met:** all 51 hotspots got a status. 34 were `measured` and 17 `cannot_say`: 15 had too few alerted pixels clear of cloud and haze, and 2 too few clear pixels of nearby forest.
- **Caveat:** many of these places were already hotspots in the week the fixes were designed, since clearing often continues for weeks in the same place.

## Limits

- **Causes:** the alerts catch any loss of tree cover, natural or human-caused. Global Nature Watch advises against using them for area totals or trends, so records call the figure "alerted area".
- **Clouds:** tropical forests are often under cloud, so a new hotspot may stay `cannot_say` for weeks. Places with clearer skies get checked first.
- **Haze and smoke:** the haze test drops hazy blocks, so in the burning season more hotspots get `cannot_say`. Light haze under the test's limit still lowers greenness a little, which the comparison forest mostly corrects for.
- **Partial clearing:** fire under the canopy and selective logging lower greenness less than clear-cutting. A small excess drop can mean partial loss, not a false alert.
- **One square:** the check covers the busiest square of each place. Large places can be busier or quieter elsewhere.
- **Source changes:** the alert service can change or withdraw data under the same version label. The system check marks the regions it can detect, but not every change.
- **Natural-forest classes:** the class values used here (1 natural forest, 2 non-natural tree cover, 0 other) are read from how the map behaves at known places. Global Nature Watch's dataset page names the source, but this note hasn't yet confirmed the values against the map's documentation.

## Sources

- Global Integrated Disturbance Alerts. UMD/GLAD and WUR, accessed through Global Nature Watch. CC BY 4.0.
- JRC Global Forest Cover 2020; UMD tree cover 2000; both read through the same service.
- Mazur, E., et al. 2025. SBTN Natural Lands Map v1.1. Science Based Targets Network. Natural Forests layer accessed from Global Nature Watch.
- Sentinel-2 L2A. Copernicus, ESA, through Microsoft Planetary Computer.
