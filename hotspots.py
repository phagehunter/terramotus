#!/usr/bin/env python3
"""Find forest-clearing hotspots worldwide from the Global Nature Watch integrated disturbance alerts.

    python3 hotspots.py             # full run: scan, describe hotspots, write records
    python3 hotspots.py --dry-run   # scan and print, write nothing

Needs a Global Nature Watch / Global Forest Watch data key, read from the GFW_API_KEY
environment variable or from ~/.config/terramotus/gfw-api-key. The key is never printed.
Python standard library only.

Method (alert_hotspots, version 4)
  Data: Global integrated disturbance alerts (gfw_integrated_dist_alerts: DIST-ALERT, GLAD-L,
  GLAD-S2, RADD), daily, 10 m, CC BY 4.0, latest version. Window: the 28 days ending on the
  version date.
  Alerts counted: confidence high or highest; inside JRC Global Forest Cover 2020; and on land
  with at least 50% tree cover in 2000 (UMD). The tree-cover floor keeps out woodland and
  savanna fires: in a South Sudan district it cut 378,000 ha of alerts to 157 ha, while dense
  forest in Para and Borneo kept about 97% of its alerts.
  Forest systems: an alert counts toward a hotspot only when GLAD-L, GLAD-S2 or RADD also saw
  it in the window. Those three systems were built for forest clearing and run in the tropics.
  DIST-ALERT alone flags any loss of vegetation; in the first worldwide test every hotspot it
  found alone looked like fire, logging or leaf fall.
  Natural forest: counted alerts must also fall in class 1 (natural forest) of the Science Based
  Targets Network's Natural Forests map, which the data service holds. This keeps out timber
  plantation harvests: in a version 2 test, KwaZulu-Natal hotspot alerts were 99% class 2 while
  Para, Kalimantan, Papua New Guinea and Zambia were almost all class 1.
  The scan still totals all alerts in the forest mask worldwide and records how much it set
  aside in each region (seen only by DIST-ALERT, or outside natural forest).
  Finding: the service totals alerted area for many squares at once (batch queries). The scan
  zooms in three steps: 5-degree squares worldwide, then 1-degree squares inside the busiest,
  then 0.1-degree squares (about 11 km) inside the busiest of those. The service fails on some
  large squares; a failed square is read again as 1-degree squares (or halves, below that), the
  readable parts count, and only the parts still unreadable are recorded as gaps.
  Touching 0.1-degree squares
  with at least JOIN_HA each join into one place, and the busiest places in each of four regions
  become hotspots.
  System check: each run totals the alerted area each forest system (GLAD-L, GLAD-S2, RADD)
  saw in each region. When a system that saw at least SYSTEM_MIN_HA in a region in any run of
  the last SYSTEM_LOOKBACK_DAYS now sees less than SYSTEM_DROP of that, the region is marked:
  its hotspots list the system under "missing_systems". The service does withdraw data: on
  9 December 2026 GLAD-L for Asia and the Pacific returned nothing for all of 2026, a day after
  it returned 706 ha for one square of central Kalimantan. Runs before the check existed count
  as a lower bound: the sum over their hotspots.
  Square list: the first step reads only the 5-degree squares that had any alert in the
  forest mask during the past year, listed in data/alert-squares.json. Oceans, deserts and ice
  never alert, and skipping them roughly halves the run. The list is rebuilt from a one-year
  query when it is more than SQUARE_LIST_DAYS old (python3 hotspots.py --build-square-list).
  The alerts catch any loss of tree cover, natural or human-caused, and Global Nature Watch
  advises against using them for area totals or trends. Records call the figure "alerted area".

Outputs (not written with --dry-run)
  records/<YYYY-MM>/hotspots.jsonl   one line per hotspot per run, added only
  records/<YYYY-MM>/scans.jsonl      one line per run: dataset version, window, gaps
"""
import concurrent.futures as cf
import datetime
import http.client
import json
import os
import pathlib
import subprocess
import sys
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent
HOST = "data-api.globalforestwatch.org"
DATASET = "gfw_integrated_dist_alerts"
METHOD, METHOD_VERSION = "alert_hotspots", 4
WINDOW_DAYS = 28
TREE_COVER_MIN = 50          # percent, UMD tree cover 2000
LAT_RANGE = (-60, 75)        # scanned latitudes
ZOOM = ((5.0, None), (1.0, 15), (0.1, 15))   # (square size in degrees, busiest squares kept per region from the level above)
HOTSPOTS_PER_REGION = 20
MIN_HOTSPOT_HA = 10.0        # a hotspot needs this much alerted area in the window
JOIN_HA = 5.0                # a 0.1-degree square needs this much to join a hotspot
SYSTEM_MIN_HA = 1000.0       # system check: a region and system need this much in a recent run
SYSTEM_DROP = 0.2            # ... and are marked missing below this share of that run
SYSTEM_LOOKBACK_DAYS = 56
SQUARES_FILE = ROOT / "data" / "alert-squares.json"
SQUARE_LIST_DAYS = 92
BATCH_SIZE = 400             # squares per batch job
BATCH_JOBS = 4               # batch jobs running at once
REGIONS = ("Americas", "Africa and Middle East", "Europe and northern Asia", "South and East Asia and Pacific")
SYSTEMS = {"GLAD-L": "umd_glad_landsat_alerts__date", "GLAD-S2": "umd_glad_sentinel2_alerts__date",
           "RADD": "wur_radd_alerts__date"}


