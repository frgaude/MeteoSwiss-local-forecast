"""Tests for notebooks/localforecast.py. No network: HTTP answers are faked,
and forecasts are synthetic frames built around the real current time (the
views read the clock themselves)."""
import json
import os
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
import requests

import localforecast as lf

TZ = lf.TZ


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class FakeResponse:
    def __init__(self, data=None, status=200, content=b"", lines=()):
        self.data, self.status_code, self.content, self.lines = data, status, content, lines

    def json(self):
        if isinstance(self.data, Exception):
            raise self.data
        return self.data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def iter_lines(self):
        return iter(self.lines)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_get(monkeypatch, routes):
    """Answer requests.get from {url substring: FakeResponse | Exception |
    callable(params)}; the longest matching substring wins. Returns the list
    of (url, params) calls."""
    calls = []

    def get(url, params=None, **kw):
        calls.append((url, params))
        hits = [k for k in routes if k in url]
        if not hits:
            raise AssertionError(f"no fake for {url}")
        r = routes[max(hits, key=len)]
        if isinstance(r, Exception):
            raise r
        return r(params) if callable(r) else r

    monkeypatch.setattr(requests, "get", get)
    return calls


def hourly_frame(days_before=1, days_after=6, **cols):
    """Hourly forecast stamped at the end of each hour, local time, from
    `days_before` days before today's local midnight. Columns get constants
    (or arrays) from `cols`, with harmless defaults."""
    midnight = pd.Timestamp(datetime.now(TZ).date()).tz_localize(TZ)
    idx = pd.date_range((midnight - pd.Timedelta(days=days_before)).tz_convert("UTC"),
                        periods=24 * (days_before + days_after), freq="h").tz_convert(TZ)
    base = {"tre200h0": 5.0, "jww003i0": 1, "rre150h0": 0.0, "rp0003i0": 10,
            "zprfr0hs": 3000.0, "sre000h0": 0.0, "gre000h0": 0.0, "ods000h0": 0.0,
            "fu3010h0": 18.52, "fu3010h1": 37.04, "dkl010h0": 225, "fu3q10h0": 9.26,
            "fu3q90h0": 27.78, "fu3q90h1": 46.3, "rre003i0": 1.0}
    base.update(cols)
    return pd.DataFrame({k: (np.resize(v, len(idx)) if np.ndim(v) else v) for k, v in base.items()},
                        index=idx)


def daily_frame(n=7):
    today = datetime.now(TZ).date()
    d = [today + timedelta(days=i) for i in range(-1, n)]
    return pd.DataFrame({"jp2000d0": 2, "tre200pn": -1.5, "tre200px": 8.25}, index=d)


POINT = {"name": "Testville", "lat": 46.52, "lon": 6.63, "alt": 400.0}
PV = {"kwp": 7.905, "derate": 0.88, "tilt": 29, "azimuth": 212}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def test_r_and_i_handle_gaps():
    assert lf._r(1.26) == 1.3
    assert lf._r(1.256, 2) == 1.26
    assert lf._r(np.nan) is None and lf._r(None) is None
    assert lf._i(3.0) == 3 and isinstance(lf._i(np.float64(3)), int)
    assert lf._i(np.nan) is None


def test_plain_drops_case_and_accents():
    assert lf._plain("Le Toûno") == "le touno"
    assert lf._plain("Évolène") == "evolene"


@pytest.mark.parametrize("run, expected", [
    ("202607011200", "2026-07-01T14:00:00+02:00"),    # summer time
    ("202612011200", "2026-12-01T13:00:00+01:00"),    # winter time
    ("202612312300", "2027-01-01T00:00:00+01:00"),    # crosses the date line locally
])
def test_run_time_is_local(run, expected):
    assert lf.run_time(run).isoformat() == expected


# ---------------------------------------------------------------------------
# Points
# ---------------------------------------------------------------------------

