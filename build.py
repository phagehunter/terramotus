#!/usr/bin/env python3
"""Build the Terra Motus site from the records: a home page, one page per flood and per
forest-clearing hotspot, sitemap.xml and llms.txt.

    python3 build.py                                  # the live site, from every record
    python3 build.py --as-of 2026-12-09 --out DIR     # the site as it stood at the end of that day
    python3 build.py --prune-images                   # also delete evidence images no page uses (jobs only)

Reads data/events.json (NASA EONET floods), records/<YYYY-MM>/*.jsonl (evidence, coverage,
hotspots, scans and agency links) and src/world-land.txt (the map). The newest record for
each subject wins. Every page works without JavaScript; assets/app.js only adds search,
filters and sorting to the home page table. Standard library only. Do not edit the
generated HTML by hand.
"""
import datetime
import html
import json
import pathlib
import re
import sys

import worldmap

ROOT = pathlib.Path(__file__).resolve().parent
URL = "https://curtishoffmann.com/terramotus/"
REPO = "https://github.com/phagehunter/terramotus"
ASSET_VERSION = "3"

COUNTRY = {24: "Angola", 76: "Brazil", 170: "Colombia", 328: "Guyana", 360: "Indonesia", 430: "Liberia",
           450: "Madagascar", 508: "Mozambique", 598: "Papua New Guinea", 710: "South Africa", 740: "Suriname",
           748: "Eswatini", 894: "Zambia", 120: "Cameroon", 178: "Republic of the Congo", 180: "DR Congo",
           266: "Gabon", 604: "Peru", 68: "Bolivia", 218: "Ecuador", 862: "Venezuela", 458: "Malaysia",
           764: "Thailand", 104: "Myanmar", 116: "Cambodia", 418: "Laos", 704: "Vietnam", 608: "Philippines",
           384: "Côte d'Ivoire", 288: "Ghana", 694: "Sierra Leone", 324: "Guinea", 566: "Nigeria", 800: "Uganda",
           834: "Tanzania", 404: "Kenya", 231: "Ethiopia", 728: "South Sudan", 454: "Malawi", 716: "Zimbabwe"}
COVERAGE_FLOOD = {"measured": "Measured", "waiting_for_pass": "Waiting for a radar\u00a0pass",
                  "cannot_say": "Can't\u00a0say", "outside_coverage": "Outside radar\u00a0coverage"}
COVERAGE_FOREST = {"measured": "Measured", "cannot_say": "Can't\u00a0say", "outside_coverage": "No earlier\u00a0image"}
SYSTEM_NAMES = {"DIST-ALERT": "DIST-ALERT", "GLAD-L": "GLAD-L (Landsat)", "GLAD-S2": "GLAD-S2 (Sentinel-2)",
                "RADD": "RADD (Sentinel-1 radar)"}


PLAIN = [
    (r"no Sentinel-1 RTC pass over the outline", lambda m: "No Sentinel-1 radar pass has covered this area since 90 days before the flood."),
    (r"no pass after the event in (\d+) days", lambda m: f"No radar pass has covered the outline in the {m.group(1)} days since the flood began."),
    (r"(\d+) pass(?:es)? before the event from the same orbit cover the outline; 2 needed",
     lambda m: "The comparison needs two earlier radar passes from the same orbit, and " + ("none covers" if m.group(1) == "0" else "only one covers") + " this outline."),
    (r"only (\d+)% of the outline readable in both images",
     lambda m: f"Only {m.group(1)}% of the outline gave a usable reading in both the before and after images, and the check needs at least half."),
    (r"processing error", lambda m: "The radar check stopped with a processing error."),
    (r"no Sentinel-2 scene over the square", lambda m: "No Sentinel-2 image covers this square from before the alerts."),
    (r"no Sentinel-2 day covering the square with under 60% cloud", lambda m: "No Sentinel-2 image from before the alerts covers this square with less than 60% cloud."),
    (r"no Sentinel-2 day covering the square since the first alert", lambda m: "Sentinel-2 has not taken a usable image of this square since the first alert."),
    (r"(\d+) alerted pixels clear before and after \(needs 100\)",
     lambda m: ("No alerted pixels were" if m.group(1) == "0" else f"Only {int(m.group(1)):,} alerted pixels were") + " clear in both the before and after images, and the check needs 100."),
    (r"(\d+) comparison forest pixels clear before and after \(needs 1000\)",
     lambda m: f"Only {int(m.group(1)):,} pixels of nearby forest with no alerts were clear in both the before and after images, and the comparison needs 1,000."),
    (r"reading failed", lambda m: "The Sentinel-2 check stopped with an error while reading images."),
]


def plain_reason(text):
    """Record reasons in plain sentences for readers; never show raw error text."""
    out = []
    for part in str(text).split("; "):
        for pat, fn in PLAIN:
            m = re.search(pat, part)
            if m:
                out.append(fn(m))
                break
        else:
            out.append(part[:1].upper() + part[1:].rstrip(".") + ".")
    return " ".join(out)


