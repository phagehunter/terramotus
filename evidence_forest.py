#!/usr/bin/env python3
"""Check forest-clearing hotspots against Sentinel-2: did the trees under the alerts lose greenness?

    python3 evidence_forest.py                 # every hotspot from the latest hotspot run
    python3 evidence_forest.py --only <id>     # one hotspot id
    python3 evidence_forest.py --dry-run       # measure, print, write nothing

Needs numpy, rasterio, pystac-client, planetary-computer, pyproj, Pillow (requirements-evidence.txt)
and the Global Nature Watch data key that hotspots.py uses (never printed).

Method (ndvi_drop, version 2)
  Place: the hotspot's busiest 0.1-degree square, on a 10 m grid.
  Alerts: the pixels counted by hotspots.py (same rule, same data version and window), each with
  its own alert date. All alert pixels of any kind in the window are also read, to keep them out
  of the comparison forest.
  Images: Sentinel-2 L2A from Microsoft Planetary Computer, no key. Clear pixels are those the
  scene classification marks as vegetation or bare ground, in 1 km blocks that pass a haze test:
  the darkest tenth of the block's canopy pixels must have blue reflectance under HAZE_BLUE_P10.
  Canopy is dark in blue; thin cloud and smoke brighten it. In before images, canopy pixels are
  those with NDVI of at least HAZE_GREEN_NDVI in that image; in after images, those that were
  forest in the before composite (NDVI at least FOREST_NDVI), however green they look now, since
  heavy haze lowers NDVI too. Blocks with too few canopy pixels (dry-season ground, which is bright
  in blue anyway) are not judged.
  The scene classification alone let such haze through in version 1.
  Before: up to MAX_BEFORE clearest days from the same season a year earlier (from 30 days before
  the first alert to 30 days after the as-of date, minus 365 days), so dry season meets dry season
  and wet meets wet. Version 1 used 120 to 30 days before the first alert, which compared the dry
  season with the first rains in Zambia and Madagascar. When the same season has no clear day,
  the recent window is used instead and the record says so. Median NDVI.
  After: up to MAX_AFTER clearest scenes after the first alert. An alerted pixel uses only clear
  observations dated after its own alert; its after value is their median.
  Comparison forest: pixels with before NDVI of at least FOREST_NDVI, no alert of any kind within
  30 m, and within about 1 km of the counted alerts (same or neighboring 1 km block).
  Result: the mean NDVI drop (before minus after) on alerted pixels, minus the same on the
  comparison forest. Pass mark 1 of step 3: at least 0.10.
Status
  measured          at least MIN_ALERT_PX alerted pixels and MIN_REF_PX comparison pixels clear on both sides
  cannot_say        a reason is given (no clear image after the alerts yet, too few clear before, ...)
  outside_coverage  no Sentinel-2 scene over the square at all in the before window

Outputs (not written with --dry-run)
  records/<YYYY-MM>/evidence.jsonl and coverage.jsonl   one JSON line per hotspot, added only
  assets/evidence/<hotspot id>/<as-of date>/before.webp, after.webp, change.webp (384 px)
"""
import concurrent.futures as cf
import datetime
import json
import pathlib
import sys
import time
import warnings

import numpy as np

import evidence_floods as ef
import hotspots as hs

ROOT = pathlib.Path(__file__).resolve().parent
METHOD, METHOD_VERSION = "ndvi_drop", 2
COLLECTION = "sentinel-2-l2a"
BEFORE_DAYS = (120, 30)          # fallback ("recent") before window, days before the first alert
SAME_SEASON_PAD = 30              # days added on each side of the same-season window
HAZE_BLUE_P10 = 0.03              # reflectance; a 1 km block is hazy when its darkest tenth is brighter
MIN_BLOCK_CLEAR = 100             # green pixels a block needs for the haze test
HAZE_GREEN_NDVI = 0.5
MAX_BEFORE, MAX_AFTER = 4, 6
MAX_CLOUD_BEFORE, MAX_CLOUD_AFTER = 60, 90
CLEAR_SCL = (4, 5)               # vegetation, not vegetated (bare)
FOREST_NDVI = 0.6
NEAR_BLOCK_M = 1000
ALERT_MARGIN_PX = 3              # 30 m
MIN_ALERT_PX, MIN_REF_PX = 100, 1000
PASS_DROP = 0.10
HOTSPOT_THREADS = 4
ROW_LIMIT = 50000                # the data service returns at most this many rows; a full answer is split