def region_of(lat, lon):
    if lon < -30:
        return REGIONS[0]
    if lat >= 35:
        return REGIONS[2]
    if lon < 60:
        return REGIONS[1]
    return REGIONS[3]


# ---------- service ----------

def api_key():
    k = os.environ.get("GFW_API_KEY", "").strip()
    if not k:
        p = pathlib.Path.home() / ".config" / "terramotus" / "gfw-api-key"
        k = p.read_text().strip() if p.exists() else ""
    if not k:
        raise SystemExit("No data key found. Set GFW_API_KEY or create ~/.config/terramotus/gfw-api-key.")
    return k


KEY = None


def request(method, path, body=None, tries=4):
    """Call the service with the key in a lowercase x-api-key header (the service turns away
    other spellings). Follows its 307 redirects. Returns (status, parsed JSON or None)."""
    data = json.dumps(body).encode() if body is not None else None
    for attempt in range(tries):
        try:
            c = http.client.HTTPSConnection(HOST, timeout=600)
            headers = {"x-api-key": KEY}
            if data is not None:
                headers["content-type"] = "application/json"
            c.request(method, path, body=data, headers=headers)
            r = c.getresponse()
            raw = r.read()
            if r.status in (301, 302, 307, 308) and r.getheader("location", "").startswith("/"):
                path = r.getheader("location")
                continue
            try:
                return r.status, json.loads(raw)
            except ValueError:
                if r.status >= 500 or not raw:
                    raise ConnectionError(f"empty or unreadable answer ({r.status})")
                return r.status, None
        except (OSError, ConnectionError, http.client.HTTPException):
            if attempt == tries - 1:
                raise
            time.sleep(3 * (attempt + 1))
    raise ConnectionError("too many redirects")


def latest_version():
    with urllib.request.urlopen(f"https://{HOST}/dataset/{DATASET}", timeout=60) as r:
        return json.load(r)["data"]["versions"][-1]


def forest_systems(start):
    return "(" + " or ".join(f"{f} >= '{start}'" for f in SYSTEMS.values()) + ")"


NATURAL_FOREST = "sbtn_natural_forests_map__class = 1"


def where(start, end, extra="", forest=True):
    """Alerts counted. forest=True also requires a forest system (GLAD-L, GLAD-S2 or RADD)
    and natural forest (SBTN Natural Forests map, class 1)."""
    if forest:
        extra = f"{forest_systems(start)} and {NATURAL_FOREST}" + (f" and {extra}" if extra else "")
    w = (f"gfw_integrated_dist_alerts__date >= '{start}' and gfw_integrated_dist_alerts__date <= '{end}' "
         f"and gfw_integrated_dist_alerts__confidence != 'nominal' and is__jrc_global_forest_cover = true "
         f"and umd_tree_cover_density_2000__percent >= {TREE_COVER_MIN}")
    return w + (f" and {extra}" if extra else "")


def square(w, s, size):
    return {"type": "Polygon", "coordinates": [[[w, s], [w + size, s], [w + size, s + size], [w, s + size], [w, s]]]}


def cell_id(w, s, size):
    return f"{size:g}:{w:.2f}:{s:.2f}"