# ---------- reading ----------

def esc(s):
    return html.escape(str(s), quote=True)


CUTOFF = None   # "YYYY-MM-DDT23:59:59Z" when building as of a past day


def jsonl(name):
    out = []
    for d in sorted((ROOT / "records").glob("*-*")):
        p = d / name
        if p.exists():
            out += [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
    if CUTOFF:
        out = [r for r in out if r.get("computed_at", "") <= CUTOFF]
    return out


def flood_list():
    """(flood events, snapshot info) from the records; data/events.json before records existed."""
    recs = jsonl("events.jsonl")
    lists = [r for r in recs if r["kind"] == "event_list"]
    if lists:
        current = max(lists, key=lambda r: r["computed_at"])
        latest = {}
        for r in sorted((r for r in recs if r["kind"] == "event"), key=lambda r: r["computed_at"]):
            latest[r["event"]["id"]] = r["event"]
        return [latest[i] for i in current["ids"] if i in latest], {"snapshot": current["computed_at"]}
    if CUTOFF:
        raise SystemExit("no flood list in the records for that day")
    events = json.loads((ROOT / "data" / "events.json").read_text(encoding="utf-8"))
    meta = json.loads((ROOT / "data" / "meta.json").read_text(encoding="utf-8"))
    return [e for e in events if e.get("c") == "floods"], meta


def newest(recs, key):
    best = {}
    for r in recs:
        k = key(r)
        if k is not None and (k not in best or r.get("computed_at", "") >= best[k].get("computed_at", "")):
            best[k] = r
    return best


def day(s, long=False):
    if not s:
        return ""
    d = datetime.date.fromisoformat(str(s)[:10])
    return d.strftime("%-d %B %Y" if long else "%-d %b %Y").replace(" ", "\u00a0")


def span(a, b):
    """Compact date range: '16 to 21 Nov 2026', '30 Nov to 2 Dec 2026', or one day."""
    a, b = str(a)[:10], str(b)[:10]
    if a == b:
        return day(a)
    da, db = datetime.date.fromisoformat(a), datetime.date.fromisoformat(b)
    if (da.year, da.month) == (db.year, db.month):
        left = str(da.day)
    elif da.year == db.year:
        left = da.strftime("%-d %b")
    else:
        left = da.strftime("%-d %b %Y")
    return left.replace(" ", "\u00a0") + " to " + day(b)


def place_of(title):
    t = title.replace("Flood in ", "")
    words = [w for w in t.split() if not w.isdigit()]
    return " ".join(words) or title


def country_list(gadm):
    names = []
    for g in gadm or []:
        n = COUNTRY.get(g.get("adm0"), f"country code {g.get('adm0')}")
        if n not in names:
            names.append(n)
    return names


def safe_url(u):
    return u if isinstance(u, str) and u.startswith(("https://", "http://")) else None


def load():
    events, meta = flood_list()
    evidence, coverage = jsonl("evidence.jsonl"), jsonl("coverage.jsonl")
    hot = jsonl("hotspots.jsonl")
    scans = jsonl("scans.jsonl")
    links = jsonl("links.jsonl")

    floods = []
    fev = [e for e in evidence if e.get("hazard") == "flood"]
    fcov = newest([c for c in coverage if c.get("hazard") == "flood"], lambda c: c["subject"])
    for e in events:
        if e.get("c") != "floods":
            continue
        sid = e["id"]
        passes = {}
        for role in ("first", "latest"):
            cands = [x for x in fev if x["subject"] == sid and role in (x.get("after_pass") or [])]
            if cands:
                passes[role] = max(cands, key=lambda x: x["computed_at"])
        floods.append({"event": e, "id": sid, "place": place_of(e["t"]), "coverage": fcov.get(sid),
                       "passes": passes, "links": [l for l in links if l.get("subject") == sid]})

    last = max((h["computed_at"] for h in hot), default=None)
    spots = [h for h in hot if h["computed_at"] == last]
    xev = newest([e for e in evidence if e.get("hazard") == "deforestation"], lambda e: e["subject"])
    xcov = newest([c for c in coverage if c.get("hazard") == "deforestation"], lambda c: c["subject"])
    hotspots = [{"rec": h, "id": h["id"], "evidence": xev.get(h["id"]), "coverage": xcov.get(h["id"]),
                 "countries": country_list(h.get("gadm"))} for h in spots]
    hotspots.sort(key=lambda h: -h["rec"]["alerted_area_ha"])
    scan = max(scans, key=lambda s: s["computed_at"]) if scans else None
    return {"floods": floods, "hotspots": hotspots, "meta": meta, "scan": scan}


# ---------- shared page parts ----------

ICON = ('<svg class="mark" viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="1.4" '
        'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="22" cy="27" r="14"/>'
        '<path d="M8 27h28"/><path d="M22 13c-4.5 4-6.5 8.5-6.5 14s2 10 6.5 14M22 13c4.5 4 6.5 8.5 6.5 14s-2 10-6.5 14"/>'
        '<path d="M37 6.5a5.5 5.5 0 0 0-5.5 5.5c0 4 5.5 10 5.5 10s5.5-6 5.5-10A5.5 5.5 0 0 0 37 6.5z" fill="#000b18"/>'
        '<circle cx="37" cy="12" r="1.8"/></svg>')


def page(title, description, path, body, up, scripts=False):
    canonical = URL + path
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>{esc(title)}</title>
<meta name="description" content="{esc(description)}">
<meta name="author" content="Curtis Hoffmann">
<meta name="theme-color" content="#000b18">
<meta name="color-scheme" content="dark">
<link rel="canonical" href="{canonical}">
<link rel="icon" href="{up}assets/favicon.svg" type="image/svg+xml">
<link rel="icon" href="{up}assets/favicon-32.png" sizes="32x32" type="image/png">
<link rel="apple-touch-icon" href="{up}assets/apple-touch-icon.png">
<meta property="og:type" content="website">
<meta property="og:site_name" content="Curtis Hoffmann">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(description)}">
<meta property="og:url" content="{canonical}">
<meta property="og:image" content="{URL}assets/og-image.png">
<meta name="twitter:card" content="summary_large_image">
<link rel="stylesheet" href="{up}assets/styles.css?v={ASSET_VERSION}">
</head>
<body>
<a class="skip-link" href="#main">Skip to content</a>
<header class="bar">
  <div class="bar-inner">
    <a class="brand" href="{up}index.html">{ICON}<span>Terra Motus</span></a>
    <nav class="bar-links" aria-label="Site">
      <a href="{up}index.html#map">Map</a>
      <a href="{up}index.html#list">Floods and hotspots</a>
      <a href="{up}index.html#method">Method</a>
      <a class="home" href="https://curtishoffmann.com/">curtishoffmann.com</a>
    </nav>
  </div>
