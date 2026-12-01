"""Wind GRIB for Lake Geneva from ICON-CH1-EPS (MeteoSwiss OGD), for NavimetriX.

ICON-CH1-EPS: ~1 km, a run every 3 h (00, 03, ... 21 UTC), 33 h ahead, on
ICON's triangular grid. For the newest complete run this takes the control
member of 10 m wind (U_10M, V_10M), the hourly max gust (VMAX_10M) and the
mean sea level pressure (PMSL), keeps the cells around the lake, interpolates
them (linear, on the triangulation of the cell centres) to a regular 0.01°
grid and writes one GRIB2 file, bz2-compressed:

    <out>/leman_icon-ch1.grb2.bz2   ~0.3 MB, 34 hourly steps
    <out>/grib.json                 run, steps, area

A run is ~300 MB to download (34 steps × 4 parameters × ~2.3 MB, the whole
domain in each file), so the result is cached under data/grib/ and a round
without a new run only copies it.

Usage: python grib.py <out dir>
"""
import bz2
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import eccodes
import numpy as np
import requests
from scipy.interpolate import LinearNDInterpolator
from scipy.spatial import Delaunay

STAC = "https://data.geo.admin.ch/api/stac/v1"
COLLECTION = "ch.meteoschweiz.ogd-forecasting-icon-ch1"
CONSTANTS = "horizontal_constants_icon-ch1-eps.grib2"
HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "data", "grib")
NAME = "leman_icon-ch1"

# Area (degrees) and grid step: Geneva to Villeneuve, with a margin.
SOUTH, NORTH, WEST, EAST = 46.15, 46.60, 6.05, 7.00
STEP = 0.01
HOURS = range(0, 34)          # +0 .. +33 h
RUNS_TRIED = 3                # newest runs tried before giving up

# ICON-CH name → (discipline, category, number, surface type, level, hourly max?)
PARAMS = {
    "U_10M":    (0, 2, 2, 103, 10, False),
    "V_10M":    (0, 2, 3, 103, 10, False),
    "VMAX_10M": (0, 2, 22, 103, 10, True),     # max over the previous hour: none at +0
    "PMSL":     (0, 3, 1, 101, None, False),
}


def log(msg):
    print(f"grib: {msg}", flush=True)


def horizon(h):
    return f"P{h // 24}DT{h % 24:02d}H00M00S"


def search(**filters):
    """All STAC items of the collection matching `filters` (forecast:* keys)."""
    body = {"collections": [COLLECTION], "limit": 100,
            **{f"forecast:{k}": v for k, v in filters.items()}}
    items, url = [], f"{STAC}/search"
    while url:
        r = requests.post(url, json=body, timeout=60)
        r.raise_for_status()
        page = r.json()
        items += page["features"]
        nxt = [l for l in page.get("links", []) if l["rel"] == "next"]
        url, body = (nxt[0]["href"], nxt[0].get("body", body)) if nxt else (None, None)
    return items


def href(item):
    return next(iter(item["assets"].values()))["href"]


def newest_runs():
    """Reference times (ISO) of the runs whose last step is published, newest first."""
    items = search(variable="U_10M", perturbed=False, horizon=horizon(HOURS[-1]))
    return sorted({i["properties"]["forecast:reference_datetime"] for i in items}, reverse=True)


def run_files(run):
    """{param: {hour: url}} for `run`, or None when a step is missing."""
    files = {}
    for p, spec in PARAMS.items():
        got = {}
        for i in search(variable=p, perturbed=False, reference_datetime=run):
            h = i["properties"]["forecast:horizon"]
            for hh in HOURS:
                if h == horizon(hh):
                    got[hh] = href(i)
        need = [h for h in HOURS if h > 0 or not spec[5]]
        if any(h not in got for h in need):
            log(f"{run} {p}: {len(need) - sum(h in got for h in need)} steps missing")
            return None
        files[p] = {h: got[h] for h in need}
    return files


def fetch(url):
    r = requests.get(url, timeout=180)
    r.raise_for_status()
    return r.content


def decode(data):
    """{shortName: values} of the GRIB messages in `data`."""
    out, pos = {}, 0
    while pos < len(data):
        gid = eccodes.codes_new_from_message(data[pos:])
        try:
            out[eccodes.codes_get(gid, "shortName")] = eccodes.codes_get_values(gid)
            pos += eccodes.codes_get(gid, "totalLength")
        finally:
            eccodes.codes_release(gid)
    return out


def lake_cells():
    """(cell indices, Delaunay triangulation) of the ICON-CH1 cells around the area."""
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, CONSTANTS)
    if not os.path.exists(path):
        r = requests.get(f"{STAC}/collections/{COLLECTION}/assets", timeout=60)
        r.raise_for_status()
        url = next(a["href"] for a in r.json()["assets"] if a["id"] == CONSTANTS)
        with open(path + ".part", "wb") as f:
            f.write(fetch(url))
        os.replace(path + ".part", path)
    with open(path, "rb") as f:
        const = decode(f.read())
    names = {k.lower(): k for k in const}
    lat = const[names.get("clat") or names["tlat"]]
    lon = const[names.get("clon") or names["tlon"]]
    if np.nanmax(np.abs(lat)) < 3.2:              # radians
        lat, lon = np.degrees(lat), np.degrees(lon)
    m = 0.05                                      # margin, so the hull covers the grid
    idx = np.where((lat > SOUTH - m) & (lat < NORTH + m) & (lon > WEST - m) & (lon < EAST + m))[0]
    return idx, Delaunay(np.column_stack([lon[idx], lat[idx]]))