def parse_cell(cid):
    size, w, s = cid.split(":")
    return float(w), float(s), float(size)


def fetch(url, tries=4):
    """Download a job's result file, retrying with growing pauses. Returns bytes, or None."""
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=300) as r:
                return r.read()
        except (OSError, http.client.HTTPException):
            if attempt < tries - 1:
                time.sleep(10 * (attempt + 1))
    return None


def batch_job(version, cells, sql):
    """Run one SQL query on each square; returns ({cell id: result rows}, [failed cell ids]).
    Any network failure that outlasts the retries marks the job's squares as failed, so the
    caller can read them again as smaller squares or record them as gaps."""
    feats = [{"type": "Feature", "properties": {"cell": c}, "geometry": square(*parse_cell(c)[:2], parse_cell(c)[2])} for c in cells]
    try:
        st, out = request("POST", f"/dataset/{DATASET}/{version}/query/batch",
                          {"feature_collection": {"type": "FeatureCollection", "features": feats}, "id_field": "cell", "sql": sql})
    except (OSError, ConnectionError, http.client.HTTPException):
        return {}, list(cells)
    if st >= 300 or not out:
        return {}, list(cells)
    job = out["data"]["job_id"]
    t0 = time.time()
    while True:
        time.sleep(5)
        if time.time() - t0 > 900:
            return {}, list(cells)
        try:
            st, j = request("GET", f"/job/{job}")
            j = j["data"]
        except Exception:
            continue
        if j["status"] not in ("pending", "running"):
            break
    results, failed = {}, []
    if j.get("download_link"):
        raw = fetch(j["download_link"])
        try:
            rows = json.loads(raw) if raw else []
        except ValueError:
            rows = []
        for row in rows:
            results[row["cell"]] = row.get("result") or []
    if j.get("failed_geometries_link"):
        raw = fetch(j["failed_geometries_link"])
        if raw:
            body = raw.decode(errors="replace")
            failed = [c for c in cells if c in body and c not in results]
    failed += [c for c in cells if c not in results and c not in failed]
    return results, failed


def batch(version, cells, sql):
    cells = list(cells)
    chunks = [cells[i:i + BATCH_SIZE] for i in range(0, len(cells), BATCH_SIZE)]
    results, failed = {}, []
    with cf.ThreadPoolExecutor(BATCH_JOBS) as pool:
        for r, f in pool.map(lambda ch: batch_job(version, ch, sql), chunks):
            results.update(r)
            failed += f
    return results, failed


def area_of(rows):
    return float(sum((r.get("area__ha") or 0) for r in rows))


# ---------- scan ----------

def split(cid, size):
    w, s, big = parse_cell(cid)
    n = round(big / size)
    return [cell_id(round(w + i * size, 2), round(s + k * size, 2), size) for i in range(n) for k in range(n)]


def run_level(version, cells, sql, size):
    """One batch pass. A failed square larger than 1 degree is read again as 1-degree squares,
    a failed 1-degree square as four halves. The parts that read count toward the square;
    only the parts still unreadable are returned as gaps."""
    res, failed = batch(version, cells, sql)
    if not failed or size <= 0.5:
        return {c: area_of(rows) for c, rows in res.items()}, failed
    part = 1.0 if size > 1.0 else size / 2
    retry = {f: split(f, part) for f in failed}
    r2, gaps = batch(version, [s for subs in retry.values() for s in subs], sql)
    for f, subs in retry.items():
        read = [s for s in subs if s in r2]
        if read:
            res[f] = [{"area__ha": sum(area_of(r2[s]) for s in read)}]
    return {c: area_of(rows) for c, rows in res.items()}, gaps


def center(cid):
    w, s, sz = parse_cell(cid)
    return s + sz / 2, w + sz / 2


def join(cells):
    """Group touching squares (sides or corners) into places. cells: {cell id: area}."""
    size = ZOOM[-1][0]
    key = {c: (round(parse_cell(c)[0] / size), round(parse_cell(c)[1] / size)) for c in cells}
    at = {k: c for c, k in key.items()}
    places, done = [], set()
    for c in sorted(cells):
        if c in done:
            continue
        group, todo = [], [c]
        done.add(c)
        while todo:
            x = todo.pop()
            group.append(x)
            i, k = key[x]
            for di in (-1, 0, 1):
                for dk in (-1, 0, 1):
                    n = at.get((i + di, k + dk))
                    if n and n not in done:
                        done.add(n)
                        todo.append(n)
        places.append(sorted(group))
    return places