</header>
<main id="main">
{body}
</main>
<footer class="foot">
  <div class="wrap foot-grid">
    <p><span class="name">Terra Motus</span> by <a href="https://curtishoffmann.com/">Curtis Hoffmann</a>. Code under the MIT license, <a href="{REPO}">source on GitHub</a>.</p>
    <p>Floods from <a href="https://eonet.gsfc.nasa.gov/">NASA EONET</a>. Contains modified Copernicus Sentinel data 2025 and 2026, accessed through <a href="https://planetarycomputer.microsoft.com/">Microsoft Planetary Computer</a>. Forest alerts from UMD/GLAD and WUR through <a href="https://www.globalnaturewatch.org/">Global Nature Watch</a> (CC BY 4.0). Land cover from ESA WorldCover 2021 (CC BY 4.0). Map from Natural Earth.</p>
  </div>
</footer>
{f'<script src="{up}assets/app.js?v={ASSET_VERSION}"></script>' if scripts else ''}
</body>
</html>
"""


# ---------- map ----------

def world_map(floods, hotspots):
    w, h = worldmap.WIDTH, worldmap.HEIGHT
    marks = []
    for f in floods:
        e = f["event"]
        if "la" not in e:
            continue
        x, y = worldmap.project(e["lo"], e["la"])
        label = f"Flood, {f['place']}, {day(e['d'])}"
        marks.append(f'<a href="floods/{esc(f["id"])}/" class="m m-flood" tabindex="-1"><title>{esc(label)}</title>'
                     f'<circle cx="{x}" cy="{y}" r="5"/></a>')
    for s in hotspots:
        lon, lat = s["rec"]["center"]
        x, y = worldmap.project(lon, lat)
        label = f"Forest-clearing hotspot, {', '.join(s['countries']) or s['rec']['region']}, {s['rec']['alerted_area_ha']:,.0f} ha alerted"
        marks.append(f'<a href="hotspots/{esc(s["id"])}/" class="m m-forest" tabindex="-1"><title>{esc(label)}</title>'
                     f'<path d="M{x} {round(y - 5.7, 1)}L{round(x + 5.7, 1)} {y}L{x} {round(y + 5.7, 1)}L{round(x - 5.7, 1)} {y}Z"/></a>')
    eq = worldmap.project(0, 0)[1]
    t1, t2 = worldmap.project(0, 23.44)[1], worldmap.project(0, -23.44)[1]
    return f"""<svg class="world" viewBox="0 0 {w:g} {h:g}" role="img" aria-labelledby="map-title map-desc">
  <title id="map-title">Map of current floods and forest-clearing hotspots</title>
  <desc id="map-desc">Circles mark {len(floods)} floods from NASA EONET and diamonds mark {len(hotspots)} forest-clearing hotspots. Each mark links to its page, and the table below lists the same places.</desc>
  <path class="land" d="{worldmap.land()}"/>
  <line class="lat" x1="0" x2="{w:g}" y1="{eq}" y2="{eq}"/>
  <line class="lat trop" x1="0" x2="{w:g}" y1="{t1}" y2="{t1}"/>
  <line class="lat trop" x1="0" x2="{w:g}" y1="{t2}" y2="{t2}"/>
  {''.join(marks)}