@pytest.fixture
def fake_points(monkeypatch):
    df = pd.DataFrame({
        "point_id": [1119, 102000, 396123],
        "point_type_id": [3, 2, 2],
        "point_name": ["Le Toûno", "Renens VD", "Chandolin"],
        "station_abbr": [np.nan, "REN", np.nan],
        "postal_code": [np.nan, "1020", "3961"],
        "point_type_en": ["point of interest", "postal code", "postal code"],
        "point_height_masl": [3018, 425, 1900],
        "point_coordinates_wgs84_lat": [46.21, 46.54, 46.25],
        "point_coordinates_wgs84_lon": [7.65, 6.59, 7.59],
    })
    monkeypatch.setattr(lf, "points", lambda: df)
    return df


def test_find_point_ignores_case_and_accents(fake_points):
    assert list(fake_points.loc[lf.find_point("TOUNO").index, "point_id"]) == [1119]
    assert list(lf.find_point("1020")["point_id"]) == [102000]
    assert list(lf.find_point("ren")["point_id"]) == [102000]
    assert lf.find_point("nowhere").empty


def test_point_info(fake_points):
    assert lf.point_info((396123, "2")) == {"name": "Chandolin", "lat": 46.25, "lon": 7.59,
                                            "alt": 1900.0}


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------

def stac_item(*runs):
    """STAC item JSON: runs = (run, [params])."""
    return {"assets": {f"vnut12.lssw.{run}.{p}.csv": {"href": f"https://x/{run}/{p}.csv"}
                       for run, params in runs for p in params}}


def test_day_runs_keeps_only_complete_runs(monkeypatch):
    calls = fake_get(monkeypatch, {"items/": FakeResponse(stac_item(
        ("202612010900", ["a", "b", "c"]), ("202612011000", ["a", "b"])))})
    runs = lf._day_runs(date(2026, 12, 1))
    assert runs == {"202612010900": {p: f"https://x/202612010900/{p}.csv" for p in "abc"}}
    assert calls[0][0].endswith("/items/20261201-ch")


def test_day_runs_missing_item(monkeypatch):
    fake_get(monkeypatch, {"items/": FakeResponse(status=404)})
    assert lf._day_runs(date(2026, 12, 1)) == {}


def test_latest_run_falls_back_to_yesterday(monkeypatch):
    today = datetime.now(TZ).date()
    by_day = {today: {}, today - timedelta(days=1): {"r1": {"a": "u1"}, "r2": {"a": "u2"}}}
    monkeypatch.setattr(lf, "_day_runs", lambda d: by_day[d])
    assert lf.latest_run() == ("r2", {"a": "u2"})


def test_latest_run_none(monkeypatch):
    monkeypatch.setattr(lf, "_day_runs", lambda d: {})
    with pytest.raises(RuntimeError):
        lf.latest_run()


def test_download_filtered_keeps_header_and_exact_points(monkeypatch, tmp_path):
    lines = [b"point_id;point_type_id;Date;p", b"1;2;202612010000;1.0",
             b"11;2;202612010000;2.0", b"1;3;202612010000;3.0", b"5;1;202612010000;4.0"]
    fake_get(monkeypatch, {"x": FakeResponse(lines=lines)})
    path = str(tmp_path / "p.csv")
    lf._download_filtered("https://x/p.csv", [(1, 2), (5, 1)], path)
    with open(path, "rb") as f:
        assert f.read().splitlines() == [lines[0], lines[1], lines[4]]
    assert not os.path.exists(path + ".part")


def write_csv(path, param, rows):
    """rows: (point_id, point_type_id, 'YYYYmmddHHMM', value)."""
    with open(path, "w") as f:
        f.write(f"point_id;point_type_id;Date;{param}\n")
        f.writelines(f"{a};{b};{t};{v}\n" for a, b, t, v in rows)


