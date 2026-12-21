#!/usr/bin/env python3
"""Measure flood evidence from Sentinel-1 radar for every flood in data/events.json.

    python3 evidence_floods.py                  # all floods in the snapshot
    python3 evidence_floods.py --only 1104310   # one EONET event id
    python3 evidence_floods.py --dry-run        # measure, print, write nothing
    python3 evidence_floods.py --new-passes-only   # skip floods with no radar pass since their last record

Needs: numpy, rasterio, pystac-client, planetary-computer, pyproj, Pillow
(see requirements-evidence.txt). The page itself still needs none of these.

Method (radar_drop, version 1)
  Data: Sentinel-1 radiometrically terrain corrected backscatter (sentinel-1-rtc) from
  Microsoft Planetary Computer, VV polarization, converted to decibels.
  After: two passes on or after the event's first observation, each chosen among passes whose
  scenes cover at least 80% of the outline (else the best-covering pass): the first (nearest
  the flood's peak) and the latest. When both are the same pass it is measured once and the
  record's after_pass lists both. measure() with post_date takes the pass nearest that date.
  Before passes come from the after-pass's own orbit and must cover at least half the outline. Before: up to 4 passes from the same orbit in the 90 days
  before the event, ending 3 days before it; their median per pixel.
  Drop = before minus after (dB). A pixel counts as flooded when the drop is at least
  CUTOFF_DB, it was not already water-dark before (before >= -18 dB), it is not permanent
  water in ESA WorldCover 2021, and it lies inside the flood outline.
  Pixel size: 10 m, coarser for large outlines (up to 60 m) so the grid stays at most
  2048 x 2048; outlines larger than that are cropped around their center, and the share
  of the outline measured is recorded.
Coverage status
  measured          at least 2 passes before and 1 after, and half the grid readable
  waiting_for_pass  no pass yet after the event, and the event began 14 days ago or less
  cannot_say        a reason is given (no pass after, too few before, too little readable)
  outside_coverage  no Sentinel-1 RTC pass over the outline at all in the window

Outputs (not written with --dry-run)
  records/<YYYY-MM>/evidence.jsonl and coverage.jsonl   one JSON line per measurement, added only
  assets/evidence/<event id>/<after-pass date>/before.webp, after.webp, change.webp (384 px)
"""
import datetime
import json
import math
import pathlib
import subprocess
import sys
import time
import warnings

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent
MPC = "https://planetarycomputer.microsoft.com/api/stac/v1"
METHOD, METHOD_VERSION = "radar_drop", 1
CUTOFF_DB = 3.0            # chosen by the step 2 calibration (training F1 0.72 to 0.85); used for the change map scale
AREA_REPORTED = False      # step 2 held-out test failed (Attapeu F1 0.29, area +307%); see docs/flood-evidence.md
WATER_DARK_DB = -18.0
PRE_DAYS, PRE_GAP_DAYS, MAX_PRE = 90, 3, 4
WAIT_DAYS = 14
GOOD_FOOTPRINT = 0.8      # an after-pass covering this share of the outline is preferred
MIN_PRE_FOOTPRINT = 0.5   # a before-pass must cover at least this share of the outline
READ_THREADS = 8          # scenes read at the same time
GRID_MAX = 2048
RES_STEPS = (10, 20, 30, 40, 60)
WORLDCOVER_WATER = 80
LAND = {10: "forest", 95: "forest", 20: "shrub or grass", 30: "shrub or grass", 40: "cropland",
        50: "settlement", 60: "bare", 70: "snow or ice", 80: "water", 90: "wetland", 100: "moss"}


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)


def iso(d):
    return d.strftime("%Y-%m-%dT%H:%M:%SZ") if isinstance(d, datetime.datetime) else d


def day(s):
    return datetime.date.fromisoformat(s[:10])


def code_version():
    try:
        return subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True, timeout=10).stdout.strip() or None
    except Exception:
        return None


# ---------- grid ----------

