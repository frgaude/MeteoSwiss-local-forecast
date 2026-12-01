"""Log the wind measured at Lutry port next to the forecasts for the same hour.

Each round (nas/publish.py, after render.py and grib.py) appends one row to
data/obs/lutry.csv and copies it to <out>/obs_lutry.csv for GitHub Pages:

- measured: the last hour of WindSpots station CHVD19 (Lutry - Port du
  Vieux-Stand, one value a minute, km/h → kt): mean speed, min, max, max
  gust, the direction of the mean wind vector, and the latest value. WindSpots only serves the last hour (duration=1; longer
  durations come back empty), hence one row per round.
- the forecasts for the hour H nearest the end of that hour of measurements:
  - ICON-CH1-EPS control at the station (bilinear in <out>/leman_icon-ch1.grb2.bz2,
    from grib.py): wind at H, max gust over H-1..H;
  - the MeteoSwiss local forecast for Lutry 109500/2 (<out>/boat.json, from
    render.py, what the Boat screen shows): its hourly values at H.
  A missing source leaves its columns empty; the row is still written.

A retried round does not add a second row for the same measurement end. If
data/obs/lutry.csv is missing (new dataset), it starts again from the copy
on Pages, so the history survives a reinstall.

Usage: python obs.py <out dir>
"""
import bz2
import csv
import io
import json
import math
import os
import struct
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

STATION = "CHVD19"
LAT, LON = 46.502291, 6.680347            # the station (WindSpots stationinfo)
WINDSPOTS = "https://api.windspots.org/mobile/stationdata.json?station=CHVD19&duration=1"
PAGES = "https://frgaude.github.io/MeteoSwiss-local-forecast/obs_lutry.csv"
HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "data", "obs", "lutry.csv")
KMH_TO_KT = 1 / 1.852
MS_TO_KT = 3600 / 1852

COLUMNS = ["obs_end_utc", "obs_n", "obs_wind_kt", "obs_min_kt", "obs_max_kt", "obs_gust_kt",
           "obs_dir", "obs_last_kt", "obs_last_dir", "fc_hour_utc",
           "icon_run_utc", "icon_wind_kt", "icon_gust_kt", "icon_dir",
           "lf_run", "lf_wind_kt", "lf_gust_kt", "lf_dir"]


def log(msg):
    print(f"obs: {msg}", flush=True)


def get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "lutry-obs-log"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def direction(u, v):
    """Where the wind comes from, degrees, from its u (east) and v (north) components."""
    return round((math.degrees(math.atan2(-u, -v)) + 360) % 360)


def measured():
    """The last hour at the station, or None."""
    pts = json.loads(get(WINDSPOTS))["stationData"]["windChart"]["serie"]["points"]
    rows = []
    for p in pts:
        try:
            rows.append((int(p["date"]) / 1000, float(p["speed"]) * KMH_TO_KT,
                         float(p["gust"]) * KMH_TO_KT, float(p["direction"])))
        except (TypeError, KeyError, ValueError):
            continue                     # e.g. the placeholder "points" when there is no data
    if not rows:
        return None
    rows.sort()
    # direction of the mean vector (wind from d: u = -s sin d, v = -s cos d);
    # the speed is the plain mean, which a swinging direction does not shrink
    u = sum(-s * math.sin(math.radians(d)) for _, s, _, d in rows) / len(rows)
    v = sum(-s * math.cos(math.radians(d)) for _, s, _, d in rows) / len(rows)
    end = datetime.fromtimestamp(rows[-1][0], timezone.utc).replace(second=0, microsecond=0)
    return {"obs_end_utc": end, "obs_n": len(rows),
            "obs_wind_kt": round(sum(r[1] for r in rows) / len(rows), 1),
            "obs_min_kt": round(min(r[1] for r in rows), 1),
            "obs_max_kt": round(max(r[1] for r in rows), 1),
            "obs_gust_kt": round(max(r[2] for r in rows), 1),
            "obs_dir": direction(u, v),
            "obs_last_kt": round(rows[-1][1], 1), "obs_last_dir": round(rows[-1][3]) % 360}


def _sm(b):
    """Sign-magnitude integer (GRIB2 convention for signed values)."""
    v = int.from_bytes(b, "big")
    n = len(b) * 8 - 1
    return -(v & ((1 << n) - 1)) if v >> n else v