def latest_hotspots():
    recs = []
    for d in sorted((ROOT / "records").glob("*-*")):
        p = d / "hotspots.jsonl"
        if p.exists():
            recs += [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()]
    if not recs:
        return []
    last = max(r["computed_at"] for r in recs)
    return [r for r in recs if r["computed_at"] == last]


# ---------- alert pixels ----------

def alert_pixels(version, start, end, bbox, counted=True):
    """[(lon, lat, date)] of alert pixels in bbox. counted=True uses the hotspot rule; otherwise
    every alert in the window of any confidence or system. Splits the box if an answer is too big."""
    if counted:
        sql = f"select longitude, latitude, gfw_integrated_dist_alerts__date from data where {hs.where(start, end)}"
    else:
        sql = ("select longitude, latitude, gfw_integrated_dist_alerts__date from data where "
               f"gfw_integrated_dist_alerts__date >= '{start}' and gfw_integrated_dist_alerts__date <= '{end}'")
    w, s, e, n = bbox
    geom = {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}
    st, out = hs.request("POST", f"/dataset/{hs.DATASET}/{version}/query/json", {"sql": sql, "geometry": geom})
    if st == 200 and out and isinstance(out.get("data"), list) and len(out["data"]) < ROW_LIMIT:
        return [(r["longitude"], r["latitude"], r["gfw_integrated_dist_alerts__date"]) for r in out["data"]]
    if e - w < 0.02:
        raise RuntimeError(f"alert pixels unreadable ({st})")
    mx, my = (w + e) / 2, (s + n) / 2
    return [p for b in ((w, s, mx, my), (mx, s, e, my), (w, my, mx, n), (mx, my, e, n))
            for p in alert_pixels(version, start, end, b, counted)]


def to_grid(points, epsg, bounds, res):
    """Rows, cols and dates of points inside the grid."""
    import pyproj
    if not points:
        return np.zeros(0, int), np.zeros(0, int), []
    tr = pyproj.Transformer.from_crs(4326, epsg, always_xy=True)
    xs, ys = tr.transform([p[0] for p in points], [p[1] for p in points])
    h, w = ef.shape_of(bounds, res)
    cols = np.floor((np.asarray(xs) - bounds[0]) / res).astype(int)
    rows = np.floor((bounds[3] - np.asarray(ys)) / res).astype(int)
    ok = (rows >= 0) & (rows < h) & (cols >= 0) & (cols < w)
    return rows[ok], cols[ok], [p[2] for p, k in zip(points, ok) if k]


def grow(mask, px):
    out = mask.copy()
    for _ in range(px):
        g = out.copy()
        g[1:] |= out[:-1]; g[:-1] |= out[1:]; g[:, 1:] |= out[:, :-1]; g[:, :-1] |= out[:, 1:]
        out = g
    return out


