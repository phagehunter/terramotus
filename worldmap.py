#!/usr/bin/env python3
"""World map for the page: Natural Earth land in the Equal Earth projection, as one SVG path.

    python3 worldmap.py <path to ne_110m_land.shp>   # writes src/world-land.txt once

The page embeds the saved path, so visitors' browsers never fetch a map. Natural Earth
1:110m land (naturalearthdata.com) is in the public domain. Standard library only.
Equal Earth: Savric, Patterson and Jenny (2018), International Journal of Geographical
Information Science, doi:10.1080/13658816.2018.1504949.
"""
import math
import pathlib
import struct
import sys

ROOT = pathlib.Path(__file__).resolve().parent
LAND_FILE = ROOT / "src" / "world-land.txt"
WIDTH = 1000.0
A1, A2, A3, A4 = 1.340264, -0.081106, 0.000893, 0.003796
M = math.sqrt(3) / 2


def _raw(lon, lat):
    lam, phi = math.radians(lon), math.radians(lat)
    th = math.asin(M * math.sin(phi))
    t2 = th * th
    t6 = t2 * t2 * t2
    x = 2 * math.sqrt(3) * lam * math.cos(th) / (3 * (9 * A4 * t6 * t2 + 7 * A3 * t6 + 3 * A2 * t2 + A1))
    y = th * (A1 + A2 * t2 + t6 * (A3 + A4 * t2))
    return x, y


_XMAX = _raw(180, 0)[0]
_YMAX = _raw(0, 90)[1]
SCALE = WIDTH / (2 * _XMAX)
HEIGHT = round(2 * _YMAX * SCALE, 1)


def project(lon, lat):
    """Longitude and latitude in degrees to (x, y) in the map's SVG units (0..WIDTH, 0..HEIGHT)."""
    x, y = _raw(lon, lat)
    return round((x + _XMAX) * SCALE, 1), round((_YMAX - y) * SCALE, 1)


def read_polygons(shp):
    """Rings of a polygon shapefile as lists of (lon, lat)."""
    data = pathlib.Path(shp).read_bytes()
    pos, rings = 100, []
    while pos + 8 <= len(data):
        _, words = struct.unpack(">ii", data[pos:pos + 8])
        content = data[pos + 8:pos + 8 + 2 * words]
        pos += 8 + 2 * words
        if struct.unpack("<i", content[:4])[0] != 5:
            continue
        nparts, npoints = struct.unpack("<ii", content[36:44])
        parts = list(struct.unpack(f"<{nparts}i", content[44:44 + 4 * nparts])) + [npoints]
        base = 44 + 4 * nparts
        pts = [struct.unpack("<dd", content[base + 16 * i:base + 16 * i + 16]) for i in range(npoints)]
        rings += [pts[parts[k]:parts[k + 1]] for k in range(nparts)]
    return rings


def land_path(rings):
    out = []
    for ring in rings:
        pts, last = [], None
        for lon, lat in ring:
            p = project(lon, lat)
            if p != last:
                pts.append(p)
                last = p
        if len(pts) >= 3:
            out.append("M" + "L".join(f"{x:g} {y:g}" for x, y in pts) + "Z")
    return "".join(out)


def land():
    return LAND_FILE.read_text(encoding="utf-8").strip()


if __name__ == "__main__":
    path = land_path(read_polygons(sys.argv[1]))
    LAND_FILE.write_text(path + "\n", encoding="utf-8")
    print(f"wrote {LAND_FILE.relative_to(ROOT)}: {len(path):,} characters; map {WIDTH:g} x {HEIGHT:g}")