def test_fetch_reads_cache_without_network(monkeypatch, tmp_path):
    monkeypatch.setattr(lf, "OUT_DIR", str(tmp_path))
    run = "202612010600"
    d = tmp_path / run
    d.mkdir()
    write_csv(d / "tre200h0.csv", "tre200h0",
              [(1, 2, "202612010000", 1.5), (1, 2, "202612010100", 2.5), (9, 9, "202612010000", 99)])
    write_csv(d / "tre200px.csv", "tre200px", [(1, 2, "202612010000", 7.0), (1, 2, "202612020000", 8.0)])
    (d / "points.json").write_text(json.dumps({"tre200h0": [[1, 2], [9, 9]], "tre200px": [[1, 2]]}))

    got_run, data = lf.fetch([("1", "2")], ["tre200h0", "tre200px"], run=run)
    hourly, daily = data[(1, 2)]
    assert got_run == run
    assert list(hourly["tre200h0"]) == [1.5, 2.5]
    assert hourly.index[0].isoformat() == "2026-12-01T01:00:00+01:00"     # UTC → local
    assert list(daily.index) == [date(2026, 12, 1), date(2026, 12, 2)]
    assert list(daily["tre200px"]) == [7.0, 8.0]


def test_fetch_downloads_missing_points_together_with_held_ones(monkeypatch, tmp_path):
    monkeypatch.setattr(lf, "OUT_DIR", str(tmp_path))
    run = "202612010600"
    d = tmp_path / run
    d.mkdir()
    write_csv(d / "tre200h0.csv", "tre200h0", [(1, 2, "202612010000", 1.5)])
    (d / "points.json").write_text(json.dumps({"tre200h0": [[1, 2]]}))
    monkeypatch.setattr(lf, "_day_runs", lambda day: {run: {"tre200h0": "https://x/t.csv"}})
    asked = []

    def download(url, keys, path):
        asked.append((url, keys))
        write_csv(path, "tre200h0", [(1, 2, "202612010000", 1.5), (3, 2, "202612010000", 4.5)])

    monkeypatch.setattr(lf, "_download_filtered", download)
    _, data = lf.fetch([(3, 2)], ["tre200h0"], run=run)
    assert asked == [("https://x/t.csv", [(1, 2), (3, 2)])]
    assert list(data[(3, 2)][0]["tre200h0"]) == [4.5]
    assert json.loads((d / "points.json").read_text()) == {"tre200h0": [[1, 2], [3, 2]]}

    # now cached for both points: no second download
    lf.fetch([(1, 2), (3, 2)], ["tre200h0"], run=run)
    assert len(asked) == 1


# ---------------------------------------------------------------------------
# Sun
# ---------------------------------------------------------------------------

def test_solar_position_noon_at_equinox():
    # solar noon at lon 0 on the March equinox: sun due south, zenith ≈ latitude
    t = pd.DatetimeIndex(["2026-03-20T12:07:00Z"])
    zen, az = lf.solar_position(t, 46.5, 0.0)
    assert zen[0] == pytest.approx(46.5, abs=1.0)
    assert az[0] == pytest.approx(180, abs=2.0)


def test_solar_position_morning_east_evening_west():
    t = pd.DatetimeIndex(["2026-06-21T05:00:00Z", "2026-06-21T17:00:00Z", "2026-06-21T23:00:00Z"])
    zen, az = lf.solar_position(t, 46.5, 6.6)
    assert 45 < az[0] < 90 and 270 < az[1] < 315
    assert zen[2] > 90                                            # night


def test_sun_events_lausanne_midsummer():
    ev = lf.sun_events(46.52, 6.63, "2026-06-21T00:00:00+02:00", "2026-06-22T00:00:00+02:00")
    assert [e["rise"] for e in ev] == [True, False]
    rise, set_ = (pd.Timestamp(e["time"]) for e in ev)
    # published times for Lausanne on 21 June: 05:40 and 21:29 CEST
    assert abs(rise - pd.Timestamp("2026-06-21T05:40+02:00")) < pd.Timedelta(minutes=5)
    assert abs(set_ - pd.Timestamp("2026-06-21T21:29+02:00")) < pd.Timedelta(minutes=5)
    assert ev[0]["time"].endswith("+02:00")