def near_blocks(mask, res):
    """Pixels in the same or a neighboring NEAR_BLOCK_M block as any masked pixel."""
    b = max(1, int(NEAR_BLOCK_M / res))
    h, w = mask.shape
    bh, bw = -(-h // b), -(-w // b)
    pad = np.zeros((bh * b, bw * b), bool)
    pad[:h, :w] = mask
    blocks = pad.reshape(bh, b, bw, b).any(axis=(1, 3))
    blocks = grow(blocks, 1)
    return np.repeat(np.repeat(blocks, b, 0), b, 1)[:h, :w]


# ---------- Sentinel-2 ----------

def scenes(cat, bbox, start, end, max_cloud):
    items = cat.search(collections=[COLLECTION], bbox=bbox, datetime=f"{start}/{end}",
                       query={"eo:cloud_cover": {"lt": max_cloud}}).item_collection()
    return list(items)


def pick_days(items, n, bbox):
    """Group scenes by day, keep days whose scenes cover most of the box, then the n clearest."""
    days = ef.by_day(items)
    ranked = []
    for d, its in days.items():
        share = ef.footprint_share(its, bbox, None, n=64)
        if share < 0.5:
            continue
        cloud = float(np.mean([i.properties.get("eo:cloud_cover", 100) for i in its]))
        ranked.append((cloud, d, its))
    ranked.sort(key=lambda x: (x[0], x[1]))
    return {d: its for _, d, its in ranked[:n]}


def read_day(its, epsg, bounds, res, canopy=None):
    """One day's scenes to (ndvi, red, green, blue) grids, NaN where not clear. canopy: the pixels
    the haze test judges (default: NDVI of at least HAZE_GREEN_NDVI in this image)."""
    import planetary_computer
    from rasterio.enums import Resampling
    bands = {}
    for it in its:
        sit = planetary_computer.sign(it)
        got = {k: ef.read_to_grid(sit.assets[k].href, epsg, bounds, res,
                                  Resampling.nearest if k == "SCL" else Resampling.bilinear)
               for k in ("B02", "B03", "B04", "B08", "SCL")}
        # Processing baseline 04.00 and later (from January 2022) store reflectance plus 1000.
        offset = 1000.0 if float(it.properties.get("s2:processing_baseline", "0") or 0) >= 4.0 else 0.0
        valid = got["B04"] > 0
        for k in ("B02", "B03", "B04", "B08"):
            got[k] = np.where(valid, np.maximum(got[k] - offset, 1.0), 0.0)
        for k, a in got.items():
            bands[k] = a if k not in bands else np.where(bands[k] > 0, bands[k], a)
    clear = np.isin(bands["SCL"], CLEAR_SCL) & (bands["B04"] > 0) & (bands["B08"] > 0)
    with np.errstate(divide="ignore", invalid="ignore"):
        ndvi = (bands["B08"] - bands["B04"]) / (bands["B08"] + bands["B04"])
    judged = clear & (canopy if canopy is not None else (ndvi >= HAZE_GREEN_NDVI))
    clear &= ~hazy_blocks(np.where(judged, bands["B02"] / 10000.0, np.nan), res)
    out = [np.where(clear, x, np.nan).astype("float32") for x in (ndvi, bands["B04"], bands["B03"], bands["B02"])]
    return out


def hazy_blocks(blue, res):
    """Mask of 1 km blocks whose darkest tenth of green pixels is brighter in blue than HAZE_BLUE_P10."""
    b = max(1, int(NEAR_BLOCK_M / res))
    h, w = blue.shape
    bh, bw = -(-h // b), -(-w // b)
    pad = np.full((bh * b, bw * b), np.nan, "float32")
    pad[:h, :w] = blue
    blocks = pad.reshape(bh, b, bw, b).transpose(0, 2, 1, 3).reshape(bh, bw, b * b)
    n = np.isfinite(blocks).sum(-1)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        p10 = np.nanpercentile(blocks, 10, axis=-1)
    hazy = (n >= MIN_BLOCK_CLEAR) & (p10 > HAZE_BLUE_P10)
    return np.repeat(np.repeat(hazy, b, 0), b, 1)[:h, :w]


def read_days(days, epsg, bounds, res, canopy=None):
    with cf.ThreadPoolExecutor(ef.READ_THREADS) as pool:
        futs = {d: pool.submit(read_day, its, epsg, bounds, res, canopy) for d, its in days.items()}
        return {d: f.result() for d, f in futs.items()}


def save_rgb(stack, path, mask=None):
    """True-color image from (red, green, blue) reflectance, NaN shown grey."""
    from PIL import Image
    r, g, b = stack
    rgb = np.stack([r, g, b], -1) / 10000.0
    rgb = np.clip((rgb - 0.0) / 0.15, 0, 1) ** 0.8
    rgb[np.isnan(rgb).any(-1)] = 0.85
    _save(rgb, path, mask)


def save_change(drop, path, mask=None):
    """NDVI drop: 0 or gain white, 0.5 and more deep red."""
    v = np.clip(np.nan_to_num(drop) / 0.5, 0, 1)
    rgb = np.stack([1 - 0.25 * v, 1 - 0.85 * v, 1 - 0.85 * v], -1)
    rgb[np.isnan(drop)] = 0.85
    _save(rgb, path, mask)


def _save(rgb, path, mask):
    from PIL import Image
    img = Image.fromarray((rgb * 255).astype("uint8"))
    h, w = rgb.shape[:2]
    scale = min(1.0, ef.IMAGE_PX / max(h, w))
    size = (max(1, round(w * scale)), max(1, round(h * scale)))
    if size != (w, h):
        img = img.resize(size, Image.Resampling.BOX)
    if mask is not None:
        m = np.asarray(Image.fromarray(mask.astype("uint8") * 255).resize(size, Image.Resampling.BOX)) > 40
        edge = m & ~(np.roll(m, 1, 0) & np.roll(m, -1, 0) & np.roll(m, 1, 1) & np.roll(m, -1, 1))
        px = np.array(img)
        px[edge] = (255, 196, 0)
        img = Image.fromarray(px)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "WEBP", quality=ef.IMAGE_QUALITY, method=6)


# ---------- measurement ----------

def measure(cat, h, as_of):
    """Returns (evidence or None, coverage, arrays or None)."""
    version = h["source"]["version"]
    start, end = h["source"]["window"]
    cell = max(h["alerted_area_by_cell_ha"], key=h["alerted_area_by_cell_ha"].get)
    w, s, size = hs.parse_cell(cell)
    bbox = [w, s, round(w + size, 4), round(s + size, 4)]
    epsg, bounds, res, _ = ef.make_grid(bbox)
    shape = ef.shape_of(bounds, res)
    first = datetime.date.fromisoformat(h["first_alert"])
    s0 = first - datetime.timedelta(days=365 + SAME_SEASON_PAD)
    s1 = as_of - datetime.timedelta(days=365 - SAME_SEASON_PAD)
    b0, b1 = first - datetime.timedelta(days=BEFORE_DAYS[0]), first - datetime.timedelta(days=BEFORE_DAYS[1])
    cov = {"kind": "coverage", "subject": h["id"], "hazard": "deforestation",
           "sensor": "Sentinel-2 L2A (Microsoft Planetary Computer)", "square": cell,
           "window": {"before_start": s0.isoformat(), "before_end": s1.isoformat(),
                      "after_start": (first + datetime.timedelta(days=1)).isoformat(), "as_of": as_of.isoformat()}}

    counted = alert_pixels(version, start, end, bbox, counted=True)
    every = alert_pixels(version, start, end, bbox, counted=False)
    rows, cols, dates = to_grid(counted, epsg, bounds, res)
    alert = np.zeros(shape, bool); alert[rows, cols] = True
    alert_day = np.zeros(shape, "int32")
    for r_, c_, d_ in zip(rows, cols, dates):
        alert_day[r_, c_] = max(alert_day[r_, c_], datetime.date.fromisoformat(d_).toordinal())
    r2, c2, _ = to_grid(every, epsg, bounds, res)
    any_alert = np.zeros(shape, bool); any_alert[r2, c2] = True
    any_alert |= alert

    baseline = "same_season_last_year"
    bdays = pick_days(scenes(cat, bbox, s0.isoformat(), s1.isoformat(), MAX_CLOUD_BEFORE), MAX_BEFORE, bbox)
    if not bdays:
        baseline = "recent"
        before_items = scenes(cat, bbox, b0.isoformat(), b1.isoformat(), MAX_CLOUD_BEFORE)
        if not before_items and not scenes(cat, bbox, b0.isoformat(), b1.isoformat(), 101):
            cov.update(status="outside_coverage", reason="no Sentinel-2 scene over the square in either before window")
            return None, cov, None
        bdays = pick_days(before_items, MAX_BEFORE, bbox)
        cov["window"].update(before_start=b0.isoformat(), before_end=b1.isoformat())
    after_items = scenes(cat, bbox, (first + datetime.timedelta(days=1)).isoformat(), as_of.isoformat(), MAX_CLOUD_AFTER)
    adays = pick_days(after_items, MAX_AFTER, bbox)
    cov.update(before_baseline=baseline, scenes_before=len(bdays), scenes_after=len(adays),
               latest_scene_after=max(adays) if adays else None)
    if not bdays:
        cov.update(status="cannot_say", reason="no Sentinel-2 day covering the square with under 60% cloud in either before window")
        return None, cov, None
    if not adays:
        cov.update(status="cannot_say", reason="no Sentinel-2 day covering the square since the first alert")
        return None, cov, None

    got_b = read_days(bdays, epsg, bounds, res)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        before = np.nanmedian(np.stack([got_b[d][0] for d in sorted(got_b)]), 0)
    got_a = read_days(adays, epsg, bounds, res, canopy=before >= FOREST_NDVI)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        before_rgb = [np.nanmedian(np.stack([got_b[d][k] for d in sorted(got_b)]), 0) for k in (1, 2, 3)]
        a_dates = sorted(got_a)
        a_stack = np.stack([got_a[d][0] for d in a_dates])
        a_ord = np.array([datetime.date.fromisoformat(d).toordinal() for d in a_dates])[:, None, None]
        after_alert = np.nanmedian(np.where(a_ord > alert_day[None], a_stack, np.nan), 0)
        median_alert_day = int(np.median(alert_day[alert])) if alert.any() else 0
        after_ref = np.nanmedian(np.where(a_ord > median_alert_day, a_stack, np.nan), 0)
        after_any = np.nanmedian(a_stack, 0)
        after_rgb = [np.nanmedian(np.stack([got_a[d][k] for d in a_dates]), 0) for k in (1, 2, 3)]

    ref = (before >= FOREST_NDVI) & ~grow(any_alert, ALERT_MARGIN_PX) & near_blocks(alert, res)
    a_ok = alert & np.isfinite(before) & np.isfinite(after_alert)
    r_ok = ref & np.isfinite(before) & np.isfinite(after_ref)
    n_a, n_r = int(a_ok.sum()), int(r_ok.sum())
    cov.update(alerted_pixels=int(alert.sum()), alerted_pixels_clear_both=n_a, comparison_pixels_clear_both=n_r)
    if n_a < MIN_ALERT_PX or n_r < MIN_REF_PX:
        why = []
        if n_a < MIN_ALERT_PX:
            why.append(f"{n_a} alerted pixels clear before and after (needs {MIN_ALERT_PX})")
        if n_r < MIN_REF_PX:
            why.append(f"{n_r} comparison forest pixels clear before and after (needs {MIN_REF_PX})")
        cov.update(status="cannot_say", reason="; ".join(why))
        return None, cov, None
    drop_a = float(np.mean(before[a_ok] - after_alert[a_ok]))
    drop_r = float(np.mean(before[r_ok] - after_ref[r_ok]))
    cov.update(status="measured")
    ev = {"kind": "evidence", "subject": h["id"], "hazard": "deforestation", "method": METHOD, "method_version": METHOD_VERSION,
          "settings": {"square": cell, "epsg": epsg, "bounds": list(bounds), "pixel_m": res, "clear_scl": list(CLEAR_SCL),
                       "before_baseline": baseline, "haze_blue_p10": HAZE_BLUE_P10,
                       "forest_ndvi_min": FOREST_NDVI, "near_block_m": NEAR_BLOCK_M, "alert_margin_m": ALERT_MARGIN_PX * res},
          "inputs": {"before": [{"date": d, "scenes": [i.id for i in bdays[d]]} for d in sorted(bdays)],
                     "after": [{"date": d, "scenes": [i.id for i in adays[d]]} for d in sorted(adays)],
                     "alerts": {"dataset": hs.DATASET, "version": version, "window": [start, end],
                                "counted_pixels": int(alert.sum()), "any_alert_pixels": int(any_alert.sum())}},
          "results": {"ndvi_drop_alerted": round(drop_a, 3), "ndvi_drop_comparison": round(drop_r, 3),
                      "ndvi_drop_excess": round(drop_a - drop_r, 3), "passes_0_10": drop_a - drop_r >= PASS_DROP,
                      "alerted_pixels_measured": n_a, "comparison_pixels_measured": n_r,
                      "share_of_alerted_pixels_measured": round(n_a / max(1, int(alert.sum())), 3),
                      "ndvi_before_alerted_median": round(float(np.median(before[a_ok])), 3),
                      "ndvi_after_alerted_median": round(float(np.median(after_alert[a_ok])), 3)}}
    arrays = {"before_rgb": before_rgb, "after_rgb": after_rgb, "drop": before - after_any, "alert": alert}
    return ev, cov, arrays


def run_one(cat, h, as_of, now, dry):
    t = time.time()
    try:
        ev, cov, arrays = measure(cat, h, as_of)
    except Exception as e:  # a failure becomes a recorded reason, not a stopped run
        ev, arrays = None, None
        cov = {"kind": "coverage", "subject": h["id"], "hazard": "deforestation",
               "sensor": "Sentinel-2 L2A (Microsoft Planetary Computer)", "status": "cannot_say",
               "reason": f"reading failed: {type(e).__name__}: {str(e)[:200]}"}
    stamp = {"acquired_until": as_of.isoformat(), "computed_at": now, "code_version": hs.code_version()}
    cov.update(stamp)
    if ev:
        ev.update(stamp)
        if not dry:
            folder = ROOT / "assets" / "evidence" / h["id"] / as_of.isoformat()
            save_rgb(arrays["before_rgb"], folder / "before.webp", arrays["alert"])
            save_rgb(arrays["after_rgb"], folder / "after.webp", arrays["alert"])
            save_change(arrays["drop"], folder / "change.webp", arrays["alert"])
            ev["images"] = {k: str((folder / f"{k}.webp").relative_to(ROOT)) for k in ("before", "after", "change")}
    return h, ev, cov, round(time.time() - t, 1)


def main(argv):
    import pystac_client
    warnings.filterwarnings("ignore", category=RuntimeWarning)   # all-cloud stacks give empty medians, handled as NaN
    dry = "--dry-run" in argv
    only = argv[argv.index("--only") + 1] if "--only" in argv else None
    hs.KEY = hs.api_key()
    t0 = time.time()
    now_dt = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    now = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    as_of = now_dt.date()
    spots = [h for h in latest_hotspots() if not only or h["id"] == only]
    cat = pystac_client.Client.open(ef.MPC)
    out = []
    with cf.ThreadPoolExecutor(HOTSPOT_THREADS) as pool:
        for h, ev, cov, secs in pool.map(lambda h: run_one(cat, h, as_of, now, dry), spots):
            res = ev["results"] if ev else {}
            print(f"{h['region'][:12]:12s} {h['id']:28s} {cov['status']:16s} {secs:5.0f} s  "
                  + (f"drop {res['ndvi_drop_alerted']:+.2f} vs {res['ndvi_drop_comparison']:+.2f} = {res['ndvi_drop_excess']:+.2f}  "
                     f"px {res['alerted_pixels_measured']}/{cov.get('alerted_pixels')}" if ev else cov.get("reason", "")), flush=True)
            out.append((h, ev, cov))
    measured = [ev for _, ev, _ in out if ev]
    passed = sum(1 for ev in measured if ev["results"]["passes_0_10"])
    print(f"hotspots {len(out)}; measured {len(measured)}; pass 0.10: {passed} of {len(measured)}"
          f" ({100 * passed / len(measured):.0f}%)" if measured else f"hotspots {len(out)}; measured 0")
    print(f"run seconds: {round(time.time() - t0)}")
    if dry:
        return
    month = now_dt.strftime("%Y-%m")
    for h, ev, cov in out:
        if ev:
            hs.append_jsonl(ROOT / "records" / month / "evidence.jsonl", ev)
        hs.append_jsonl(ROOT / "records" / month / "coverage.jsonl", cov)


if __name__ == "__main__":
    main(sys.argv)