def utm_epsg(lat, lon):
    return (32600 if lat >= 0 else 32700) + int((lon + 180) // 6) + 1


def make_grid(bbox, rings=None):
    """(epsg, bounds, res, crop_share) for a lon/lat bbox [w, s, e, n]."""
    import pyproj
    w, s, e, n = bbox
    lat, lon = (s + n) / 2, (w + e) / 2
    epsg = utm_epsg(lat, lon)
    tr = pyproj.Transformer.from_crs(4326, epsg, always_xy=True)
    xs, ys = tr.transform([w, e, w, e], [s, s, n, n])
    side = max(max(xs) - min(xs), max(ys) - min(ys), 2560.0)  # at least one 2.56 km square
    res = next((r for r in RES_STEPS if side / r <= GRID_MAX), RES_STEPS[-1])
    span = min(side, GRID_MAX * res)
    cx, cy = tr.transform(lon, lat)
    half = math.ceil(span / 2 / res) * res
    x0, y0 = round(cx / res) * res - half, round(cy / res) * res - half
    bounds = (x0, y0, x0 + 2 * half, y0 + 2 * half)
    crop_share = 1.0 if side <= GRID_MAX * res else None
    return epsg, bounds, res, crop_share


def grid_lonlat_box(bbox, epsg, bounds):
    """The part of a lon/lat bbox that the (cropped) grid covers."""
    import pyproj
    tr = pyproj.Transformer.from_crs(epsg, 4326, always_xy=True)
    xs = [bounds[0], bounds[2], bounds[0], bounds[2]]; ys = [bounds[1], bounds[1], bounds[3], bounds[3]]
    lons, lats = tr.transform(xs, ys)
    return [max(bbox[0], min(lons)), max(bbox[1], min(lats)), min(bbox[2], max(lons)), min(bbox[3], max(lats))]


def shape_of(bounds, res):
    return int(round((bounds[3] - bounds[1]) / res)), int(round((bounds[2] - bounds[0]) / res))


def outline_mask(rings, epsg, bounds, res):
    import pyproj
    from rasterio.features import rasterize
    from rasterio.transform import from_origin
    tr = pyproj.Transformer.from_crs(4326, epsg, always_xy=True)
    polys = []
    for r in rings:
        xs, ys = tr.transform([p[0] for p in r], [p[1] for p in r])
        polys.append({"type": "Polygon", "coordinates": [list(zip(xs, ys))]})
    h, w = shape_of(bounds, res)
    return rasterize(((p, 1) for p in polys), out_shape=(h, w),
                     transform=from_origin(bounds[0], bounds[3], res, res), fill=0, dtype="uint8").astype(bool)


def outline_share_inside(rings, epsg, bounds):
    """Share of the outline's area that falls inside bounds (coarse raster estimate)."""
    import pyproj
    tr = pyproj.Transformer.from_crs(4326, epsg, always_xy=True)
    xs = []; ys = []
    for r in rings:
        x, y = tr.transform([p[0] for p in r], [p[1] for p in r]); xs += list(x); ys += list(y)
    full = (min(xs), min(ys), max(xs), max(ys))
    res = max(full[2] - full[0], full[3] - full[1]) / 512
    if res <= 0:
        return 1.0
    m = outline_mask(rings, epsg, (full[0], full[1], full[0] + 512 * res, full[1] + 512 * res), res)
    if not m.any():
        return 1.0
    rows, cols = np.nonzero(m)
    px = full[0] + (cols + 0.5) * res
    py = full[1] + 512 * res - (rows + 0.5) * res
    inside = (px >= bounds[0]) & (px <= bounds[2]) & (py >= bounds[1]) & (py <= bounds[3])
    return float(inside.mean())


# ---------- reading ----------

GDAL_ENV = {"GDAL_HTTP_MAX_RETRY": "4", "GDAL_HTTP_RETRY_DELAY": "3",
            "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR", "GDAL_HTTP_MULTIPLEX": "YES",
            "GDAL_HTTP_MERGE_CONSECUTIVE_RANGES": "YES", "VSI_CACHE": "TRUE",
            "GDAL_NUM_THREADS": "ALL_CPUS"}


def read_to_grid(href, epsg, bounds, res, resampling):
    """Read one image onto the grid. For coarse grids, read the image's built-in reduced
    copy (overview) closest to the grid's pixel size instead of every full-detail pixel."""
    import rasterio
    from rasterio.transform import from_origin
    from rasterio.vrt import WarpedVRT
    h, w = shape_of(bounds, res)
    with rasterio.Env(**GDAL_ENV):
        level = None
        with rasterio.open(href) as src:
            native = abs(src.res[0])
            if src.crs and src.crs.is_geographic:
                native *= 111_000
            factors = src.overviews(1)
            usable = [i for i, f in enumerate(factors) if native * f <= res * 1.01]
            if usable:
                level = usable[-1]
        kw = {"overview_level": level} if level is not None else {}
        with rasterio.open(href, **kw) as src, WarpedVRT(src, crs=f"EPSG:{epsg}", transform=from_origin(bounds[0], bounds[3], res, res),
                                                         width=w, height=h, resampling=resampling, src_nodata=src.nodata or 0,
                                                         nodata=0) as vrt:
            return vrt.read(1).astype("float32")


def footprint_share(items, bbox, rings, n=128):
    """Share of the outline (or the box, without an outline) covered by the items' footprints."""
    from rasterio.features import rasterize
    from rasterio.transform import from_bounds
    w, s, e, nn = bbox
    if e - w <= 0 or nn - s <= 0:
        return 1.0
    tr = from_bounds(w, s, e, nn, n, n)
    if rings:
        target = rasterize(({"type": "Polygon", "coordinates": [r]} for r in rings), out_shape=(n, n), transform=tr,
                           fill=0, dtype="uint8", all_touched=True).astype(bool)
    else:
        target = np.ones((n, n), bool)
    geoms = [it.geometry for it in items if it.geometry]
    if not geoms or not target.any():
        return 0.0
    fp = rasterize(((g, 1) for g in geoms), out_shape=(n, n), transform=tr, fill=0, dtype="uint8").astype(bool)
    return float((fp & target).sum() / target.sum())


def read_passes(passes, epsg, bounds, res):
    """{day: [scenes]} to {day: VV dB grid}. All scenes are read at the same time (up to
    READ_THREADS), since each read mostly waits on the network. Scenes of one day are merged;
    unreadable pixels are NaN."""
    import concurrent.futures as cf

    import planetary_computer
    from rasterio.enums import Resampling
    jobs = [(d, it) for d, its in passes.items() for it in its]
    raw = {}
    with cf.ThreadPoolExecutor(max_workers=READ_THREADS) as pool:
        futs = {pool.submit(read_to_grid, planetary_computer.sign(it).assets["vv"].href, epsg, bounds, res,
                            Resampling.average): (d, k) for k, (d, it) in enumerate(jobs)}
        for f in cf.as_completed(futs):
            raw[futs[f]] = f.result()
    out = {}
    for (d, k) in sorted(raw):
        a = raw[(d, k)]
        out[d] = a if d not in out else np.where(a > 0, a, out[d])
    with np.errstate(divide="ignore", invalid="ignore"):
        return {d: np.where(a > 0, 10 * np.log10(a), np.nan).astype("float32") for d, a in out.items()}


def pass_db(items, epsg, bounds, res):
    """One pass (one or more scenes of the same day) to a VV dB grid; unreadable pixels NaN."""
    return read_passes({"one": items}, epsg, bounds, res)["one"]


def worldcover(cat, bbox, epsg, bounds, res):
    import planetary_computer
    from rasterio.enums import Resampling
    items = [i for i in cat.search(collections=["esa-worldcover"], bbox=bbox).items() if "2021" in i.id]
    h, w = shape_of(bounds, res)
    out = np.zeros((h, w), "uint8")
    for it in items:
        a = read_to_grid(planetary_computer.sign(it).assets["map"].href, epsg, bounds, res, Resampling.nearest)
        out = np.where(out == 0, a.astype("uint8"), out)
    return out


def orbit(it):
    return (it.properties.get("sat:orbit_state"), it.properties.get("sat:relative_orbit"))


def by_day(items):
    d = {}
    for it in items:
        d.setdefault(it.properties["datetime"][:10], []).append(it)
    return d


# ---------- images ----------

IMAGE_PX, IMAGE_QUALITY = 384, 80   # longest side and WebP quality of the evidence images


def save_image(arr, path, kind, mask=None, max_px=IMAGE_PX):
    """Render a grid as a WebP image at most max_px on its longest side. The full grid is
    drawn first and then averaged down, which also evens out radar speckle; the outline edge
    is drawn after shrinking so it stays one pixel wide and sharp."""
    from PIL import Image
    if kind == "radar":
        g = np.clip((np.nan_to_num(arr, nan=-25) + 25) / 25, 0, 1)
        rgb = np.stack([g, g, g], -1)
    else:  # change, drawn for the site's dark page: no change is the page's own dark blue,
        # ground that turned darker brightens toward water blue, unreadable pixels are slate.
        v = np.clip(np.nan_to_num(arr) / (2 * CUTOFF_DB), 0, 1) ** 0.8
        dark, water = np.array([7, 22, 41]) / 255, np.array([150, 210, 245]) / 255
        rgb = dark + (water - dark) * v[..., None]
        rgb[np.isnan(arr)] = np.array([52, 66, 88]) / 255
    img = Image.fromarray((rgb * 255).astype("uint8"))
    h, w = arr.shape
    scale = min(1.0, max_px / max(h, w))
    size = (max(1, round(w * scale)), max(1, round(h * scale)))
    if size != (w, h):
        img = img.resize(size, Image.Resampling.BOX)
    if mask is not None:
        m = np.asarray(Image.fromarray(mask.astype("uint8") * 255).resize(size, Image.Resampling.NEAREST)) > 0
        edge = m & ~(np.roll(m, 1, 0) & np.roll(m, -1, 0) & np.roll(m, 1, 1) & np.roll(m, -1, 1))
        px = np.array(img)
        px[edge] = (217, 64, 26)
        img = Image.fromarray(px)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "WEBP", quality=IMAGE_QUALITY, method=6)


