#!/usr/bin/env python3
"""Find published flood maps for each flood in data/events.json and record links to them.

    python3 links.py            # match and add new links to records/<YYYY-MM>/links.jsonl
    python3 links.py --dry-run  # print matches, write nothing

Standard library only. Two sources, read with one or two requests each per run:
  UNOSAT (UNITAR) products listed on the Humanitarian Data Exchange (data.humdata.org),
    found with HDX's package search: organization unosat, the event's country plus
    "flood", created between 3 days before the event's first observation and 45 days
    after its latest.
  Sentinel Asia emergency observations (sentinel-asia.org/EO/EmergencyObservation.html),
    one list of all activations: a match is a "Flood" activation in the event's country
    whose date falls between 10 days before the first observation and 21 days after the
    latest.
The country comes from the EONET title ("Flood in Indonesia 1104310"). Links are kept only
when they point at those two sites. A link already recorded for the same event is not
added again, so the file only grows.
"""
import datetime
import html
import json
import pathlib
import re
import sys
import time
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent
UA = "terramotus/2.0 (+https://github.com/phagehunter/terramotus)"
HDX = "https://data.humdata.org/api/3/action/package_search"
SA_LIST = "https://sentinel-asia.org/EO/EmergencyObservation.html"
SA_BASE = "https://sentinel-asia.org/EO/"


def get(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")


def d(s):
    return datetime.date.fromisoformat(s[:10])


def country_of(title):
    m = re.match(r"\s*Floods?\s+in\s+(.+?)(?:\s+\d+)?\s*$", title or "", flags=re.I)
    return m.group(1).strip() if m else None


def sentinel_asia_list():
    t = get(SA_LIST)
    out = []
    for href, text in re.findall(r'<a[^>]+href="([^"]*article\d{8}[A-Z]{2}\d?\.html)"[^>]*>(.*?)</a>', t, flags=re.S):
        text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", text))).strip()
        m = re.match(r"(\d{4}-\d{2}-\d{2}):\s*(.+)", text)
        if not m:
            continue
        url = urllib.parse.urljoin(SA_BASE, href.split("EO/", 1)[-1])
        if not url.startswith(SA_BASE):
            continue
        out.append({"date": m.group(1), "title": m.group(2)[:200], "url": url})
    return out


def hdx_unosat(country, start, end):
    q = {"q": f"{country} flood", "fq": f"organization:unosat AND metadata_created:[{start}T00:00:00Z TO {end}T23:59:59Z]",
         "rows": "10", "sort": "metadata_created desc"}
    data = json.loads(get(HDX + "?" + urllib.parse.urlencode(q)))
    out = []
    for p in data.get("result", {}).get("results", []):
        title = (p.get("title") or "")[:200]
        if country.lower() not in (title + " " + " ".join(g.get("display_name", "") for g in p.get("groups", []))).lower():
            continue
        out.append({"date": (p.get("metadata_created") or "")[:10], "title": title,
                    "url": "https://data.humdata.org/dataset/" + urllib.parse.quote(p["name"])})
    return out


def existing(root):
    seen = set()
    for f in (root / "records").glob("*/links.jsonl"):
        for line in f.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line); seen.add((r["subject"], r["url"]))
            except Exception:
                pass
    return seen


def main(argv):
    dry = "--dry-run" in argv
    events = [e for e in json.loads((ROOT / "data" / "events.json").read_text(encoding="utf-8")) if e.get("c") == "floods"]
    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    try:
        sa = sentinel_asia_list()
    except Exception as ex:
        print("Sentinel Asia list failed:", ex); sa = []
    seen = existing(ROOT)
    added, found = 0, 0
    for e in events:
        country = country_of(e.get("t"))
        if not country:
            continue
        first, last = d(e.get("f") or e["d"]), d(e["d"])
        matches = []
        for a in sa:
            ad = d(a["date"])
            if a["title"].lower().startswith("flood") and country.lower() in a["title"].lower() \
                    and first - datetime.timedelta(days=10) <= ad <= last + datetime.timedelta(days=21):
                matches.append(dict(a, publisher="Sentinel Asia", matched_by=f"Flood activation in {country}, {a['date']}"))
        try:
            time.sleep(1)
            for p in hdx_unosat(country, (first - datetime.timedelta(days=3)).isoformat(), (last + datetime.timedelta(days=45)).isoformat()):
                matches.append(dict(p, publisher="UNOSAT (UNITAR), via HDX", matched_by=f"UNOSAT {country} flood product, {p['date']}"))
        except Exception as ex:
            print(f"  {e['id']}: HDX search failed ({type(ex).__name__})")
        for m in matches:
            found += 1
            rec = {"kind": "link", "subject": e["id"], "hazard": "flood", "publisher": m["publisher"],
                   "title": m["title"], "product_date": m["date"], "url": m["url"],
                   "matched_by": m["matched_by"], "retrieved_at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
            print(f"{e['id']:>12s} {country:20s} {m['publisher']:26s} {m['date']}  {m['title'][:60]}")
            if dry or (e["id"], m["url"]) in seen:
                continue
            p = ROOT / "records" / now.strftime("%Y-%m") / "links.jsonl"
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
            seen.add((e["id"], m["url"])); added += 1
    print(f"{len(events)} floods, {found} matches, {added} new links recorded")


if __name__ == "__main__":
    main(sys.argv)