def test_sun_events_across_dst_change():
    # 25 Oct 2026: clocks go back; offsets on both sides must be right
    ev = lf.sun_events(46.52, 6.63, "2026-10-24T12:00:00+02:00", "2026-10-25T23:00:00+01:00")
    assert [e["rise"] for e in ev] == [False, True, False]
    assert ev[0]["time"].endswith("+02:00") and ev[2]["time"].endswith("+01:00")


def test_sun_events_none_inside_one_night():
    assert lf.sun_events(46.52, 6.63, "2026-12-01T01:00:00+01:00", "2026-12-01T04:00:00+01:00") == []


# ---------------------------------------------------------------------------
# PV, snow, wind chill
# ---------------------------------------------------------------------------

def pv_hours(start, n, ghi, dhi, temp):
    idx = pd.date_range(start, periods=n, freq="h")
    return pd.DataFrame({"gre000h0": ghi, "ods000h0": dhi, "tre200h0": temp}, index=idx)


def test_pv_power_flat_panel_diffuse_only_is_exact():
    # flat panel, all diffuse: plane irradiance = GHI; at -5 °C the cell is at 25 °C
    h = pv_hours("2026-06-21T13:00+02:00", 3, 1000.0, 1000.0, -5.0)
    kw = lf.pv_power(h, 46.5, 6.6, kwp=8, tilt=0, derate=0.9)
    assert np.allclose(kw.values, 8 * 0.9)
    assert kw.index.equals(h.index)


def test_pv_power_zero_at_night_and_with_negative_radiation():
    h = pv_hours("2026-12-01T01:00+01:00", 4, [0.0, -3.0, 0.0, -1.0], 0.0, 0.0)
    assert (lf.pv_power(h, 46.5, 6.6, kwp=8) == 0).all()


def test_pv_power_clipped_to_kwp():
    h = pv_hours("2026-06-21T13:00+02:00", 1, 1500.0, 1500.0, -40.0)
    assert lf.pv_power(h, 46.5, 6.6, kwp=5, tilt=0, derate=1.0).iloc[0] == 5


def test_pv_power_heat_lowers_output():
    cold = pv_hours("2026-06-21T14:00+02:00", 1, 800.0, 200.0, 0.0)
    hot = cold.assign(tre200h0=35.0)
    kw = lambda h: lf.pv_power(h, 46.52, 6.63, **PV).iloc[0]
    assert 0 < kw(hot) < kw(cold) < PV["kwp"]


def test_pv_power_panel_facing_sun_beats_facing_away():
    # morning beam: an east-facing panel gets more than a west-facing one
    h = pv_hours("2026-06-21T09:00+02:00", 1, 600.0, 100.0, 15.0)
    east = lf.pv_power(h, 46.52, 6.63, kwp=8, tilt=30, azimuth=90).iloc[0]
    west = lf.pv_power(h, 46.52, 6.63, kwp=8, tilt=30, azimuth=270).iloc[0]
    assert east > 2 * west


@pytest.mark.parametrize("freezing, expected", [
    (2000, 0.0), (1400, 0.0), (1300, 0.25), (1200, 0.5), (1000, 1.0), (500, 1.0)])
def test_snow_fraction_ramp(freezing, expected):
    h = pd.DataFrame({"zprfr0hs": [float(freezing)]})
    assert lf.snow_fraction(h, 900).iloc[0] == pytest.approx(expected)


def test_wind_chill_reference_value():
    # Environment Canada table: -10 °C, 20 km/h → -18 (index -17.9)
    assert float(lf.wind_chill(-10, 20)) == pytest.approx(-17.9, abs=0.05)


def test_wind_chill_only_applies_in_cold_and_wind():
    t = np.array([15.0, 5.0, -5.0, 10.0])
    v = np.array([40.0, 3.0, 30.0, 0.0])
    wc = lf.wind_chill(t, v)
    assert wc[0] == 15 and wc[1] == 5 and wc[3] == 10
    assert wc[2] < -5


def test_wind_chill_never_warmer_than_air():
    # just past 4.8 km/h the formula would give more than the air temperature
    assert float(lf.wind_chill(10, 5)) <= 10