def grib_at(path, lat, lon):
    """{valid time: {(category, number): value}} at (lat, lon), bilinear, and the
    run time, from a GRIB2 as grib.py writes it (regular lat/lon, template 3.0,
    simple packing 5.0, no bitmap). Read here without eccodes, so this log
    needs nothing more than the standard library."""
    data = bz2.decompress(open(path, "rb").read())
    out, run, pos = {}, None, 0
    while pos < len(data):
        if data[pos:pos + 4] != b"GRIB":
            raise ValueError("not a GRIB2 message")
        total = int.from_bytes(data[pos + 8:pos + 16], "big")
        msg, p, sec = data[pos:pos + total], 16, {}
        while p < total - 4:
            n = int.from_bytes(msg[p:p + 4], "big")
            sec[msg[p + 4]] = msg[p:p + n]
            p += n
        s1, s3, s4, s5, s7 = sec[1], sec[3], sec[4], sec[5], sec[7]
        if int.from_bytes(s3[12:14], "big") != 0 or int.from_bytes(s5[9:11], "big") != 0:
            raise ValueError("only regular lat/lon grids with simple packing are read")
        ref = datetime(int.from_bytes(s1[12:14], "big"), *s1[14:19], tzinfo=timezone.utc)
        run = run or ref
        ni = int.from_bytes(s3[30:34], "big")
        la1, lo1 = _sm(s3[46:50]) / 1e6, _sm(s3[50:54]) / 1e6
        di, dj = int.from_bytes(s3[63:67], "big") / 1e6, int.from_bytes(s3[67:71], "big") / 1e6
        pdt = int.from_bytes(s4[7:9], "big")
        hours = int.from_bytes(s4[18:22], "big") + (1 if pdt == 8 else 0)   # 8: max over the previous hour
        r = struct.unpack(">f", s5[11:15])[0]
        e, d, nb = _sm(s5[15:17]), _sm(s5[17:19]), s5[19]
        packed = int.from_bytes(s7[5:], "big")
        nbits = (len(s7) - 5) * 8

        def value(k):
            x = (packed >> (nbits - nb * (k + 1))) & ((1 << nb) - 1) if nb else 0
            return (r + x * 2.0 ** e) / 10 ** d

        fi, fj = (lon - lo1) / di, (la1 - lat) / dj      # rows run north to south
        i, j = int(fi), int(fj)
        a, b = fi - i, fj - j
        v = (value(j * ni + i) * (1 - a) * (1 - b) + value(j * ni + i + 1) * a * (1 - b)
             + value((j + 1) * ni + i) * (1 - a) * b + value((j + 1) * ni + i + 1) * a * b)
        out.setdefault(ref + timedelta(hours=hours), {})[(s4[9], s4[10])] = v
        pos += total
    return run, out


def icon(out_dir, hour):
    path = os.path.join(out_dir, "leman_icon-ch1.grb2.bz2")
    if not os.path.exists(path):
        return {}
    run, fields = grib_at(path, LAT, LON)
    f = fields.get(hour, {})
    u, v, gust = f.get((2, 2)), f.get((2, 3)), f.get((2, 22))
    if u is None or v is None:
        return {"icon_run_utc": run}
    return {"icon_run_utc": run, "icon_wind_kt": round(math.hypot(u, v) * MS_TO_KT, 1),
            "icon_gust_kt": round(gust * MS_TO_KT, 1) if gust is not None else None,
            "icon_dir": direction(u, v)}


def local_forecast(out_dir, hour):
    path = os.path.join(out_dir, "boat.json")
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        view = json.load(f)
    h = view["hourly"]
    for k, t in enumerate(h["time"]):
        if datetime.fromisoformat(t).astimezone(timezone.utc) == hour:
            return {"lf_run": view.get("run"), "lf_wind_kt": h["wind_kt"][k],
                    "lf_gust_kt": h["gust_kt"][k], "lf_dir": h["dir"][k]}
    return {"lf_run": view.get("run")}


def fmt(v):
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%dT%H:%MZ")
    return str(v)


def main(out):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    if not os.path.exists(LOG):
        try:                                     # start again from the published copy
            seed = get(PAGES).decode()
            if seed.startswith(COLUMNS[0]):
                with open(LOG, "w") as f:
                    f.write(seed)
                log("history restored from Pages")
        except Exception as e:
            log(f"no history on Pages ({e}), starting a new log")
    try:
        row = measured()
    except Exception as e:
        log(f"station unreachable: {e}")
        row = None
    if row is None:
        log("no measurement from the station")
    else:
        end = row["obs_end_utc"]
        hour = (end + timedelta(minutes=30)).replace(minute=0)
        row["fc_hour_utc"] = hour
        for source in (icon, local_forecast):
            try:
                row.update(source(out, hour))
            except Exception as e:
                log(f"{source.__name__} skipped: {e}")
        done = set()
        if os.path.exists(LOG):
            with open(LOG) as f:
                done = {r["obs_end_utc"] for r in csv.DictReader(f)}
        if fmt(end) in done:
            log(f"{fmt(end)} already logged")
        else:
            new = not os.path.exists(LOG)
            with open(LOG, "a", newline="") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(COLUMNS)
                w.writerow([fmt(row.get(c)) for c in COLUMNS])
            log(f"{fmt(end)}: measured {row['obs_wind_kt']} kt {row['obs_dir']}°, "
                f"ICON {fmt(row.get('icon_wind_kt'))}, local {fmt(row.get('lf_wind_kt'))}")
    if os.path.exists(LOG):
        os.makedirs(out, exist_ok=True)
        with open(LOG, "rb") as f, open(os.path.join(out, "obs_lutry.csv"), "wb") as g:
            g.write(f.read())


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "site")