</svg>"""


# ---------- home page ----------

def flood_summary(f):
    cov = f["coverage"]
    first = f["passes"].get("first") or f["passes"].get("latest")
    if first:
        r = first["results"]
        return (f"{r['share_of_outline_dropped_3db'] * 100:.0f}% of outline darkened",
                r["share_of_outline_dropped_3db"])
    if cov:
        return COVERAGE_FLOOD.get(cov["status"], cov["status"]), -1
    return "Not checked yet", -2


def minus(s):
    """Typographic minus sign for negative numbers."""
    return str(s).replace("-", "\u2212")


def pos(lat, lon):
    return f"{abs(lat):.2f}°{'N' if lat >= 0 else 'S'}, {abs(lon):.2f}°{'E' if lon >= 0 else 'W'}"


HZ_FLOOD = '<svg viewBox="0 0 12 12" aria-hidden="true"><circle class="k-flood" cx="6" cy="6" r="4.5"/></svg>'
HZ_FOREST = '<svg viewBox="0 0 12 12" aria-hidden="true"><path class="k-forest" d="M6 1.5L10.5 6L6 10.5L1.5 6Z"/></svg>'


def flood_status(cov):
    s = (cov or {}).get("status")
    reason = f" {plain_reason(cov['reason'])}" if cov and cov.get("reason") else ""
    return {"measured": "Sentinel-1 radar measured this flood.",
            "waiting_for_pass": "Sentinel-1 radar is waiting for a pass." + reason,
            "cannot_say": "Sentinel-1 radar can\u2019t say." + reason,
            "outside_coverage": "This flood is outside Sentinel-1 radar coverage." + reason}.get(s, "Not checked yet.")


def greenness(x):
    return f"Greenness fell {abs(x):.2f} {'more' if x >= 0 else 'less'} than in nearby\u00a0forest"


def forest_summary(s):
    ev, cov = s["evidence"], s["coverage"]
    if ev:
        x = ev["results"]["ndvi_drop_excess"]
        return greenness(x), x
    if cov:
        return COVERAGE_FOREST.get(cov["status"], cov["status"]), -1
    return "Not checked yet", -2


def home(data):
    floods, spots, meta, scan = data["floods"], data["hotspots"], data["meta"], data["scan"]
    rows = []
    for f in sorted(floods, key=lambda f: f["event"]["d"], reverse=True):
        e = f["event"]
        text, val = flood_summary(f)
        first = e.get("f") or e["d"]
        rows.append(
            f'<tr data-kind="flood" data-q="{esc((f["place"] + " flood " + e["t"]).lower())}" data-d="{e["d"][:10]}" data-v="{val:.4f}">'
            f'<td><span class="hz hz-flood">{HZ_FLOOD}Flood</span></td>'
            f'<th scope="row"><a href="floods/{esc(f["id"])}/">{esc(f["place"])}</a>'
            + (f'<span class="sub">{pos(e["la"], e["lo"])}</span>' if "la" in e else "") + '</th>'
            f'<td class="date">{span(first, e["d"])}</td>'
            f'<td>{esc(text)}</td></tr>')
    for s in spots:
        r = s["rec"]
        text, val = forest_summary(s)
        where = ", ".join(s["countries"]) or r["region"]
        miss = ' <span class="flag">source missing</span>' if r.get("missing_systems") else ""
        rows.append(
            f'<tr data-kind="forest" data-q="{esc((where + " " + r["region"] + " forest clearing hotspot").lower())}" data-d="{r["last_alert"]}" data-v="{val:.4f}">'
            f'<td><span class="hz hz-forest">{HZ_FOREST}Forest clearing</span></td>'
            f'<th scope="row"><a href="hotspots/{esc(s["id"])}/">{esc(where)}</a>{miss}<span class="sub">{r["alerted_area_ha"]:,.0f} ha alerted</span></th>'
            f'<td class="date">{span(r["first_alert"], r["last_alert"])}</td>'
            f'<td>{esc(text)}</td></tr>')
    snap = day(meta["snapshot"])
    alerts = span(scan['window'][0], scan['window'][1]) if scan else ""
    n_measured_f = sum(1 for f in floods if f["passes"])
    n_measured_s = sum(1 for s in spots if s["evidence"])
    body = f"""
<section class="intro wrap">
  <h1>Terra Motus</h1>
  <p class="lead">Floods raise contact with contaminated water. Forest clearing raises contact with mosquitoes and wildlife. This site tracks both worldwide and checks each flood and hotspot against satellite images. Each flood and hotspot page lists its dates and&nbsp;sources.</p>
  <p class="asof">EONET floods as of {snap}. Forest alerts from {alerts}.</p>
</section>