# ---------------------------------------------------------------------------
# Time windows and the daily outlook
# ---------------------------------------------------------------------------

def test_now_row_is_next_full_hour():
    h = hourly_frame()
    row = lf._now_row(h)
    now = pd.Timestamp.now("UTC")
    assert now <= row.name < now + pd.Timedelta(hours=1)


def test_upcoming_hours():
    h = hourly_frame()
    up = lf._upcoming(h, 12)
    assert len(up) == 12
    assert up.index[0] > pd.Timestamp.now("UTC") - pd.Timedelta(hours=1)


def test_chart_window_starts_at_last_midnight_or_noon():
    h = hourly_frame()
    rows, chart = lf._chart_window(h, 39)
    start, end, now = (pd.Timestamp(chart[k]) for k in ("start", "end", "now"))
    assert start.hour in (0, 12) and start.minute == 0
    assert start <= now < start + pd.Timedelta(hours=12)
    assert end - start == pd.Timedelta(hours=39)
    assert len(rows) == 39
    assert rows.index[0] == start + pd.Timedelta(hours=1) and rows.index[-1] == end


def test_days_outlook():
    h = hourly_frame(rre150h0=0.5, sre000h0=30.0, zprfr0hs=1500.0)
    d = daily_frame()
    snow = h["rre150h0"] * 0.4
    out = lf._days(h, d, 5, snow)
    today = datetime.now(TZ).date()
    assert [x["date"] for x in out] == [(today + timedelta(days=i)).isoformat() for i in range(5)]
    first = out[1]                                    # a full day (no DST change in the data)
    assert first == {"date": first["date"], "icon": 2, "tmin": -1.5, "tmax": 8.2,
                     "precip_mm": 12.0, "sun_h": 12.0, "snow_cm": 4.8, "freezing_m": 1500}
    assert "snow_cm" not in lf._days(h, d, 2)[0]


def test_days_stops_where_the_forecast_ends_and_tolerates_missing_daily():
    h = hourly_frame(days_after=3)
    out = lf._days(h, daily_frame().iloc[:0], 5)
    assert len(out) == 3
    assert out[0]["icon"] is None and out[0]["tmin"] is None


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------

def daytime_radiation(h):
    """Fake radiation: 600 W/m² while the sun is up, else 0."""
    zen, _ = lf.solar_position(h.index - pd.Timedelta(minutes=30), POINT["lat"], POINT["lon"])
    ghi = np.where(zen < 85, 600.0, 0.0)
    return h.assign(gre000h0=ghi, ods000h0=ghi / 3)


def test_home_view():
    h = daytime_radiation(hourly_frame(rre150h0=1.0, zprfr0hs=POINT["alt"] + 300))
    v = lf.home_view("202612010600", h, daily_frame(), POINT, PV)
    json.dumps(v)                                     # plain JSON for the T5
    assert v["view"] == "home" and v["run"] == "2026-12-01T07:00:00+01:00"
    assert v["now"]["temp"] == 5.0 and v["now"]["icon"] == 1
    hr = v["hourly"]
    assert len(hr["time"]) == 39 and all(len(x) == 39 for x in hr.values())
    assert hr["rain_mm"][0] == 0.5 and hr["snow_mm"][0] == 0.5          # half way down the ramp
    s = v["solar"]
    assert s["kwp"] == PV["kwp"] and len(s["hourly_kw"]) == len(s["hours"]) == 24
    assert s["kwh"] == pytest.approx(sum(s["hourly_kw"]), abs=0.1)
    assert 0 < s["peak_kw"] <= round(PV["kwp"], 2) and s["next_kwh"] > 0   # clipped, then rounded
    assert len(v["days"]) == 5


