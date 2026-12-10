#!/usr/bin/env python3
"""Snapshot NASA EONET events from the last 30 days into data/events.json.

    python3 fetch_data.py              # query EONET and rewrite data/events.json and data/meta.json
    python3 fetch_data.py --days 30    # same, window length in days (default 30)
    python3 fetch_data.py --from-dir path/to/dir   # convert saved responses (eonet_<category>.json) instead

Source: the NASA Earth Observatory Natural Event Tracker (EONET) v3 API,
https://eonet.gsfc.nasa.gov/docs/v3. EONET needs no API key and publishes no
formal rate limit; this script makes one request per category (thirteen in all,
plus a follow-up only when a window has to be split), pauses one second between
requests and identifies itself with a User-Agent that names this repository.

Endpoint, one call per category:
  https://eonet.gsfc.nasa.gov/api/v3/categories/<category>?status=all&days=<N>&limit=<LIMIT>
EONET caps a response at the requested limit and offers no offset parameter, so
when a response comes back exactly at the limit the window is split in half
with start= and end= (ISO dates) and both halves are requested again, until
every window is under the limit. Events seen in more than one window are
merged by id.

Outputs
  data/events.json  one compact record per event whose most recent observation
                    falls inside the window, newest first
  data/meta.json    snapshot time (UTC), window, per-category counts and errors,
                    the endpoints used and the request count

Short keys in events.json
  id  EONET event id              t   title
  c   category id (titles are in meta.json under "categories")
  d   date of the most recent observation (ISO 8601, UTC)
  f   date of the first observation in EONET's record, only when it differs from d
  n   number of observations (geometry entries) in EONET's record
  la, lo  latitude and longitude of the most recent observation; for a
          Polygon this is the centroid of the outer ring (flag g = "Polygon")
  m, mu   magnitude value and unit of the most recent observation, when EONET gives one
  s   source URL (the first source EONET lists), else the EONET API link; kept
      only when it is an http:// or https:// address, otherwise an empty string
  si  source id (for example "InciWeb", "SIVolcano", "GDACS")
  x   date the event was closed, when EONET has closed it
  ol  outline of the most recent observation when it is a Polygon or MultiPolygon:
      a list of outer rings, each a list of [lon, lat] pairs rounded to 4 decimals and
      thinned to at most MAX_RING_POINTS points (at most MAX_RINGS rings, largest first)
  bb  bounding box of all outer rings, [west, south, east, north]

Nobody reviews a snapshot before it is published, so three guards keep a
malformed or tampered response from reaching the page as it came: a link is
kept only when it is an http:// or https:// address (anything else, such as
javascript: or data:, is dropped and the title is shown as plain text); a title
longer than MAX_TITLE characters is cut; and at most MAX_EVENTS events are
kept, newest first. What the guards did is recorded in meta.json under
"guards" and printed in the run log.
"""
import datetime
import json
import pathlib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent
OUT = ROOT / "data"
API = "https://eonet.gsfc.nasa.gov/api/v3/categories/"
# EONET's thirteen categories and their titles (https://eonet.gsfc.nasa.gov/api/v3/categories).
# The title from a response is preferred; these are the fallback when a category has no events.
CATEGORIES = {
    "drought": "Drought", "dustHaze": "Dust and Haze", "earthquakes": "Earthquakes", "floods": "Floods",
    "landslides": "Landslides", "manmade": "Manmade", "seaLakeIce": "Sea and Lake Ice",
    "severeStorms": "Severe Storms", "snow": "Snow", "tempExtremes": "Temperature Extremes",
    "volcanoes": "Volcanoes", "waterColor": "Water Color", "wildfires": "Wildfires",
}
LIMIT = 1000           # per request; a response at exactly this size triggers a window split
PAUSE = 1.0            # seconds between requests
TIMEOUT = 60           # seconds per request
RETRIES = 2            # extra attempts on a network or 5xx error
USER_AGENT = "terramotus/2.0 (+https://github.com/phagehunter/terramotus)"
# Guards against a malformed or tampered response. For scale, the snapshots up to November 2026
# held between 723 and 934 events; on 22 November the longest title was 73 characters and the
# longest link 87.
MAX_TITLE = 200        # characters; a longer title is cut
MAX_URL = 2000         # characters; a longer link is dropped
MAX_EVENTS = 5000      # events kept, newest first
MAX_RINGS = 4          # outer rings kept per outline, largest first
MAX_RING_POINTS = 120  # points kept per ring (thinned evenly)


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def get(url, attempt=0):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code >= 500 and attempt < RETRIES:
            time.sleep(PAUSE * (attempt + 2))
            return get(url, attempt + 1)
        raise RuntimeError(f"HTTP {e.code}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        if attempt < RETRIES:
            time.sleep(PAUSE * (attempt + 2))
            return get(url, attempt + 1)
        raise RuntimeError(str(e.reason if hasattr(e, "reason") else e)) from e


def fetch_category(cat, start, end, days, stats):
    """Return the events of one category inside [start, end], splitting the window when a response hits the limit."""
    def request(params):
        url = API + cat + "?" + urllib.parse.urlencode(params)
        stats["requests"] += 1
        stats["urls"].append(url)
        if stats["requests"] > 1:
            time.sleep(PAUSE)
        return get(url)

    def window(s, e, depth=0):
        params = {"status": "all", "limit": LIMIT}
        if depth == 0:
            params["days"] = days
        else:
            params.update({"start": s.date().isoformat(), "end": e.date().isoformat()})
        data = request(params)
        events = data.get("events") or []
        if len(events) >= LIMIT and (e - s) > datetime.timedelta(days=1):
            mid = s + (e - s) / 2
            stats["splits"] += 1
            log(f"  {cat}: {len(events)} events hit the limit, splitting {s.date()}..{e.date()}")
            return window(s, mid, depth + 1) + window(mid, e, depth + 1)
        return events

    return window(start, end)


def parse_date(s):
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(datetime.timezone.utc)


def point_of(geometry):
    """[lon, lat] of a Point, or the centroid of a Polygon's outer ring (or the first ring of a MultiPolygon)."""
    c = geometry.get("coordinates")
    t = geometry.get("type")
    if t == "Point" and isinstance(c, list) and len(c) >= 2:
        return float(c[0]), float(c[1])
    ring = None
    if t == "Polygon" and c:
        ring = c[0]
    elif t == "MultiPolygon" and c and c[0]:
        ring = c[0][0]
    if ring:
        pts = [p for p in ring if isinstance(p, list) and len(p) >= 2]
        if pts:
            lon = sum(p[0] for p in pts) / len(pts)
            lat = sum(p[1] for p in pts) / len(pts)
            # Some GDACS flood polygons arrive as [lat, lon] instead of GeoJSON's [lon, lat].
            # Swap back when the pair is impossible as given; a swapped pair that still falls
            # inside both ranges cannot be told apart and is passed through as EONET gives it.
            if abs(lat) > 90 and abs(lon) <= 90:
                lon, lat = lat, lon
            return lon, lat
    return None, None


def outline_of(geometry):
    """(rings, bbox) for a Polygon or MultiPolygon, else (None, None).

    rings: up to MAX_RINGS outer rings, largest first, each thinned to at most
    MAX_RING_POINTS [lon, lat] pairs rounded to 4 decimals (about 11 m). Rings that
    arrive as [lat, lon] (the GDACS quirk handled in point_of) are swapped back by the
    same rule: only when the pair is impossible as given.
    """
    c = geometry.get("coordinates")
    t = geometry.get("type")
    if t == "Polygon" and c:
        outers = [c[0]]
    elif t == "MultiPolygon" and c:
        outers = [poly[0] for poly in c if poly]
    else:
        return None, None
    rings = []
    for ring in outers:
        pts = [[float(p[0]), float(p[1])] for p in ring if isinstance(p, list) and len(p) >= 2]
        if len(pts) < 3:
            continue
        if abs(sum(p[1] for p in pts) / len(pts)) > 90 and abs(sum(p[0] for p in pts) / len(pts)) <= 90:
            pts = [[p[1], p[0]] for p in pts]
        if any(abs(p[1]) > 90 or abs(p[0]) > 180 for p in pts):
            continue
        rings.append(pts)
    if not rings:
        return None, None
    rings.sort(key=len, reverse=True)
    rings = rings[:MAX_RINGS]
    out = []
    for pts in rings:
        step = max(1, -(-len(pts) // MAX_RING_POINTS))
        thin = pts[::step]
        if thin[-1] != pts[-1]:
            thin.append(pts[-1])
        out.append([[round(x, 4), round(y, 4)] for x, y in thin])
    xs = [p[0] for r in out for p in r]
    ys = [p[1] for r in out for p in r]
    return out, [min(xs), min(ys), max(xs), max(ys)]


def safe_url(*candidates):
    """The first candidate that is a plain http:// or https:// address, else an empty string.

    build.py writes this value into href="…". HTML escaping there stops markup, but it does
    not stop a javascript: or data: address, so the scheme is checked here by its literal
    prefix. Addresses with spaces or control characters, which browsers quietly strip before
    reading the scheme, are refused along with the rest.
    """
    for u in candidates:
        if not isinstance(u, str):
            continue
        u = u.strip()
        if not u.lower().startswith(("http://", "https://")) or len(u) > MAX_URL:
            continue
        if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in u):
            continue
        try:
            if not urllib.parse.urlsplit(u).netloc:
                continue
        except ValueError:
            continue
        return u
    return ""


def clip_title(title):
    """The title as text, cut to MAX_TITLE characters with an ellipsis when it is longer."""
    t = title.strip() if isinstance(title, str) else ""
    return t if len(t) <= MAX_TITLE else t[:MAX_TITLE - 1].rstrip() + "…"


def compact(event, since, flagged=None):
    """One compact record, or None when the event has no dated observation inside the window.

    flagged, when given, collects the ids of events whose link was rejected ("links") or
    whose title was cut ("titles").
    """
    geoms = [g for g in event.get("geometry") or [] if g.get("date")]
    if not geoms:
        return None
    geoms.sort(key=lambda g: g["date"])
    latest, first = geoms[-1], geoms[0]
    latest_dt = parse_date(latest["date"])
    if latest_dt < since:
        return None
    cat = (event.get("categories") or [{}])[0]
    cat_id = cat.get("id") or "unknown"
    lon, lat = point_of(latest)
    src = (event.get("sources") or [{}])[0]
    rec = {
        "id": event["id"],
        "t": clip_title(event.get("title")),
        "c": cat_id,
        "d": latest_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "n": len(geoms),
    }
    first_dt = parse_date(first["date"])
    if first_dt != latest_dt:
        rec["f"] = first_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    if lat is not None:
        rec["la"] = round(lat, 3)
        rec["lo"] = round(lon, 3)
        if latest.get("type") != "Point":
            rec["g"] = latest.get("type")
            rings, bbox = outline_of(latest)
            if rings:
                rec["ol"] = rings
                rec["bb"] = bbox
    if latest.get("magnitudeValue") is not None:
        rec["m"] = latest["magnitudeValue"]
        if latest.get("magnitudeUnit"):
            rec["mu"] = latest["magnitudeUnit"]
    rec["s"] = safe_url(src.get("url"), event.get("link"))
    if flagged is not None:
        given = src.get("url") or event.get("link") or ""
        if rec["s"] != (given.strip() if isinstance(given, str) else given):
            flagged["links"].add(rec["id"])
        if isinstance(event.get("title"), str) and rec["t"] != event["title"].strip():
            flagged["titles"].add(rec["id"])
    if src.get("id"):
        rec["si"] = src["id"]
    if event.get("closed"):
        rec["x"] = parse_date(event["closed"]).strftime("%Y-%m-%dT%H:%M:%SZ")
    return rec


def main(argv):
    days = 30
    from_dir = None
    args = argv[1:]
    while args:
        a = args.pop(0)
        if a == "--days":
            days = int(args.pop(0))
        elif a == "--from-dir":
            from_dir = pathlib.Path(args.pop(0))
        else:
            raise SystemExit(__doc__)

    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    since = now - datetime.timedelta(days=days)
    stats = {"requests": 0, "splits": 0, "urls": []}
    per_cat = {}
    raw = {}
    for cat in CATEGORIES:
        try:
            if from_dir:
                data = json.loads((from_dir / f"eonet_{cat}.json").read_text(encoding="utf-8"))
                events = data.get("events") or []
                per_cat[cat] = {"title": data.get("title") or CATEGORIES[cat]}
            else:
                log(f"{cat}: requesting")
                events = fetch_category(cat, since, now, days, stats)
                per_cat[cat] = {"title": next((c["title"] for e in events for c in e.get("categories", []) if c.get("id") == cat), CATEGORIES[cat])}
            raw[cat] = events
            per_cat[cat]["returned"] = len(events)
        except Exception as e:  # one failed category must not blank the others
            log(f"{cat}: FAILED {e}")
            per_cat[cat] = {"title": CATEGORIES[cat], "returned": 0, "error": str(e)}
            raw[cat] = []

    titles = {c: v["title"] for c, v in per_cat.items()}
    flagged = {"links": set(), "titles": set()}
    seen = {}
    for cat in CATEGORIES:
        for ev in raw[cat]:
            rec = compact(ev, since, flagged)
            if rec is None:
                continue
            prev = seen.get(rec["id"])
            if prev is None or rec["d"] > prev["d"]:
                seen[rec["id"]] = rec
    events = sorted(seen.values(), key=lambda r: (r["d"], r["t"]), reverse=True)
    guards = {"links_rejected": len(flagged["links"]), "titles_cut": len(flagged["titles"]),
              "events_dropped": max(0, len(events) - MAX_EVENTS)}
    events = events[:MAX_EVENTS]
    for cat in CATEGORIES:
        per_cat[cat]["events"] = sum(1 for r in events if r["c"] == cat)

    meta = {
        "source": "NASA Earth Observatory Natural Event Tracker (EONET) v3",
        "source_url": "https://eonet.gsfc.nasa.gov/",
        "api_docs": "https://eonet.gsfc.nasa.gov/docs/v3",
        "endpoint": API + "<category>?status=all&days=" + str(days) + "&limit=" + str(LIMIT),
        "snapshot": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "window_days": days,
        "window_start": since.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "events": len(events),
        "observations": sum(r["n"] for r in events),
        "categories": per_cat,
        "failed": [c for c in CATEGORIES if "error" in per_cat[c]],
        "requests": stats["requests"],
        "window_splits": stats["splits"],
        "from_saved_responses": bool(from_dir),
        "guards": guards,
    }
    OUT.mkdir(exist_ok=True)
    (OUT / "events.json").write_text(json.dumps(events, separators=(",", ":"), ensure_ascii=False) + "\n", encoding="utf-8")
    (OUT / "meta.json").write_text(json.dumps(meta, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    log(f"wrote data/events.json ({len(events)} events, {meta['observations']} observations) and data/meta.json; "
        f"{stats['requests']} requests, {stats['splits']} window splits, failed: {meta['failed'] or 'none'}")
    if any(guards.values()):
        log(f"guards: {guards['links_rejected']} links rejected (not http or https), {guards['titles_cut']} titles cut "
            f"to {MAX_TITLE} characters, {guards['events_dropped']} events dropped over the cap of {MAX_EVENTS}")
    if len(meta["failed"]) == len(CATEGORIES):
        raise SystemExit("every category failed; leaving the previous snapshot in place is up to the caller")


if __name__ == "__main__":
    main(sys.argv)