def all_squares():
    size0 = ZOOM[0][0]
    return [cell_id(w, s, size0) for w in range(-180, 180, int(size0)) for s in range(LAT_RANGE[0], LAT_RANGE[1], int(size0))]


def build_square_list(version, end, write=True, log=print):
    """5-degree squares with any alert in the forest mask during the year ending on end."""
    t = time.time()
    since = (end - datetime.timedelta(days=365)).isoformat()
    sql = (f"select sum(area__ha) from data where gfw_integrated_dist_alerts__date >= '{since}' "
           f"and gfw_integrated_dist_alerts__date <= '{end.isoformat()}' and is__jrc_global_forest_cover = true "
           f"and umd_tree_cover_density_2000__percent >= {TREE_COVER_MIN}")
    cells = all_squares()
    areas, gaps = run_level(version, cells, sql, ZOOM[0][0])
    # unreadable parts keep their whole square on the list
    keep = sorted({c for c, a in areas.items() if a > 0} | {c for c in cells if c not in areas}
                  | {cell_id(*[float(x) // 5 * 5 for x in g.split(":")[1:]], ZOOM[0][0]) for g in gaps})
    rec = {"built": datetime.date.today().isoformat(), "dataset": DATASET, "version": version,
           "alerts_since": since, "alerts_until": end.isoformat(), "squares": keep,
           "squares_total": len(cells), "unreadable_parts": gaps}
    if write:
        SQUARES_FILE.parent.mkdir(parents=True, exist_ok=True)
        SQUARES_FILE.write_text(json.dumps(rec, indent=1) + "\n", encoding="utf-8")
    log(f"square list: {len(keep)} of {len(cells)} squares had alerts in the past year, {time.time() - t:.0f} s")
    return rec


def square_list(version, end, write=True, log=print):
    if SQUARES_FILE.exists():
        rec = json.loads(SQUARES_FILE.read_text(encoding="utf-8"))
        if (datetime.date.today() - datetime.date.fromisoformat(rec["built"])).days <= SQUARE_LIST_DAYS:
            return rec
    return build_square_list(version, end, write, log)


def scan(version, start, end, log=print, level1=None):
    """Returns (hotspots, gaps, squares scanned, set-aside totals by region).
    Each hotspot is {"cells": {cell id: alerted area}, "area": total, "region": ...}."""
    sql_all = f"select sum(area__ha) from data where {where(start, end, forest=False)}"
    sql = f"select sum(area__ha) from data where {where(start, end)}"
    gaps, areas, n_scanned = [], {}, 0
    size0 = ZOOM[0][0]
    cells = level1 or all_squares()
    # level 1: all alerts worldwide, then counted alerts in the squares that had any
    t = time.time()
    all1, g = run_level(version, cells, sql_all, size0)
    gaps += g
    busy = [c for c, a in all1.items() if a > 0]
    areas, g = run_level(version, busy, sql, size0)
    gaps += g
    n_scanned += len(cells)
    set_aside = {}
    for c, a in all1.items():
        r = region_of(*center(c))
        tot = set_aside.setdefault(r, {"all_alerts_ha": 0.0, "counted_ha": 0.0})
        tot["all_alerts_ha"] += a
        tot["counted_ha"] += areas.get(c, 0.0)
    for tot in set_aside.values():
        tot["set_aside_ha"] = round(tot["all_alerts_ha"] - tot["counted_ha"], 1)
        tot["all_alerts_ha"], tot["counted_ha"] = round(tot["all_alerts_ha"], 1), round(tot["counted_ha"], 1)
    systems = {r: {} for r in REGIONS}
    for name, field in SYSTEMS.items():
        sql_sys = f"select sum(area__ha) from data where {where(start, end, f'{field} >= ' + repr(start), forest=False)}"
        res, g = run_level(version, busy, sql_sys, size0)
        gaps += g
        for r in REGIONS:
            systems[r][name] = 0.0
        for c, a in res.items():
            systems[region_of(*center(c))][name] += a
    systems = {r: {k: round(v, 1) for k, v in d.items()} for r, d in systems.items()}
    log(f"level 1: {len(cells)} squares of {size0:g} degrees, {len(set(gaps))} unreadable parts, {len(busy)} with any alerts, "
        f"{sum(1 for a in areas.values() if a > 0)} with counted alerts, {time.time() - t:.0f} s")
    for level in range(1, len(ZOOM)):
        size, keep = ZOOM[level]
        by_region = {}
        for c, a in areas.items():
            if parse_cell(c)[2] == ZOOM[level - 1][0] and a > 0:
                by_region.setdefault(region_of(*center(c)), []).append((a, c))
        cells = [sub for lst in by_region.values() for a, c in sorted(lst, reverse=True)[:keep] for sub in split(c, size)]
        t = time.time()
        res, g = run_level(version, cells, sql, size)
        gaps += g
        areas.update(res)
        n_scanned += len(cells)
        log(f"level {level + 1}: {len(cells)} squares of {size:g} degrees, {len(g)} unreadable, "
            f"{sum(1 for c in res if res[c] > 0)} with alerts, {time.time() - t:.0f} s")
    finest = ZOOM[-1][0]
    fine = {c: a for c, a in areas.items() if parse_cell(c)[2] == finest and a >= JOIN_HA}
    picked = {}
    for group in join(fine):
        total = sum(fine[c] for c in group)
        if total < MIN_HOTSPOT_HA:
            continue
        lat = sum(center(c)[0] * fine[c] for c in group) / total
        lon = sum(center(c)[1] * fine[c] for c in group) / total
        r = region_of(lat, lon)
        picked.setdefault(r, []).append({"cells": {c: fine[c] for c in group}, "area": total, "region": r,
                                         "center": [round(lon, 3), round(lat, 3)]})
    hotspots = [h for lst in picked.values() for h in sorted(lst, key=lambda h: -h["area"])[:HOTSPOTS_PER_REGION]]
    return hotspots, sorted(set(gaps)), n_scanned, set_aside, systems


# ---------- describing each hotspot ----------

def describe(version, start, end, cells):
    """Confidence split, daily alerted area, alert systems and country for each square."""
    queries = {
        "confidence": f"select gfw_integrated_dist_alerts__confidence, sum(area__ha) from data where {where(start, end)} group by gfw_integrated_dist_alerts__confidence",
        "daily": f"select gfw_integrated_dist_alerts__date, sum(area__ha) from data where {where(start, end)} group by gfw_integrated_dist_alerts__date",
        "country": f"select gadm_administrative_boundaries__adm0, gadm_administrative_boundaries__adm1, sum(area__ha) from data where {where(start, end)} group by gadm_administrative_boundaries__adm0, gadm_administrative_boundaries__adm1",
        "all": f"select sum(area__ha) from data where {where(start, end, forest=False)}",
        "DIST-ALERT": f"select sum(area__ha) from data where {where(start, end, 'umd_glad_dist_alerts__resample10m > 0', forest=False)}",
    }
    for name, field in SYSTEMS.items():
        queries[name] = f"select sum(area__ha) from data where {where(start, end, f'{field} >= ' + repr(start), forest=False)}"
    out = {}
    for name, sql in queries.items():
        out[name] = batch(version, cells, sql)
    return out


def iso_week(d):
    y, w, _ = datetime.date.fromisoformat(d).isocalendar()
    return f"{y}w{w:02d}"


def previous_hotspots(month_dirs):
    """Latest record of each known hotspot: {id: (set of cell ids, last alert date)}."""
    seen = {}
    for d in month_dirs:
        p = d / "hotspots.jsonl"
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                r = json.loads(line)
                if r.get("method_version", 1) >= 2:
                    seen[r["id"]] = (set(r["cells"]), r["last_alert"])
    return seen


def recent_system_totals(month_dirs, now):
    """Largest alerted area each system saw in each region in any run of the last
    SYSTEM_LOOKBACK_DAYS: {region: {system: (ha, computed_at)}}. Runs from before the check
    count the sum over their hotspots, a lower bound."""
    since = (now - datetime.timedelta(days=SYSTEM_LOOKBACK_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    runs = {}
    for d in month_dirs:
        p = d / "scans.jsonl"
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                r = json.loads(line)
                if r.get("system_totals_by_region_ha") and r["computed_at"] >= since:
                    runs[r["computed_at"]] = r["system_totals_by_region_ha"]
        p = d / "hotspots.jsonl"
        if p.exists():
            sums = {}
            for line in p.read_text(encoding="utf-8").splitlines():
                r = json.loads(line)
                if r["computed_at"] < since or r["computed_at"] in runs:
                    continue
                reg = sums.setdefault(r["computed_at"], {}).setdefault(r["region"], {})
                for name in SYSTEMS:
                    reg[name] = reg.get(name, 0.0) + ((r.get("alerted_area_seen_by_system_ha") or {}).get(name) or 0.0)
            for at, tot in sums.items():
                runs.setdefault(at, tot)
    best = {}
    for at, tot in runs.items():
        for reg, d in tot.items():
            for name, ha in d.items():
                if ha > best.get(reg, {}).get(name, (0.0, None))[0]:
                    best.setdefault(reg, {})[name] = (ha, at)
    return best


def system_check(now_totals, recent):
    out = {}
    for reg, d in now_totals.items():
        for name, ha in d.items():
            prev, at = recent.get(reg, {}).get(name, (0.0, None))
            out.setdefault(reg, {})[name] = {"ha": ha, "recent_max_ha": round(prev, 1), "recent_max_at": at,
                                             "missing": prev >= SYSTEM_MIN_HA and ha < SYSTEM_DROP * prev}
    return out


def add_up(results, cells, field):
    """Sum batch rows over a hotspot's squares, grouped by field (a name, a tuple of names, or None)."""
    tot = {}
    for c in cells:
        for r in results.get(c, []):
            k = None if field is None else (tuple(r.get(f) for f in field) if isinstance(field, tuple) else r.get(field))
            tot[k] = tot.get(k, 0.0) + (r.get("area__ha") or 0)
    return tot


def code_version():
    try:
        return subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True, timeout=10).stdout.strip() or None
    except Exception:
        return None


def append_jsonl(path, rec):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")


def main(argv):
    global KEY
    dry = "--dry-run" in argv[1:]
    KEY = api_key()
    t0 = time.time()
    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    version = latest_version()
    end = datetime.date(int(version[1:5]), int(version[5:7]), int(version[7:9]))
    start = end - datetime.timedelta(days=WINDOW_DAYS - 1)
    start_s, end_s = start.isoformat(), end.isoformat()
    print(f"dataset {DATASET} {version}; window {start_s} to {end_s}", flush=True)
    log = lambda m: print(m, flush=True)
    if "--build-square-list" in argv[1:]:
        build_square_list(version, end, write=not dry, log=log)
        return
    squares = square_list(version, end, write=not dry, log=log)
    hotspots, gaps, n_scanned, set_aside, sys_totals = scan(version, start_s, end_s, log=log, level1=squares["squares"])
    check = system_check(sys_totals, recent_system_totals(sorted((ROOT / "records").glob("*-*")), now))
    cells = sorted(c for h in hotspots for c in h["cells"])
    print(f"{len(hotspots)} hotspots from {len(cells)} squares; describing them", flush=True)
    info = describe(version, start_s, end_s, cells)
    seen = previous_hotspots(sorted((ROOT / "records").glob("*-*")))
    recs, used = [], set()
    for h in hotspots:
        mine = sorted(h["cells"])
        lon, lat = h["center"]
        ws = [parse_cell(c) for c in mine]
        bbox = [round(min(w for w, s, z in ws), 2), round(min(s for w, s, z in ws), 2),
                round(max(w + z for w, s, z in ws), 2), round(max(s + z for w, s, z in ws), 2)]
        daily = {d: round(a, 2) for d, a in sorted(add_up(info["daily"][0], mine, "gfw_integrated_dist_alerts__date").items()) if a}
        days = sorted(daily)
        first, last = (days[0], days[-1]) if days else (None, None)
        overlap = sorted(((len(set(mine) & cs), hid) for hid, (cs, la) in seen.items()
                          if hid not in used and cs & set(mine) and la and (start - datetime.date.fromisoformat(la)).days <= WINDOW_DAYS),
                         reverse=True)
        if overlap:
            hid = overlap[0][1]
        else:
            hid = f"{'n' if lat >= 0 else 's'}{abs(lat):06.3f}_{'e' if lon >= 0 else 'w'}{abs(lon):07.3f}_{iso_week(first or end_s)}".replace(".", "")
        used.add(hid)
        missing = {name for name in ("all", "DIST-ALERT", *SYSTEMS) if set(mine) & set(info[name][1])}
        systems = {name: None if name in missing else round(add_up(info[name][0], mine, None).get(None, 0.0), 2)
                   for name in ("DIST-ALERT", *SYSTEMS)}
        conf = {k: round(v, 2) for k, v in add_up(info["confidence"][0], mine, "gfw_integrated_dist_alerts__confidence").items()}
        places = sorted(add_up(info["country"][0], mine, ("gadm_administrative_boundaries__adm0", "gadm_administrative_boundaries__adm1")).items(),
                        key=lambda kv: -kv[1])
        recs.append({
            "kind": "hotspot", "id": hid, "hazard": "deforestation", "region": h["region"],
            "method": METHOD, "method_version": METHOD_VERSION,
            "center": [lon, lat], "bbox": bbox, "cells": mine,
            "alerted_area_ha": round(h["area"], 2), "alerted_area_by_cell_ha": {c: round(h["cells"][c], 2) for c in mine},
            "alerted_area_by_confidence_ha": conf,
            "alerted_area_all_systems_ha": None if "all" in missing else round(add_up(info["all"][0], mine, None).get(None, 0.0), 2),
            "daily_alerted_area_ha": daily, "first_alert": first, "last_alert": last,
            "alerted_area_seen_by_system_ha": systems,
            "missing_systems": sorted(n for n, c in check.get(h["region"], {}).items() if c["missing"]),
            "gadm": [{"adm0": k[0], "adm1": k[1], "area_ha": round(v, 2)} for k, v in places[:3]],
            "settings": {"window_days": WINDOW_DAYS, "confidence": ["high", "highest"], "forest_mask": "JRC Global Forest Cover 2020",
                         "tree_cover_2000_min_pct": TREE_COVER_MIN, "needs_forest_system": list(SYSTEMS),
                         "natural_forest": "SBTN Natural Forests map, class 1",
                         "cell_degrees": ZOOM[-1][0], "join_ha": JOIN_HA},
            "source": {"dataset": DATASET, "version": version, "window": [start_s, end_s],
                       "citation": "Global Integrated Disturbance Alerts. UMD/GLAD and WUR, accessed through Global Nature Watch",
                       "license": "CC BY 4.0"},
            "acquired_until": end_s, "computed_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "code_version": code_version(),
        })
    seconds = round(time.time() - t0)
    for r in sorted(recs, key=lambda r: (r["region"], -r["alerted_area_ha"])):
        print(f"{r['region'][:26]:26s} {r['id']:30s} {r['alerted_area_ha']:9.1f} ha  {len(r['cells']):3d} sq  "
              f"{r['first_alert']} to {r['last_alert']}  adm0 {r['gadm'][0]['adm0'] if r['gadm'] else '-'}  "
              f"systems {', '.join(k for k, v in r['alerted_area_seen_by_system_ha'].items() if v)}")
    for reg, d in sorted(check.items()):
        for name, c in d.items():
            print(f"system check, {reg}, {name}: {c['ha']:.0f} ha now, {c['recent_max_ha']:.0f} ha at most in recent runs"
                  f"{'  MISSING' if c['missing'] else ''}")
    for reg, tot in sorted(set_aside.items()):
        print(f"set aside, {reg}: {tot['set_aside_ha']:.0f} ha of {tot['all_alerts_ha']:.0f} ha alerted (DIST-ALERT only or outside natural forest)")
    print(f"run seconds: {seconds}; squares scanned {n_scanned}; unreadable squares {len(gaps)}")
    if dry:
        return
    month = now.strftime("%Y-%m")
    for r in recs:
        append_jsonl(ROOT / "records" / month / "hotspots.jsonl", r)
    append_jsonl(ROOT / "records" / month / "scans.jsonl", {
        "kind": "scan", "hazard": "deforestation", "method": METHOD, "method_version": METHOD_VERSION,
        "dataset": DATASET, "version": version, "window": [start_s, end_s], "hotspots": len(recs),
        "squares_scanned": n_scanned, "unreadable_squares": gaps, "seconds": seconds,
        "alerted_area_by_region_ha": set_aside,
        "square_list": {"built": squares["built"], "squares": len(squares["squares"]), "of": squares["squares_total"]},
        "system_totals_by_region_ha": sys_totals, "system_check": check,
        "computed_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "code_version": code_version()})


if __name__ == "__main__":
    main(sys.argv)
