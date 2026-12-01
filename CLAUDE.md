# Project context

Four forecast views (home, boat, chalet, mountain) from the MeteoSwiss local forecast
(OGD, `ch.meteoschweiz.ogd-local-forecasting`), inspired by
https://github.com/MeteoSwiss/opendata-localforecast-demos. Plan: prototype in
notebooks first, later an ESP32 app with a display. The ESP32 should receive
the small per-view JSON built by `notebooks/localforecast.py`, not raw CSVs
(each parameter CSV is ~33 MB for all points).

- Home: forecast for now (temp + pictogram), solar production estimate for
  today, 48 h temperature + rain/snow, 5-day outlook (same pane as chalet,
  with precipitation instead of new snow).
- Boat: wind in knots: mean with 10–90 % range, gusts, direction (Lake Geneva).
  Now shown as a wind dial (`screens._wind_dial`: ring, 8 points, pointer where
  the wind comes from, 16-point name + speed in the centre, no degrees), with
  gusts and Beaufort beside it.
  Each dial has a title and plain lines beside it: "Forecast" (gusts, rain
  3h in whole mm, 3h weather text wrapped on two lines) and, as a second dial, "Lutry port 23h01": measured wind at
  WindSpots station CHVD19 (Lutry - Port du Vieux-Stand,
  api.windspots.org/mobile, km/h → kt) with gusts, water temperature, max
  gust 12h; "no recent measurement" if older than 2 h or status not green.
  WindSpots is often offline: `lf.windspots_station` never raises (None when
  no speed/direction/time; missing history or water only blank that line), and
  render.py fetches both measurement sources via `_optional`, so a failure can
  never stop the screens from rendering (tested 26 Oct 2026 with 12 cases). Replaced the
  forecast "next 12 h" block (26 Oct 2026).
- Chalet: like home without solar; estimated new snow, sunshine, daily outlook,
  SLF avalanche bulletin (danger level, problem, aspect compass, altitude).
- Mountain (Le Toûno): top panel shared with the chalet
  (`screens._snow_avalanche_panel`: now + 0° level, measured snow at SLF IMIS
  station ANV2 Orzival 2640 m (`lf.slf_station`: big = new snow 24 h / 3 days
  from SLF's daily HN_1D (snowpack model; /imis/daily-snow?period_in_days=3),
  small = latest depth HS; replaced the 48 h forecast new snow and sunshine
  on 25 Oct 2026), SLF bulletin, same region CH-4124), plus "feels like" (wind chill,
  `lf.wind_chill`) above the temperature; then, like the MeteoSwiss app: wind row
  (arrow + mean km/h every 3 h), sunshine min/h with sunrise/sunset
  (`lf.sun_events`, standard horizon, within ~3 min of MeteoSwiss), and the
  chalet-style snow/rain/temperature chart. No daily pane, no wind-now block or compass.

Describe all data as forecasts (e.g. "forecast for now", not "current").

## Decisions so far

- No pvlib: it needs h5py, which has no wheel for Python 3.15. The PV model
  in `localforecast.pv_power` is self-contained, so it could be ported.
- Snowfall is not a published parameter: estimated from `rre150h0` and the
  zero-degree level `zprfr0hs` (rain→snow ramp 500–100 m below it), 1 mm ≈ 1 cm.
- SLF bulletin: `https://aws.slf.ch/api/bulletin/caaml/en/json`, empty outside
  the season; `?activeAt=<ISO time>` returns past bulletins for testing.
- Locations: home Renens VD 102000/2, boat Lutry 109500/2 (lake shore,
  392 m), chalet Chandolin 396123/2 (1900 m, was St-Luc until 25 Oct 2026),
  SLF region CH-4124 Val d'Anniviers; mountain Le Toûno 1119/3 (point of
  interest, 3018 m; `find_point` ignores accents, "touno" finds it).