def test_solar_day_switches_to_tomorrow_after_sunset():
    h = daytime_radiation(hourly_frame())
    kw = lf.pv_power(h, POINT["lat"], POINT["lon"], **PV)
    s = lf._solar_day(kw, POINT)
    now = pd.Timestamp.now(TZ)
    midnight = pd.Timestamp(now.date()).tz_localize(TZ)
    sunset = pd.Timestamp([e for e in lf.sun_events(POINT["lat"], POINT["lon"], midnight.isoformat(),
                                                    (midnight + pd.Timedelta(days=1)).isoformat())
                           if not e["rise"]][-1]["time"])
    assert s["tomorrow"] == (now > sunset + pd.Timedelta(hours=1))
    assert s["date"] == (now.date() + timedelta(days=int(s["tomorrow"]))).isoformat()
    assert s["hours"] == list(range(24))


def test_boat_view_in_knots():
    h = hourly_frame()
    measured = {"wind_kt": 7.0}
    v = lf.boat_view("202612010600", h, POINT, measured)
    json.dumps(v)
    assert v["now"]["wind_kt"] == 10.0 and v["now"]["gust_kt"] == 20.0
    assert v["now"]["dir"] == 225 and v["now"]["rain_3h_mm"] == 1.0
    hr = v["hourly"]
    assert set(hr["wind_q10_kt"]) == {5.0} and set(hr["wind_q90_kt"]) == {15.0}
    assert set(hr["gust_q90_kt"]) == {25.0}
    assert len(hr["time"]) == 39
    assert v["measured"] is measured


def test_chalet_view_splits_snow_and_rain():
    h = hourly_frame(rre150h0=2.0, zprfr0hs=1900.0 + 100)            # all snow
    point = dict(POINT, alt=1900.0)
    v = lf.chalet_view("202612010600", h, daily_frame(), point, bulletin={"level": 2},
                       station={"new_24h_cm": 5})
    json.dumps(v)
    assert set(v["hourly"]["snow_cm"]) == {2.0} and set(v["hourly"]["rain_mm"]) == {0.0}
    assert v["now"]["freezing_m"] == 2000
    assert v["days"][1]["snow_cm"] == 48.0
    assert v["avalanche"] == {"level": 2} and v["station"] == {"new_24h_cm": 5}


def test_mountain_view():
    h = hourly_frame(tre200h0=-10.0, fu3010h0=20.0)
    point = {"name": "Le Toûno", "lat": 46.21, "lon": 7.65, "alt": 3018.0}
    v = lf.mountain_view("202612010600", h, point)
    json.dumps(v)
    assert v["now"]["feels"] == pytest.approx(-17.9, abs=0.05)
    assert len(v["hourly"]["wind_kmh"]) == 39
    start, end = (pd.Timestamp(v["chart"][k]) for k in ("start", "end"))
    assert v["sun_events"] and all(start <= pd.Timestamp(e["time"]) <= end for e in v["sun_events"])


def test_pv_day_estimate(monkeypatch):
    day = date(2026, 6, 21)
    h = daytime_radiation(pv_hours("2026-06-20T23:00+02:00", 48, 0.0, 0.0, 20.0))
    monkeypatch.setattr(lf, "_day_runs", lambda d: {"202606210300": {}, "202606210600": {}})
    monkeypatch.setattr(lf, "fetch", lambda keys, params, run: (run, {(1, 2): (h, None)}))
    monkeypatch.setattr(lf, "point_info", lambda key: POINT)
    kwh, run = lf.pv_day_estimate(day, (1, 2), PV)
    assert run == "202606210600"
    kw = lf.pv_power(h, POINT["lat"], POINT["lon"], **PV)
    assert kwh == pytest.approx(kw[(kw.index - pd.Timedelta(hours=1)).date == day].sum(), abs=0.05)
    assert kwh > 0


# ---------------------------------------------------------------------------
# WindSpots
# ---------------------------------------------------------------------------

def windspots_info(**over):
    s = {"stationName": "CHVD19", "displayName": "Lutry - Port", "status": "green",
         "dataTime": "2026-12-01 10:20:00", "speed": "18.52", "gust": "27.78",
         "direction": "370", "directionAlpha": "N", "water": "9.5"}
    s.update(over)
    return {"stationInfo": ["junk", {"stationName": "OTHER"}, s]}