# ---------- measurement ----------

def pick_first(pool):
    """The earliest pass after the event (nearest the flood's peak)."""
    return min(pool, key=lambda c: (c[0], -c[3]))


def pick_latest(pool):
    """The most recent pass after the event."""
    return max(pool, key=lambda c: (c[0], c[3]))


def pick_nearest(target):
    return lambda pool: min(pool, key=lambda c: (abs((day(c[0]) - target).days), -c[3]))


AFTER_PASSES = {"first": pick_first, "latest": pick_latest}


def measure(cat, subject, bbox, rings, event_date, as_of, post_date=None, grid=None, cutoff_db=None,
            want_arrays=False):
    """Evidence and coverage for one flood and one after-pass (the latest, or the one nearest
    post_date). Returns (evidence, coverage, arrays or None)."""
    picks = {"nearest": pick_nearest(day(post_date))} if post_date else {"latest": pick_latest}
    results, cov = measure_passes(cat, subject, bbox, rings, event_date, as_of, picks, grid, cutoff_db)
    r = next((r for r in results if r.get("evidence")), {})
    return r.get("evidence"), cov, r.get("arrays")


def measure_passes(cat, subject, bbox, rings, event_date, as_of, picks=None, grid=None, cutoff_db=None):
    """Evidence for one flood against each after-pass in picks ({name: chooser}; default: the
    first and the latest pass after the event). Passes that turn out the same are measured once
    and the record names every role it fills. Returns ([{"roles", "evidence", "arrays"}], coverage)."""
    picks = picks or AFTER_PASSES
    cutoff_db = CUTOFF_DB if cutoff_db is None else cutoff_db
    t0 = time.time()
    now = utc_now()
    if grid:
        epsg, bounds, res = grid; crop_share = 1.0
    else:
        epsg, bounds, res, crop_share = make_grid(bbox, rings)
    if crop_share is None:
        crop_share = outline_share_inside(rings, epsg, bounds) if rings else None
        bbox = grid_lonlat_box(bbox, epsg, bounds)  # search and judge coverage on the measured part only
    ev = day(event_date)
    as_of_d = day(as_of)
    pre_start, pre_end = ev - datetime.timedelta(days=PRE_DAYS), ev - datetime.timedelta(days=PRE_GAP_DAYS)
    items = [i for i in cat.search(collections=["sentinel-1-rtc"], bbox=bbox,
                                   datetime=f"{pre_start.isoformat()}/{as_of_d.isoformat()}T23:59:59Z").items()
             if day(i.properties["datetime"]) <= as_of_d]
    cov = {"kind": "coverage", "subject": subject, "hazard": "flood",
           "sensor": "Sentinel-1 RTC, VV (Microsoft Planetary Computer)",
           "window": {"before_start": pre_start.isoformat(), "before_end": pre_end.isoformat(),
                      "after_start": ev.isoformat(), "as_of": as_of_d.isoformat()},
           "computed_at": iso(now)}
    after = [i for i in items if day(i.properties["datetime"]) >= ev]
    after_days = sorted(by_day(after))
    cov["passes_after"] = len(after_days)
    cov["first_pass_after"] = after_days[0] if after_days else None
    cov["days_event_to_first_pass"] = (day(after_days[0]) - ev).days if after_days else None
    cov["latest_pass"] = max((i.properties["datetime"][:10] for i in items), default=None)

    def finish(status, reason=None, results=()):
        cov["status"] = status
        if reason:
            cov["reason"] = reason
        cov["seconds"] = round(time.time() - t0, 1)
        return list(results), cov

    if not items:
        cov["passes_before"] = 0
        return finish("outside_coverage", "no Sentinel-1 RTC pass over the outline in the window")
    if not after:
        cov["passes_before"] = len(by_day([i for i in items if day(i.properties["datetime"]) <= pre_end]))
        if (as_of_d - ev).days <= WAIT_DAYS:
            return finish("waiting_for_pass")
        return finish("cannot_say", f"no pass after the event in {(as_of_d - ev).days} days")
    # Candidate after-passes: one per day and orbit, with the share of the outline its scenes cover.
    cands = []
    for dd, its in by_day(after).items():
        for o in {orbit(i) for i in its}:
            group = [i for i in its if orbit(i) == o]
            cands.append((dd, o, group, footprint_share(group, bbox, rings)))
    good = [c for c in cands if c[3] >= GOOD_FOOTPRINT]
    pool = good or [max(cands, key=lambda c: c[3])]
    chosen = {}  # (day, orbit) -> {"cand", "roles"}; one entry per distinct pass
    for role, pick in picks.items():
        c = pick(pool)
        chosen.setdefault((c[0], c[1]), {"cand": c, "roles": []})["roles"].append(role)
    # Before passes for each chosen pass, from its own orbit; then one parallel read of everything.
    reads = {}
    for p in chosen.values():
        post_day, orb, post_items, post_share = p["cand"]
        pre_by = by_day([i for i in items if orbit(i) == orb and pre_start <= day(i.properties["datetime"]) <= pre_end])
        pre_days = sorted(dd for dd, its in pre_by.items() if footprint_share(its, bbox, rings) >= MIN_PRE_FOOTPRINT)
        p.update(pre_by=pre_by, n_before=len(pre_days), pre_days=pre_days[-MAX_PRE:])
        if len(pre_days) < 2:
            p["status"] = "cannot_say"
            p["reason"] = f"{len(pre_days)} pass(es) before the event from the same orbit cover the outline; 2 needed"
            continue
        okey = f"{orb[0]}{orb[1]}"
        p["keys"] = [f"{okey}|{d}" for d in p["pre_days"]]
        p["after_key"] = f"after|{post_day}|{okey}"
        for k, d in zip(p["keys"], p["pre_days"]):
            reads[k] = pre_by[d]
        reads[p["after_key"]] = post_items
    grids = read_passes(reads, epsg, bounds, res) if reads else {}
    shared = {}  # land cover and outline mask, read once for all passes

    def land_mix(mask, wc):
        n = int(mask.sum())
        if not n:
            return {}
        out = {}
        vals, counts = np.unique(wc[mask], return_counts=True)
        for v, c in zip(vals, counts):
            name = LAND.get(int(v), "unmapped")
            out[name] = out.get(name, 0) + int(c)
        return {k: round(v / n, 3) for k, v in sorted(out.items(), key=lambda kv: -kv[1])}

    def measure_one(p):
        post_day, orb, post_items, post_share = p["cand"]
        pre_days, pre_by = p["pre_days"], p["pre_by"]
        pre = np.stack([grids[k] for k in p["keys"]])
        with np.errstate(all="ignore"), warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)  # pixels no before-pass could read stay NaN
            before = np.nanmedian(pre, axis=0)
        after_db = grids[p["after_key"]]
        if "wc" not in shared:
            shared["wc"] = worldcover(cat, bbox, epsg, bounds, res)
            shared["inside"] = outline_mask(rings, epsg, bounds, res) if rings else np.ones(before.shape, bool)
        wc, inside = shared["wc"], shared["inside"]
        readable = np.isfinite(before) & np.isfinite(after_db)
        valid_share = float(readable[inside].mean()) if inside.any() else 0.0
        if valid_share < 0.5:
            p["status"] = "cannot_say"
            p["reason"] = f"only {valid_share:.0%} of the outline readable in both images"
            return None
        with np.errstate(invalid="ignore"):
            drop = before - after_db
            flooded = readable & inside & (drop >= cutoff_db) & (before >= WATER_DARK_DB) & (wc != WORLDCOVER_WATER)
        px_ha = res * res / 1e4
        n_flood = int(flooded.sum())
        n_inside = max(int((inside & readable).sum()), 1)
        if AREA_REPORTED:
            area = {"flooded_area_ha": round(n_flood * px_ha, 1),
                    "flooded_share_of_outline": round(n_flood / n_inside, 4),
                    "land_in_flooded_area": land_mix(flooded, wc)}
        else:  # the held-out test failed: no area figures; land context covers the whole outline
            area = {"land_in_outline": land_mix(inside & readable, wc)}
        evidence = {
            "kind": "evidence", "subject": subject, "hazard": "flood", "method": METHOD, "method_version": METHOD_VERSION,
            "after_pass": p["roles"],
            "settings": {"cutoff_db": cutoff_db, "water_dark_db": WATER_DARK_DB, "before_days": PRE_DAYS,
                         "pixel_m": res, "orbit": list(orb), "epsg": epsg, "bounds": [round(b) for b in bounds]},
            "inputs": {"before": [{"date": d, "scenes": [i.id for i in pre_by[d]]} for d in pre_days],
                       "after": {"date": post_day, "days_after_event": (day(post_day) - ev).days,
                                 "outline_share": round(post_share, 3), "scenes": [i.id for i in post_items]},
                       "land_cover": "ESA WorldCover 2021"},
            "results": dict({"area_reported": AREA_REPORTED,
                             "outline_share_measured": None if crop_share is None else round(crop_share, 3),
                             "readable_share": round(valid_share, 3),
                             "median_drop_db_in_outline": round(float(np.nanmedian(drop[inside & readable])), 2),
                             "share_of_outline_dropped_3db": round(float(((drop >= 3.0) & inside & readable).sum()) / n_inside, 4)},
                            **area),
            "acquired_until": max(pre_days + [post_day]), "computed_at": iso(now), "code_version": code_version(),
        }
        p["status"] = "measured"
        return {"roles": p["roles"], "evidence": evidence,
                "arrays": {"before": before, "after": after_db, "drop": drop, "flooded": flooded, "inside": inside,
                           "readable": readable, "worldcover": wc, "res": res}}

    results = []
    for p in chosen.values():
        if "keys" in p:
            r = measure_one(p)
            if r:
                results.append(r)
    # Coverage: one entry per after-pass role; the top-level fields follow the first role listed.
    cov["after_passes"] = {}
    for p in chosen.values():
        post_day, orb, _, post_share = p["cand"]
        entry = {"date": post_day, "days_after_event": (day(post_day) - ev).days, "orbit": list(orb),
                 "outline_share": round(post_share, 3), "passes_before": p["n_before"], "status": p["status"]}
        if p.get("reason"):
            entry["reason"] = p["reason"]
        for role in p["roles"]:
            cov["after_passes"][role] = entry
    lead = next(p for p in chosen.values() if list(picks)[0] in p["roles"])
    cov["orbit"] = list(lead["cand"][1])
    cov["after_pass_outline_share"] = round(lead["cand"][3], 3)
    cov["passes_before"] = lead["n_before"]
    if results:
        return finish("measured", results=results)
    return finish("cannot_say", lead.get("reason"))