- PV (user's real system, 25 Oct 2026): 7.905 kWp, derate 0.88, tilt 29°,
  azimuth 212° (180 = south). Home shows today's estimate, tomorrow's from
  1 h after sunset (`lf._solar_day`); the hourly mini chart has one fixed kW
  scale, 0 to round(kWp) = 8 kW, ticks every 2 kW (no % axis, user's choice).
- PV check (started 25 Oct 2026): `pv_check.csv` logs per day the estimate
  (`lf.pv_day_estimate`, last run issued that day, user's PV params) against
  the user's inverter total. User wants several days before any conclusion or
  tuning (derate, model).
- Charts (all screens): 39 h from the last local 00:00 / 12:00 (so the past
  hours show too), a tick every 3 h (weekday at midnight), gridlines at
  00:00 / 12:00, a vertical line at render time (`lf._chart_window`,
  `screens._time_axis`). Summaries (next 12 h, new snow / sunshine 48 h) still
  count from now. Wind quantiles exist only from the run time on.
- Outlook: home and chalet share the daily pane (`lf._days`,
  `screens._daily`); the 6 half-day outlook was dropped on 23 Oct 2026.
- Colour (notebooks) is for charts and icons only: numbers stay in the text
  colour on all screens.
- E-paper greys kept light for the T5: danger level fills #eee–#777 with a
  black figure (rounded, no frame), sunshine bars #aaaaaa. Avalanche block
  rows match the other blocks: label 468, big figures (40 pt, "2=" too) on the
  412 baseline (pictograms, incl. the altitude under the mountain, centred on
  them), small text 380. Blocks start at x 8 / 280 / 548.
- Display: LilyGO T5 4.7" e-paper V2.3 (ESP32-S3-WROOM-1 N16R8: 16 MB flash,
  8 MB PSRAM; ED047TC1 panel 960×540, 16 greys; driver LilyGo-EPD47,
  branch esp32s3). Panel is ~104×58 mm (~234 dpi), so screen text is never
  below 11 pt (15 px). Full refreshes only: LilyGO warns long partial-refresh
  use leaves ghosting / damage.
- `screens.render(draw, view)` draws a screen at 960×540 snapped to 16 greys;
  `screens.epd_buffer(img)` packs it to 259,200 bytes for
  `epd_draw_grayscale_image` (4 bpp, 0 = black, even x in the low nibble).
- Icons: own vector set in `notebooks/icons.py` (code → sky, precipitation,
  amount, thunder), bold outlines for e-ink, same shapes in colour. Style
  inspired by LilyGo-EPD-4-7-OWM-Weather-Display, but its code is
  "Copyright David Bird, all rights reserved" with no license: do not copy it.
- `render(draw, view, colour=True)` gives the colour version (notebooks
  show both); palettes are `screens.COLOUR` / `screens.GREY`. The site's
  `<view>.png` is the colour version (user's choice, 3 Nov 2026); `.raw` stays grey.
- Refresh: every 60 min, plus once on boot/reset. Full refresh each time.
  Runs are named by the hour and published 2–7 min past it (checked 22 Oct
  2026): the NAS renders once every 3 h, at :37 of 00, 03, ... 21 Swiss time
  (retry at :52 if it fails), user's wish 9 Nov 2026 after GitHub Pages got
  stuck on a deployment (until then: forecast rounds :12/:37/:52 and wind
  rounds :02/:25/:45 with `render.py site <cached run>`). The T5 still
  fetches hourly at :40 and gets the same files in between. A NAS round
  takes ~10 s with the run cached, Pages deploys ~30 s after the push.
- Rendering is server-side on the user's TrueNAS SCALE (24.10+): Custom App
  `nas/compose.yaml` (python:3.13-bookworm, user 568 "apps", HOME=/data,
  dataset holds the clone, `.venv-nas/` and the cache) runs `nas/publish.py`:
  pull main (it re-execs itself when the pull changes publish.py; render.py
  is a new process each round), `render.py` → `site/`, force-push `site/` as one orphan commit
  to `gh-pages` (token via GIT_CONFIG_* env, never on the command line: an
  error message once leaked it). First NAS publish 3 Nov 2026; the Actions
  workflow was deleted then (GitHub dropped most of its scheduled runs).
  One T5: the PlatformIO project `firmware/` (`src/main.cpp`)
  downloads all four `<view>.raw` into LittleFS each hour; the button
  (BUTTON_1 = GPIO21, ext0 wake) cycles home → boat → chalet → mountain from flash with
  no Wi-Fi. Current view is kept in NVS (Preferences). After a button wake or power
  on / reset it stays awake 20 s after the last press (`AWAKE_MS`, button
  polled every 10 ms by an esp_timer with a 30 ms debounce, also during a
  refresh; an edge interrupt reading the level double-counted on bounce).
  Tested on the T5 23 Oct 2026: one log line per press, no double counts; hourly timer wakes sleep at
  once. `epd_poweroff()` between draws, `epd_poweroff_all()` only before
  deep sleep (it zeroes the driver's config register).
- Parked (25 Oct 2026): rain whiskers (10–90 %, rreq10h0/rreq90h0) like the
  MeteoSwiss app. Rain axis is 0–8 mm/h minimum like the app; the snow legend
  entry only shows when snow is forecast.
- Brownouts on button wake (25 Oct 2026): ~1 wake in 4 reset (brownout or
  full power loss, even on USB + battery), dying inside epd_init(), so the
  board restarted and re-downloaded (~20 s). Cause: epd_init switching the
  74HCT4094 power controls (power_disable, ep_stv, scan_direction) all at once
  from the all-0 sleep state. Fix: `step_power_controls()` walks them one at a
  time, 20 ms apart, before epd_init (0 brownouts in 12 wakes); config pins
  (GPIO0/12/13) are also held through deep sleep. Serial prints ms stamps,
  the reset reason, and the previous boot's last step (kept in RTC memory).
  Schematic: LilyGo-EPD47 repo, schematic/T5-ePaper-S3-V2.3.pdf.
  Open: the user still sees occasional brownouts after the fix (reported
  25 Oct 2026, "seldom, nothing major", not investigated). Next step if
  needed: USB serial shows the reset reason and the previous boot's last step.
- Screen clear: the driver's epd_clear() flashes black/white 4 times
  (~1.2 s). Hourly / power-on / reset redraws keep 4; button wakes and
  switches use `LIGHT_CLEAR_CYCLES` (platformio.ini build flag) = 1: no
  ghosting seen on the panel (25 Oct 2026), ~0.9 s faster.
  Pages is public (and needs a public repo on a free plan).
- Repo: https://github.com/frgaude/MeteoSwiss-local-forecast (public), Pages
  https://frgaude.github.io/MeteoSwiss-local-forecast/ (Source: branch
  `gh-pages`, `/`, since 3 Nov 2026; GitHub Actions before).

- Firmware builds with PlatformIO (`~/.platformio/penv/Scripts/pio.exe run`
  in `firmware/`): espressif32@6.12.0 (Arduino core 2.0.x), LilyGO's
  `T5-ePaper-S3` board file copied to `firmware/boards/`, LilyGo-EPD47 pinned
  to commit 5022422 of branch esp32s3. `include/secrets.h` is gitignored.

- Firmware runs on the T5 (flashed 23 Oct 2026 over native USB, COM14):
  downloads, display and button all work. Wakes at HH:40 (sleeps ≥ 5 min
  after a fetch), retries after 10 min on failure.

- Wind GRIB for NavimetriX (1 Dec 2026): `grib.py` (NAS, after render.py)
  publishes `leman_icon-ch1.grb2.bz2`, ICON-CH1-EPS control regridded to
  0.01° over the lake. NavimetriX imports local files only: no URL, and a
  file dropped into its GribFiles folder is ignored (tested); the user's
  laptop downloads it with a systemd user timer.
- Lutry station log (started 1 Dec 2026): `obs.py` → `obs_lutry.csv`, one row
  per round, measured hour at CHVD19 vs ICON-CH1 and the local forecast.
  WindSpots `stationdata.json` only returns data with `duration=1` (longer
  durations came back empty or failed, 1 Dec 2026). Mean speed is the plain
  mean; the direction is the mean vector's. As with the PV check, gather
  weeks (and windy days) before judging the models.