def windspots_history(*gusts):
    return {"stationData": {"windChart": {"serie": {"points": [{"gust": g} for g in gusts]}}}}


def test_windspots_station(monkeypatch):
    calls = fake_get(monkeypatch, {"stationinfo": FakeResponse(windspots_info()),
                                   "stationdata": FakeResponse(windspots_history("10", None, "x", 37.04))})
    s = lf.windspots_station()
    assert s == {"name": "Lutry - Port", "status": "green", "time": "2026-12-01T10:20+01:00",
                 "wind_kt": 10.0, "gust_kt": 15.0, "dir": 10, "dir_name": "N", "water_c": 9.5,
                 "gust_max_12h_kt": 20.0}
    assert calls[1][1] == {"station": "CHVD19", "duration": 12}


@pytest.mark.parametrize("routes", [
    {"stationinfo": requests.ConnectionError("down")},
    {"stationinfo": FakeResponse(ValueError("not json"))},
    {"stationinfo": FakeResponse({"error": "x"})},
    {"stationinfo": FakeResponse({"stationInfo": None})},
    {"stationinfo": FakeResponse(windspots_info(stationName="ELSEWHERE"))},
    {"stationinfo": FakeResponse(windspots_info(dataTime=None))},
    {"stationinfo": FakeResponse(windspots_info(dataTime="garbage"))},
    {"stationinfo": FakeResponse(windspots_info(speed=None))},
    {"stationinfo": FakeResponse(windspots_info(direction=""))},
])
def test_windspots_station_unusable_gives_none(monkeypatch, routes):
    fake_get(monkeypatch, routes)
    assert lf.windspots_station() is None


@pytest.mark.parametrize("history", [
    requests.Timeout("slow"), FakeResponse(ValueError("bad")), FakeResponse({}),
    FakeResponse({"stationData": None}), FakeResponse(windspots_history())])
def test_windspots_station_without_history_or_extras(monkeypatch, history):
    fake_get(monkeypatch, {"stationinfo": FakeResponse(windspots_info(gust=None, water="n/a")),
                           "stationdata": history})
    s = lf.windspots_station()
    assert s["wind_kt"] == 10.0
    assert s["gust_kt"] is None and s["water_c"] is None and s["gust_max_12h_kt"] is None


# ---------------------------------------------------------------------------
# SLF
# ---------------------------------------------------------------------------

def bulletin(regions, ratings, problems=()):
    return {"regions": [{"regionID": r, "name": f"Region {r}"} for r in regions],
            "validTime": {"startTime": "2026-12-01T16:00:00Z", "endTime": "2026-12-02T16:00:00Z"},
            "dangerRatings": ratings, "avalancheProblems": list(problems)}


def test_slf_bulletin(monkeypatch):
    data = {"bulletins": [
        bulletin(["CH-1111"], [{"mainValue": "low"}]),
        bulletin(["CH-4123", "CH-4124"],
                 [{"mainValue": "moderate"},
                  {"mainValue": "considerable", "customData": {"CH": {"subdivision": "minus"}}}],
                 [{"problemType": "new_snow", "dangerRatingValue": "considerable",
                   "aspects": ["N", "NE"], "elevation": {"lowerBound": "2200"}},
                  {"problemType": "wind_slab"}]),
    ]}
    calls = fake_get(monkeypatch, {"aws.slf.ch": FakeResponse(data)})
    b = lf.slf_bulletin("CH-4124", active_at="2026-02-15T10:00:00Z")
    assert calls[0] == ("https://aws.slf.ch/api/bulletin/caaml/en/json",
                        {"activeAt": "2026-02-15T10:00:00Z"})
    assert b == {"region": "Region CH-4124", "region_id": "CH-4124",
                 "valid_from": "2026-12-01T16:00:00Z", "valid_to": "2026-12-02T16:00:00Z",
                 "level": 3, "sub": "-",
                 "problems": [{"type": "new_snow", "level": 3, "aspects": ["N", "NE"],
                               "above_m": "2200", "below_m": None},
                              {"type": "wind_slab", "level": None, "aspects": [],
                               "above_m": None, "below_m": None}]}
    assert lf.slf_bulletin("CH-1111")["sub"] == ""