<section id="map" class="wrap block" aria-labelledby="map-h">
  <h2 id="map-h">{len(floods)} floods and {len(spots)}&nbsp;forest\u2011clearing&nbsp;hotspots</h2>
  <figure class="map-fig">
    {world_map(floods, spots)}
    <figcaption class="legend">
      <span><svg viewBox="0 0 12 12" aria-hidden="true"><circle class="k-flood" cx="6" cy="6" r="4.5"/></svg>Flood</span>
      <span><svg viewBox="0 0 12 12" aria-hidden="true"><path class="k-forest" d="M6 1.5L10.5 6L6 10.5L1.5 6Z"/></svg>Forest-clearing hotspot, last 28 days</span>
      <span class="tropics">Dotted lines mark the tropics.</span>
    </figcaption>
  </figure>
</section>

<section id="list" class="wrap block" aria-labelledby="list-h">
  <h2 id="list-h">Floods and hotspots</h2>
  <p class="deck">Sentinel-1 radar measured {"all " + str(len(floods)) if n_measured_f == len(floods) else f"{n_measured_f} of the {len(floods)}"} floods and Sentinel-2 measured {"all " + str(len(spots)) if n_measured_s == len(spots) else f"{n_measured_s} of the {len(spots)}"} hotspots. Each place links to a page with its satellite images and full&nbsp;result.</p>
  <div class="tools" hidden>
    <label class="search"><span class="sr-only">Search a country or region</span><input id="q" type="search" placeholder="Search a country or region" autocomplete="off"></label>
    <div class="seg" role="group" aria-label="Show">
      <button type="button" data-kind="all" aria-pressed="true">All</button>
      <button type="button" data-kind="flood" aria-pressed="false">Floods</button>
      <button type="button" data-kind="forest" aria-pressed="false">Forest clearing</button>
    </div>
  </div>
  <p class="count" id="count" aria-live="polite"></p>
  <div class="table-wrap">
    <table class="list" id="table">
      <caption class="sr-only">Current floods and forest-clearing hotspots with their satellite results</caption>
      <thead><tr>
        <th scope="col">Hazard</th>
        <th scope="col" data-sort="q">Place</th>
        <th scope="col" data-sort="d" aria-sort="descending">Dates</th>
        <th scope="col" data-sort="v">Satellite result</th>
      </tr></thead>
      <tbody>
{chr(10).join(rows)}
      </tbody>
    </table>
    <p class="empty" id="empty" hidden>Nothing matches. Clear the search or show&nbsp;all.</p>
  </div>
</section>

<section id="why" class="wrap block prose" aria-labelledby="why-h">
  <h2 id="why-h">Link to infectious disease</h2>
  <h3>Floods</h3>
  <p>After floods, outbreaks of hepatitis E, gastrointestinal disease and leptospirosis become more likely, especially where hygiene is poor and people have been displaced (Alderman, Turner and Tong 2012, <a href="https://doi.org/10.1016/j.envint.2012.06.003">doi:10.1016/j.envint.2012.06.003</a>). A review of European floods found that most reported outbreaks were food- and water-borne, often after floodwater contaminated drinking water (Suk et al. 2020, <a href="https://doi.org/10.1093/eurpub/ckz111">doi:10.1093/eurpub/ckz111</a>).</p>
  <h3>Forest clearing</h3>
  <p>Across 795 Amazon municipalities, a 10% rise in deforestation preceded a 3.3% rise in malaria (MacDonald and Mordecai 2019, <a href="https://doi.org/10.1073/pnas.1905315116">doi:10.1073/pnas.1905315116</a>). Ebola outbreaks along the edge of the African rainforest followed loss of closed forest in the two years before (Olivero et al. 2017, <a href="https://doi.org/10.1038/s41598-017-14727-9">doi:10.1038/s41598-017-14727-9</a>). A model of pathogen spillover put the risk from wildlife highest at intermediate levels of habitat loss (Faust et al. 2018, <a href="https://doi.org/10.1111/ele.12904">doi:10.1111/ele.12904</a>).</p>
  <p>These studies describe risk across regions and years. A flood or hotspot on this page shows where that kind of change is happening now. The page does not track disease in any of these&nbsp;places.</p>
</section>

