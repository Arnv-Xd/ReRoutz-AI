"""
Build a SUMO network for a Bengaluru study area.

    python -m reroutz.sim.network --name silkboard --lat 12.9177 --lon 77.6233 --radius 1500

1. gets the OpenStreetMap roads inside the box: from the backend's osmnx
   cache when it covers the area (same data the app plans on, no download),
   otherwise from the Overpass API (drivable roads only)
2. runs netconvert with SUMO's recommended OSM options plus left-hand
   traffic (India drives on the left)

Output goes to reroutz/sim/output/<name>/.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from xml.sax.saxutils import quoteattr

import requests

from reroutz.geo import bbox

from .sumo_env import binary

OUTPUT = Path(__file__).resolve().parent / "output"
CACHE = Path(__file__).resolve().parents[2] / "cache"      # where osmnx keeps its downloads
OVERPASS_URLS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
)
# Overpass turns away requests that don't say who is asking
HEADERS = {"User-Agent": "ReRoutz-AI traffic research (SUMO network builder)"}
ROAD_TYPES = (
    "motorway|trunk|primary|secondary|tertiary|unclassified|residential|"
    "motorway_link|trunk_link|primary_link|secondary_link|tertiary_link"
)


def _tags(tags: dict) -> str:
    return "".join(f"<tag k={quoteattr(str(k))} v={quoteattr(str(v))}/>" for k, v in tags.items())


def osm_from_cache(s: float, w: float, n: float, e: float, out: Path) -> Path | None:
    """OSM XML for the box, built from the Overpass responses osmnx saved in backend/cache.

    Keeps every drivable way with at least one node inside the box (and all
    of its nodes, so roads aren't cut mid-way). Returns None when the cache
    doesn't cover the box.
    """
    nodes, ways = {}, {}
    for f in sorted(CACHE.glob("*.json")):
        try:
            elements = json.loads(f.read_text(encoding="utf-8")).get("elements", [])
        except (OSError, ValueError):
            continue
        for el in elements:
            if el.get("type") == "node":
                nodes[el["id"]] = el
            elif el.get("type") == "way" and "highway" in el.get("tags", {}):
                ways[el["id"]] = el

    def inside(nid):
        nd = nodes.get(nid)
        return nd is not None and s <= nd["lat"] <= n and w <= nd["lon"] <= e

    keep = [way for way in ways.values() if any(inside(x) for x in way["nodes"])]
    # the cache must reach all four sides of the box, or it doesn't cover the area
    lats = [nodes[x]["lat"] for way in keep for x in way["nodes"] if x in nodes]
    lons = [nodes[x]["lon"] for way in keep for x in way["nodes"] if x in nodes]
    if len(keep) < 50 or not (min(lats) <= s + 0.002 and max(lats) >= n - 0.002
                              and min(lons) <= w + 0.002 and max(lons) >= e - 0.002):
        return None

    used = {x for way in keep for x in way["nodes"] if x in nodes}
    with out.open("w", encoding="utf-8") as fh:
        fh.write('<?xml version="1.0" encoding="UTF-8"?>\n<osm version="0.6" generator="reroutz cache">\n')
        fh.write(f'<bounds minlat="{s}" minlon="{w}" maxlat="{n}" maxlon="{e}"/>\n')
        for nid in sorted(used):
            nd = nodes[nid]
            fh.write(f'<node id="{nid}" lat="{nd["lat"]}" lon="{nd["lon"]}" version="1">{_tags(nd.get("tags", {}))}</node>\n')
        for way in sorted(keep, key=lambda x: x["id"]):
            refs = "".join(f'<nd ref="{x}"/>' for x in way["nodes"] if x in nodes)
            fh.write(f'<way id="{way["id"]}" version="1">{refs}{_tags(way.get("tags", {}))}</way>\n')
        fh.write("</osm>\n")
    return out


def download_osm(s: float, w: float, n: float, e: float, out: Path) -> Path:
    query = (
        f'[out:xml][timeout:120];'
        f'(way["highway"~"^({ROAD_TYPES})$"]({s},{w},{n},{e}););'
        f'(._;>;);out body;'
    )
    problems = []
    for url in OVERPASS_URLS:
        try:
            resp = requests.post(url, data={"data": query}, headers=HEADERS, timeout=180)
        except requests.RequestException as exc:
            problems.append(f"{url}: {exc}")
            continue
        # Overpass can answer 200 with an error page instead of data
        if resp.ok and b"<way" in resp.content:
            out.write_bytes(resp.content)
            return out
        problems.append(f"{url}: HTTP {resp.status_code}, {resp.text[:200]!r}")
    raise SystemExit("Could not download OSM data:\n  " + "\n  ".join(problems))


def get_osm(lat: float, lon: float, radius_m: float, out: Path) -> Path:
    s, w, n, e = bbox(lat, lon, radius_m)
    if osm_from_cache(s, w, n, e, out):
        print(f"built the area from the local osmnx cache ({CACHE})")
        return out
    print("area not in the local cache, downloading from Overpass...")
    return download_osm(s, w, n, e, out)


def build_net(osm_file: Path, net_file: Path) -> Path:
    cmd = [
        binary("netconvert"),
        "--osm-files", str(osm_file),
        "-o", str(net_file),
        "--lefthand", "true",
        "--geometry.remove", "true",
        "--ramps.guess", "true",
        "--junctions.join", "true",
        "--tls.guess-signals", "true",
        "--tls.discard-simple", "true",
        "--tls.join", "true",
        "--tls.default-type", "actuated",
        "--keep-edges.by-vclass", "passenger",
        "--remove-edges.isolated", "true",
        "--output.street-names", "true",
    ]
    subprocess.run(cmd, check=True)
    return net_file


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", required=True)
    ap.add_argument("--lat", type=float, required=True)
    ap.add_argument("--lon", type=float, required=True)
    ap.add_argument("--radius", type=float, default=1500)
    args = ap.parse_args()

    folder = OUTPUT / args.name
    folder.mkdir(parents=True, exist_ok=True)
    osm = get_osm(args.lat, args.lon, args.radius, folder / "area.osm")
    print(f"{osm.stat().st_size / 1e6:.1f} MB of OSM data")
    net = build_net(osm, folder / "area.net.xml")
    print(f"network written to {net}")


if __name__ == "__main__":
    main()