def test_slf_bulletin_out_of_season(monkeypatch):
    calls = fake_get(monkeypatch, {"aws.slf.ch": FakeResponse({"bulletins": []})})
    assert lf.slf_bulletin("CH-4124", lang="fr") is None
    assert calls[0] == ("https://aws.slf.ch/api/bulletin/caaml/fr/json", None)


def test_slf_regions(monkeypatch):
    fake_get(monkeypatch, {"aws.slf.ch": FakeResponse({"bulletins": [
        bulletin(["CH-4124", "CH-1111"], []), bulletin(["CH-2222", "CH-1111"], [])]})})
    regions = lf.slf_regions()
    assert list(regions) == ["CH-1111", "CH-2222", "CH-4124"]


def slf_routes(daily, measurements):
    return {"imis/stations": FakeResponse([{"code": "X1"}, {"code": "ANV2", "label": "Orzival",
                                                             "elevation": 2640}]),
            "imis/daily-snow": FakeResponse(daily),
            "imis/station/ANV2/measurements": FakeResponse(measurements)}


def test_slf_station(monkeypatch):
    daily = [{"station_code": "ANV2", "measure_date": f"2026-11-{d}T06:00:00Z", "HN_1D": hn, "HS": 50}
             for d, hn in [(30, 4.0), (27, 99.0), (29, 2.0), (28, 1.0), (26, None)]]
    daily.append({"station_code": "OTHER", "measure_date": "2026-12-01T06:00:00Z", "HN_1D": 40, "HS": 1})
    meas = [{"measure_date": "2026-12-01T09:00:00Z", "HS": 61.0},
            {"measure_date": "2026-12-01T09:30:00Z", "HS": None}]
    fake_get(monkeypatch, slf_routes(daily, meas))
    assert lf.slf_station() == {"name": "Orzival", "alt": 2640, "date": "2026-11-30",
                                "new_24h_cm": 4.0, "new_3d_cm": 7.0, "depth_cm": 61.0,
                                "time": "2026-12-01T10:00+01:00"}


def test_slf_station_depth_from_daily_when_no_measurement(monkeypatch):
    daily = [{"station_code": "ANV2", "measure_date": "2026-11-30T06:00:00Z", "HN_1D": 0.0, "HS": 42}]
    fake_get(monkeypatch, slf_routes(daily, []))
    s = lf.slf_station()
    assert s["depth_cm"] == 42 and s["time"] is None and s["new_3d_cm"] == 0.0


@pytest.mark.parametrize("routes", [
    slf_routes([], []),                                                      # no snow data
    {**slf_routes([], []), "imis/stations": FakeResponse([{"code": "X1"}])},  # unknown station
    {**slf_routes([], []), "imis/stations": requests.ConnectionError("down")},
])
def test_slf_station_none(monkeypatch, routes):
    fake_get(monkeypatch, routes)
    assert lf.slf_station() is None


# ---------------------------------------------------------------------------
# Pictogram texts
# ---------------------------------------------------------------------------

def test_icon_text_downloads_once(monkeypatch, tmp_path):
    monkeypatch.setattr(lf, "OUT_DIR", str(tmp_path))
    symbols = {"1": {"description_en": "sunny", "description_fr": "ensoleillé"},
               "5": {"description_en": "very cloudy"}}
    calls = fake_get(monkeypatch, {"symbols.json": FakeResponse(
        content=json.dumps(symbols, ensure_ascii=False).encode("utf-8"))})
    assert lf.icon_text(1) == "sunny"
    assert lf.icon_text(1, "fr") == "ensoleillé"
    assert lf.icon_text(5, "de") == "very cloudy"
    assert lf.icon_text(999) == ""
    assert len(calls) == 1