<section id="method" class="wrap block prose" aria-labelledby="method-h">
  <h2 id="method-h">Method</h2>
  <h3>Floods</h3>
  <p>NASA EONET lists floods from the Global Disaster Alert and Coordination System, each with an outline. Inside each flood's outline, the page compares Sentinel-1 radar passes from before and after the flood. Standing water reflects little radar, so flooded ground turns darker. The page shows the first pass after the flood began and the latest pass. It gives no flooded area in hectares, because a test against published flood maps found the area figures unreliable. <a href="{REPO}/blob/main/docs/flood-evidence.md">Full flood&nbsp;method</a>.</p>
  <h3>Forest clearing</h3>
  <p>Global Nature Watch publishes daily forest-disturbance alerts. Each week the places with the most alerted area in four world regions become hotspots. Only confident alerts in natural forest count, and a forest alert system (GLAD-L, GLAD-S2 or RADD) must also have detected each one. The page then uses Sentinel-2 images to compare greenness (NDVI) on the alerted ground with nearby forest that had no alerts. In the first version of this check, 75% of measured hotspots showed a greenness drop at least 0.10 larger than in nearby forest, below the 80% target set in advance. The revised version met that target on its first scheduled weekly run, on 14 December 2026, with 30 of 34 measured hotspots (88%). <a href="{REPO}/blob/main/docs/forest-evidence.md">Full forest&nbsp;method</a>.</p>
  <h3>Limits</h3>
  <ul>
    <li>Alerts report any loss of tree cover, natural or human-caused. Global Nature Watch advises against using them for area totals or trends, so the page calls the figure &ldquo;alerted area.&rdquo;</li>
    <li>Clouds and haze obscure the ground in optical images, so many hotspots show &ldquo;Can't&nbsp;say&rdquo; for weeks.</li>
    <li>Global Nature Watch can change or withdraw data. When a forest alert system stops reporting in a region, hotspots there show a &ldquo;source missing&rdquo; mark.</li>
  </ul>
  <p>Every result goes into a dated record, and the build script can rebuild the text of any past version of this page from those records, and git history keeps the&nbsp;images. <a href="{REPO}">Records and code on GitHub</a>.</p>
</section>
"""
    desc = (f"{len(floods)} floods and {len(spots)} forest-clearing hotspots worldwide. The site checks each one against "
            f"Sentinel-1 radar or Sentinel-2 images and gives its dates and sources.")
    return page("Terra Motus · Floods and forest clearing with satellite checks", desc, "", body, "", scripts=True)


# ---------- flood pages ----------

def figure_set(images, up, label):
    cells = []
    for k, cap in (("before", "Before"), ("after", "After"), ("change", "Change")):
        src = images.get(k) if images else None
        if src:
            cells.append(f'<figure><img src="{up}{esc(src)}" alt="{esc(label)}, {cap.lower()}" loading="lazy" width="384" height="384"><figcaption>{cap}</figcaption></figure>')
    return f'<div class="trio">{"".join(cells)}</div>' if cells else ""


KEY_FLOOD = ('<p class="key">Dark areas in the radar images are smooth surfaces such as open water. In the change image, blue marks '
             'ground that turned darker after the flood. Where the EONET flood outline fits inside the image, an orange line marks&nbsp;it.</p>')


def flood_page(f):
    e, cov, up = f["event"], f["coverage"], "../../"
    src = safe_url(e.get("s"))
    title = f"Flood in {f['place']}"
    first = e.get("f") or e["d"]
    rows = [("Reported by", f'<a href="{esc(src)}">{esc(e.get("si") or "source agency")}</a>' if src else esc(e.get("si") or "")),
            ("First observation", day(first, True)), ("Latest observation", day(e["d"], True)),
            ("Event ID", esc(e["id"]))]
    facts = "".join(f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in rows if v)
    status = COVERAGE_FLOOD.get(cov["status"], cov["status"]) if cov else "Not checked yet"
    reason = f' {esc(plain_reason(cov["reason"]))}' if cov and cov.get("reason") else ""
    passes = []
    shown = set()
    for role, head in (("first", "First radar pass after the flood"), ("latest", "Latest radar pass")):
        p = f["passes"].get(role)
        if not p or id(p) in shown:
            continue
        shown.add(id(p))
        roles = p.get("after_pass") or [role]
        if len(roles) > 1:
            head = "First and latest radar pass after the flood"
        r = p["results"]
        a = p["inputs"]["after"]
        parts = [f"{v * 100:.0f}% {k}" for k, v in r.get("land_in_outline", {}).items() if v >= 0.01]
        land = (", ".join(parts[:-1]) + " and " + parts[-1]) if len(parts) > 1 else "".join(parts)
        passes.append(f"""
  <section class="pass" aria-label="{esc(head)}">
    <h2>{esc(head)}</h2>
    <p class="meta">{day(a['date'], True)}{(", the same day as the first observation" if a.get('days_after_event') == 0 else f", {a['days_after_event']} days after the first observation") if a.get('days_after_event') is not None else ""}. The comparison uses {len(p['inputs']['before'])} earlier passes from the same&nbsp;orbit.</p>
    {figure_set(p.get('images'), up, title)}
    {KEY_FLOOD if not passes else ""}
    <dl class="nums">
      <div><dt>Share of outline that darkened by 3 dB or more</dt><dd>{r['share_of_outline_dropped_3db'] * 100:.0f}%</dd></div>
      <div><dt>Median change in the outline (below zero is darker)</dt><dd>{minus(f"{-r['median_drop_db_in_outline']:+.1f}")} dB</dd></div>
      <div><dt>Share of outline inside the radar image</dt><dd>{r['outline_share_measured'] * 100:.0f}%</dd></div>
    </dl>
    {f'<p class="land">In 2021 the land inside the outline was {esc(land)}.</p>' if land else ''}
  </section>""")
    links = "".join(f'<li><a href="{esc(l["url"])}">{esc(l.get("title") or l["url"])}</a></li>'
                    for l in f["links"] if safe_url(l.get("url")))
    body = f"""