def grid():
    lats = np.round(np.arange(NORTH, SOUTH - STEP / 2, -STEP), 4)   # north to south
    lons = np.round(np.arange(WEST, EAST + STEP / 2, STEP), 4)
    glon, glat = np.meshgrid(lons, lats)
    return lats, lons, np.column_stack([glon.ravel(), glat.ravel()])


def message(param, run, hour, values, lats, lons):
    """One GRIB2 message on the regular grid."""
    disc, cat, num, surface, level, hourly_max = PARAMS[param]
    gid = eccodes.codes_grib_new_from_samples("regular_ll_sfc_grib2")
    try:
        t = datetime.fromisoformat(run.replace("Z", "+00:00"))
        for k, v in [
            ("centre", 215),                      # MeteoSwiss
            ("Ni", len(lons)), ("Nj", len(lats)),
            ("latitudeOfFirstGridPointInDegrees", float(lats[0])),
            ("longitudeOfFirstGridPointInDegrees", float(lons[0])),
            ("latitudeOfLastGridPointInDegrees", float(lats[-1])),
            ("longitudeOfLastGridPointInDegrees", float(lons[-1])),
            ("iDirectionIncrementInDegrees", STEP), ("jDirectionIncrementInDegrees", STEP),
            ("iScansNegatively", 0), ("jScansPositively", 0),
            ("dataDate", int(t.strftime("%Y%m%d"))), ("dataTime", int(t.strftime("%H%M"))),
            ("significanceOfReferenceTime", 1),
            ("productDefinitionTemplateNumber", 8 if hourly_max else 0),
            ("discipline", disc), ("parameterCategory", cat), ("parameterNumber", num),
            ("typeOfFirstFixedSurface", surface),
        ]:
            eccodes.codes_set(gid, k, v)
        if level is not None:
            eccodes.codes_set(gid, "scaleFactorOfFirstFixedSurface", 0)
            eccodes.codes_set(gid, "scaledValueOfFirstFixedSurface", level)
        eccodes.codes_set(gid, "stepUnits", 1)
        if hourly_max:
            eccodes.codes_set(gid, "typeOfStatisticalProcessing", 2)
            eccodes.codes_set(gid, "stepRange", f"{hour - 1}-{hour}")
        else:
            eccodes.codes_set(gid, "forecastTime", hour)
        eccodes.codes_set(gid, "bitsPerValue", 16 if param == "PMSL" else 12)
        eccodes.codes_set_values(gid, values)
        return eccodes.codes_get_message(gid)
    finally:
        eccodes.codes_release(gid)


def build(run, files):
    """GRIB2 bytes of `run` on the regular grid."""
    idx, tri = lake_cells()
    lats, lons, points = grid()
    jobs = [(p, h, u) for p, hs in files.items() for h, u in sorted(hs.items())]
    log(f"{run}: downloading {len(jobs)} fields")

    def one(job):
        p, h, url = job
        vals = next(iter(decode(fetch(url)).values()))[idx]
        out = LinearNDInterpolator(tri, vals)(points)
        if np.isnan(out).any():
            raise ValueError(f"{p} +{h}h: grid point outside the cells kept")
        return message(p, run, h, out, lats, lons)

    with ThreadPoolExecutor(6) as pool:
        msgs = list(pool.map(one, jobs))
    # step by step, so a reader sees each time with all its parameters together
    order = sorted(range(len(jobs)), key=lambda i: (jobs[i][1], list(PARAMS).index(jobs[i][0])))
    return b"".join(msgs[i] for i in order)


def main(out):
    os.makedirs(out, exist_ok=True)
    os.makedirs(CACHE, exist_ok=True)
    for run in newest_runs()[:RUNS_TRIED]:
        tag = run[:13].replace("-", "").replace("T", "")      # YYYYMMDDHH
        cached = os.path.join(CACHE, f"{NAME}_{tag}.grb2.bz2")
        if not os.path.exists(cached):
            files = run_files(run)
            if files is None:
                continue
            data = bz2.compress(build(run, files))
            with open(cached + ".part", "wb") as f:
                f.write(data)
            os.replace(cached + ".part", cached)
            for name in os.listdir(CACHE):                    # keep the newest run only
                if name.startswith(NAME + "_") and os.path.join(CACHE, name) != cached:
                    os.remove(os.path.join(CACHE, name))
        with open(cached, "rb") as f, open(os.path.join(out, f"{NAME}.grb2.bz2"), "wb") as g:
            g.write(f.read())
        with open(os.path.join(out, "grib.json"), "w") as f:
            json.dump({"model": "ICON-CH1-EPS control", "run": run,
                       "steps_h": [HOURS[0], HOURS[-1]],
                       "area": {"south": SOUTH, "north": NORTH, "west": WEST, "east": EAST,
                                "step": STEP},
                       "file": f"{NAME}.grb2.bz2",
                       "made": datetime.now(timezone.utc).isoformat(timespec="seconds")},
                      f, indent=1)
        log(f"{run}: {NAME}.grb2.bz2 ({os.path.getsize(cached) // 1024} KB)")
        return
    raise RuntimeError("no complete ICON-CH1 run found")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "site")