# ---------- runner ----------

def append_jsonl(path, rec):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")


def last_coverage(subject):
    best = None
    for d in sorted((ROOT / "records").glob("*-*")):
        p = d / "coverage.jsonl"
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                r = json.loads(line)
                if r.get("hazard") == "flood" and r.get("subject") == subject and (best is None or r["computed_at"] >= best["computed_at"]):
                    best = r
    return best


def has_new_pass(cat, bbox, since):
    """True when Sentinel-1 RTC has any scene over bbox acquired after the date `since`.
    A last pass dated today leaves nothing newer to find. If the search itself fails, the flood
    is measured anyway (measure_passes has its own error handling), so one bad answer cannot
    stop the run."""
    now = utc_now()
    start = day(since) + datetime.timedelta(days=1)
    if start > now.date():
        return False
    try:
        items = cat.search(collections=["sentinel-1-rtc"], bbox=bbox, datetime=f"{start.isoformat()}/{iso(now)}",
                           max_items=1).item_collection()
    except Exception:
        return True
    return len(items) > 0


def main(argv):
    import pystac_client
    only = None; dry = False; new_only = False
    args = argv[1:]
    while args:
        a = args.pop(0)
        if a == "--only":
            only = args.pop(0)
        elif a == "--dry-run":
            dry = True
        elif a == "--new-passes-only":
            new_only = True
        else:
            raise SystemExit(__doc__)
    events = json.loads((ROOT / "data" / "events.json").read_text(encoding="utf-8"))
    floods = [e for e in events if e.get("c") == "floods" and (only is None or e["id"] == only)]
    cat = pystac_client.Client.open(MPC)
    now = utc_now()
    month = now.strftime("%Y-%m")
    summary = {}
    for e in floods:
        bbox = e.get("bb") or [e["lo"] - 0.05, e["la"] - 0.05, e["lo"] + 0.05, e["la"] + 0.05]
        if new_only:
            last = last_coverage(e["id"])
            since = last and (last.get("latest_pass") or (last.get("status") == "waiting_for_pass" and (e.get("f") or e["d"])[:10]))
            reason = (last or {}).get("reason", "")
            if since and not reason.startswith("processing error") and not has_new_pass(cat, bbox, since):
                summary["skipped, no new pass"] = summary.get("skipped, no new pass", 0) + 1
                continue
        try:
            results, cov = measure_passes(cat, e["id"], bbox, e.get("ol"), e.get("f") or e["d"], iso(now))
        except Exception as ex:  # one failed event must not stop the others
            results = []
            cov = {"kind": "coverage", "subject": e["id"], "hazard": "flood", "status": "cannot_say",
                   "reason": f"processing error: {type(ex).__name__}", "computed_at": iso(now)}
        summary[cov["status"]] = summary.get(cov["status"], 0) + 1
        line = f"{e['id']:>10s} {cov['status']:17s} {cov.get('seconds', '-'):>6}s  {e['t'][:44]}"
        if not results and cov.get("reason"):
            line += f"  ({cov['reason']})"
        print(line, flush=True)
        for role, entry in cov.get("after_passes", {}).items():
            if entry["status"] != "measured":
                print(f"{'':>30s}{role:>7s}: {entry['date']} (+{entry['days_after_event']} d) {entry['status']}"
                      f"  ({entry.get('reason', '')})", flush=True)
        for r in results:
            ev = r["evidence"]; res_ = ev["results"]; a = ev["inputs"]["after"]
            print(f"{'':>30s}{'+'.join(r['roles']):>7s}: {a['date']} (+{a['days_after_event']} d)  median drop "
                  f"{res_['median_drop_db_in_outline']} dB, dropped 3 dB+ {res_['share_of_outline_dropped_3db']:.1%} of outline, "
                  f"px {ev['settings']['pixel_m']} m, outline measured {res_['outline_share_measured']}", flush=True)
        if dry:
            continue
        for r in results:
            ev, arr = r["evidence"], r["arrays"]
            rel = f"assets/evidence/{e['id']}/{ev['inputs']['after']['date']}"
            d = ROOT / rel
            save_image(arr["before"], d / "before.webp", "radar", arr["inside"])
            save_image(arr["after"], d / "after.webp", "radar", arr["inside"])
            save_image(arr["drop"], d / "change.webp", "change", arr["inside"])
            ev["images"] = {k: f"{rel}/{k}.webp" for k in ("before", "after", "change")}
            append_jsonl(ROOT / "records" / month / "evidence.jsonl", ev)
        append_jsonl(ROOT / "records" / month / "coverage.jsonl", cov)
    print("statuses:", summary)


if __name__ == "__main__":
    main(sys.argv)