<article class="wrap detail">
  <p class="back"><a href="{up}index.html#list">Floods and hotspots</a></p>
  <h1>{esc(title)}</h1>
  <dl class="facts">{facts}</dl>
  <p class="status">{esc(flood_status(cov))}</p>
  {''.join(passes)}
  {f'<section><h2>Published flood maps</h2><ul class="links">{links}</ul></section>' if links else ''}
</article>"""
    desc = f"NASA EONET last recorded this flood in {f['place']} on {day(e['d'], True)}. The page shows its Sentinel-1 radar check."
    return page(f"{title} · Terra Motus", desc, f"floods/{f['id']}/", body, up)


# ---------- hotspot pages ----------

def daily_chart(daily):
    if not daily:
        return ""
    days = sorted(daily)
    d0 = datetime.date.fromisoformat(days[0])
    d1 = datetime.date.fromisoformat(days[-1])
    n = (d1 - d0).days + 1
    top = max(daily.values()) or 1
    bw = 640 / max(n, 1)
    bars = []
    for k in range(n):
        d = (d0 + datetime.timedelta(days=k)).isoformat()
        v = daily.get(d, 0)
        hgt = 120 * v / top
        if v:
            bars.append(f'<rect x="{k * bw + 1:.1f}" y="{130 - hgt:.1f}" width="{max(bw - 2, 1):.1f}" height="{hgt:.1f}"><title>{day(d)}: {v:,.1f} ha</title></rect>')
    return f"""<figure class="chart">
  <svg viewBox="0 0 640 132" role="img" aria-label="Alerted area by day, {day(days[0])} to {day(days[-1])}, largest day {top:,.0f} ha">
    <line x1="0" x2="640" y1="130.5" y2="130.5"/>
    {''.join(bars)}
  </svg>
  <div class="chart-axis"><span>{day(days[0])}</span><span>Largest day {top:,.0f} ha</span><span>{day(days[-1])}</span></div>
  <figcaption>Alerted area by day of first detection</figcaption>
</figure>"""


def hotspot_page(s):
    r, ev, cov, up = s["rec"], s["evidence"], s["coverage"], "../../"
    where = ", ".join(s["countries"]) or r["region"]
    title = f"Forest clearing in {where}"
    lon, lat = r["center"]
    pos = f"{abs(lat):.2f}°{'N' if lat >= 0 else 'S'}, {abs(lon):.2f}°{'E' if lon >= 0 else 'W'}"
    seen = r.get("alerted_area_seen_by_system_ha") or {}
    sys_rows = "".join(
        f"<div><dt>{esc(SYSTEM_NAMES.get(k, k))}</dt><dd>{'unreadable' if v is None else f'{v:,.0f} ha'}"
        f"{' <span class=flag>source missing in this region</span>' if k in (r.get('missing_systems') or []) else ''}</dd></div>"
        for k, v in seen.items())
    rows = [("Region", esc(r["region"])), ("Center", pos), ("First alert", day(r["first_alert"], True)),
            ("Latest alert", day(r["last_alert"], True)), ("Squares of 0.1° (about 11 km)", str(len(r.get("cells", [])))),
            ("Hotspot ID", esc(r["id"]))]
    facts = "".join(f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in rows)
    if ev:
        x = ev["results"]
        check = f"""
    <p class="status">Sentinel-2 measured this hotspot. Greenness (NDVI) changed by {minus(f"{-x['ndvi_drop_alerted']:+.2f}")} on the alerted ground and by {minus(f"{-x['ndvi_drop_comparison']:+.2f}")} in nearby forest with no alerts, so greenness fell {abs(x['ndvi_drop_excess']):.2f} {'more' if x['ndvi_drop_excess'] >= 0 else 'less'} on the alerted&nbsp;ground.</p>
    {figure_set(ev.get('images'), up, title)}
    <p class="key">Before images from {day(ev['inputs']['before'][0]['date'], True)} to {day(ev['inputs']['before'][-1]['date'], True)}; after images through {day(ev['inputs']['after'][-1]['date'], True)}. Yellow marks the alerted pixels. In the change image, red marks ground that lost greenness; gray marks cloud or&nbsp;haze.</p>
    <p class="key">{x['alerted_pixels_measured']:,} of {ev['inputs']['alerts']['counted_pixels']:,} alerted pixels were clear in both the before and after images. A drop at least 0.10 larger than in nearby forest supports the alerts; smaller differences can come from partial clearing or fire under the canopy, and some alerts mark no clearing at&nbsp;all.</p>"""
    else:
        status = COVERAGE_FOREST.get(cov["status"], cov["status"]) if cov else "Not checked yet"
        reason = f" {esc(plain_reason(cov['reason']))}" if cov and cov.get("reason") else ""
        lead = {"cannot_say": "Sentinel-2 can\u2019t say.", "outside_coverage": "No Sentinel-2 image covers this hotspot from before the alerts."}.get((cov or {}).get("status"), "Not checked yet.")
        check = f'<p class="status">{esc(lead)}{reason}</p>'
    body = f"""
