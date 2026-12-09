#!/usr/bin/env python3
"""Add the current flood list from data/events.json to the records, so replay knows which floods
the page listed on any day.

    python3 record_events.py

Appends to records/<YYYY-MM>/events.jsonl, and only what changed since the last records:
  kind "event"       one line per flood that is new or whose EONET record changed
  kind "event_list"  one line with the ids of every listed flood, when the list changed
Each line carries computed_at = the EONET snapshot time from data/meta.json. Standard library only.
"""
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent


def records():
    out = []
    for d in sorted((ROOT / "records").glob("*-*")):
        p = d / "events.jsonl"
        if p.exists():
            out += [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
    return out


def main():
    events = json.loads((ROOT / "data" / "events.json").read_text(encoding="utf-8"))
    meta = json.loads((ROOT / "data" / "meta.json").read_text(encoding="utf-8"))
    snap = meta["snapshot"]
    floods = sorted((e for e in events if e.get("c") == "floods"), key=lambda e: e["id"])
    old = records()
    last_event = {}
    last_list = None
    for r in sorted(old, key=lambda r: r["computed_at"]):
        if r["kind"] == "event":
            last_event[r["event"]["id"]] = r["event"]
        elif r["kind"] == "event_list":
            last_list = r
    new = [{"kind": "event", "hazard": "flood", "computed_at": snap, "event": e}
           for e in floods if last_event.get(e["id"]) != e]
    ids = [e["id"] for e in floods]
    if last_list is None or last_list["ids"] != ids:
        new.append({"kind": "event_list", "hazard": "flood", "computed_at": snap, "ids": ids,
                    "window_days": meta.get("window_days"), "source": meta.get("source")})
    if not new:
        print("flood list unchanged")
        return
    path = ROOT / "records" / snap[:7] / "events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for r in new:
            f.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")
    print(f"recorded {sum(1 for r in new if r['kind'] == 'event')} changed floods"
          f"{' and a new flood list' if new[-1]['kind'] == 'event_list' else ''}")


if __name__ == "__main__":
    main()