<article class="wrap detail">
  <p class="back"><a href="{up}index.html#list">Floods and hotspots</a></p>
  <h1>{esc(title)}</h1>
  <p class="big">Alerts covered {r['alerted_area_ha']:,.0f} ha of forest in the 28 days through {day(r['source']['window'][1], True)}.</p>
  <dl class="facts">{facts}</dl>
  {daily_chart(r.get('daily_alerted_area_ha') or {})}
  <section>
    <h2>Alert systems that detected it</h2>
    <dl class="nums sys">{sys_rows}</dl>
    <p class="key">Area each system detected on forest land during the 28 days. The hotspot total counts only confident alerts in natural forest that GLAD-L, GLAD-S2 or RADD also&nbsp;detected.</p>
  </section>
  <section>
    <h2>Satellite check</h2>
    {check}
  </section>
  <p class="key">Global Integrated Disturbance Alerts {esc(r['source']['version'])}, CC BY&nbsp;4.0.</p>
</article>"""
    desc = (f"Alerts covered {r['alerted_area_ha']:,.0f} ha of forest in {where} in the 28 days through {day(r['source']['window'][1], True)}. "
            f"The page lists the alert systems that detected them and the Sentinel-2 check.")
    return page(f"{title} · Terra Motus", desc, f"hotspots/{s['id']}/", body, up)


# ---------- write ----------

def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def used_images(data):
    used = set()
    for f in data["floods"]:
        for p in f["passes"].values():
            used |= set((p.get("images") or {}).values())
    for s in data["hotspots"]:
        if s["evidence"]:
            used |= set((s["evidence"].get("images") or {}).values())
    return used


def prune_pages(data):
    """Delete detail pages of floods and hotspots no longer on the list. Git history keeps them."""
    keep = {("floods", f["id"]) for f in data["floods"]} | {("hotspots", s["id"]) for s in data["hotspots"]}
    gone = 0
    for kind in ("floods", "hotspots"):
        for d in sorted((ROOT / kind).glob("*")):
            if d.is_dir() and (kind, d.name) not in keep:
                page = d / "index.html"
                if page.exists():
                    page.unlink()
                if not any(d.iterdir()):
                    d.rmdir()
                gone += 1
    print(f"removed {gone} pages no longer on the list")


def prune_images(data):
    """Delete evidence images that no current page shows. Git history keeps them for replay."""
    used = used_images(data)
    gone = 0
    for f in sorted((ROOT / "assets" / "evidence").rglob("*")):
        if f.is_file() and str(f.relative_to(ROOT)) not in used:
            f.unlink()
            gone += 1
    for d in sorted((ROOT / "assets" / "evidence").rglob("*"), reverse=True):
        if d.is_dir() and not any(d.iterdir()):
            d.rmdir()
    print(f"pruned {gone} unused evidence images")


def main(argv):
    global CUTOFF
    out = ROOT
    if "--as-of" in argv:
        CUTOFF = argv[argv.index("--as-of") + 1] + "T23:59:59Z"
    if "--out" in argv:
        out = pathlib.Path(argv[argv.index("--out") + 1]).resolve()
    data = load()
    write(out / "index.html", home(data))
    for f in data["floods"]:
        write(out / "floods" / f["id"] / "index.html", flood_page(f))
    for s in data["hotspots"]:
        write(out / "hotspots" / s["id"] / "index.html", hotspot_page(s))
    urls = [URL] + [f"{URL}floods/{f['id']}/" for f in data["floods"]] + [f"{URL}hotspots/{s['id']}/" for s in data["hotspots"]]
    write(out / "sitemap.xml", '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
          + "".join(f"  <url><loc>{u}</loc></url>\n" for u in urls) + "</urlset>\n")
    write(out / "llms.txt", "# Terra Motus\n\nFloods and forest-clearing hotspots worldwide. The site checks each one against Sentinel-1 radar or "
          "Sentinel-2 images and gives its dates and sources. It issues no disease alerts.\n\n"
          f"- Home: {URL}\n- Flood method: {REPO}/blob/main/docs/flood-evidence.md\n"
          f"- Forest method: {REPO}/blob/main/docs/forest-evidence.md\n- Records: {REPO}/tree/main/records\n")
    print(f"built index.html, {len(data['floods'])} flood pages, {len(data['hotspots'])} hotspot pages"
          + (f" as of {CUTOFF[:10]}" if CUTOFF else "") + (f" in {out}" if out != ROOT else ""))
    if "--prune-images" in argv and not CUTOFF and out == ROOT:
        prune_images(data)
        prune_pages(data)


if __name__ == "__main__":
    main(sys.argv)
