Full name: Ayush Patel
Email: [provide actual email before submission]
Video: [provide unlisted 3-minute recording link before submission]
Run: python checker.py /path/to/data-pack

# RIDGELINE — Weather Data Integrity & Reliability Engine

An offline, evidence-driven data quality checker and network health report for multi-station environmental sensor networks.

## What the checker does

`checker.py` ingests station metadata (`stations.csv`), weather CSVs (`data/*.csv`), GPS NMEA logs (`gps/*.nmea`), and optional maintenance notes (`maintenance_log.md`), and writes `flags.csv` to the current working directory (`station_id,channel,start_utc,end_utc,issue,action,note`).

It classifies incidents into:
- `correct`: recoverable systematic errors with explicit transformations (clock shifts, relative pressure offsets, relative wind scaling, duplicate/replay removal retaining one original copy).
- `exclude`: unrecoverable sensor failures, outages, or weather-dependent biases.
- `keep`: unusual but corroborated real weather or non-weather metadata discrepancies.

## Installation

```bash
pip install -r requirements.txt
```

Requires Python 3.10+, `numpy`, and `pandas`. Runs completely offline.

## Analytical methodology

1. **GPS & sequence integrity (original file order):** Parses `$GPRMC`/`$GPGGA` with XOR checksums and coordinate/hemisphere/minute bounds, sorting GPS records by true GPS UTC / file order. Detects persistent logger-vs-GPS clock shifts, rejects any candidate shift that introduces timestamp collisions or non-monotonicity, and cross-checks against solar-elevation nighttime irradiance (`ghi_wm2`). Resolves clock overlaps *before* flagging trailing replayed blocks or exact duplicates.
2. **Physical bounds & duration-based persistence:** Safely coerces non-numeric values, flags out-of-bounds readings and `rh_pct > 100%` saturation episodes, detects isolated temperature spikes (`>= 15 C` from both local trend and peer median), and flags non-trivial flatlines (`>= 2 h` and `>= 6` intervals, broken at missing observation gaps) while ignoring normal overnight zero GHI, dry zero rain, and brief calm wind.
3. **Leave-one-station-out spatial peer validation:** Ranks nearby elevation-compatible peers (masking known faults and conflicting duplicates first) and uses sample-size-weighted two-sample median/MAD changepoint detection for additive pressure steps (`>= 2` peers), multiplicative wind scaling (`>= 3` peers when available), daytime-only temperature radiation bias (`ghi_wm2 > 400 W/m2` vs stable nighttime residuals), and rain-gauge blockages/dumps (while marking corroborated steady `0.2 mm` rain as `keep`).
4. **Maintenance corroboration:** Dynamically parses `maintenance_log.md` for keyword/date proximity without hardcoding station IDs or dates.

## Assumptions & correction conventions

- Stations share a regional synoptic weather regime for peer residual comparisons.
- `logger_interval_min` in `stations.csv` defines the expected sampling cadence.
- Relative corrections (`S02` pressure `-6.70 hPa`, `S07` wind `* 3.71`) restore historical relative consistency with the pre-fault baseline in the absence of an on-site absolute reference standard.

## Reproducible validation

Validated on temporary synthetic data packs (renamed stations `ST_A`–`ST_E`, shifted 2026 dates):
- **Negative controls:** 0 false positives on both 10-min (5 stations) and 30-min (3 stations) clean packs including a `-15 hPa` synoptic pressure swing, 3 h calm wind, and 4 h `100%` RH storm.
- **Fault injection:** 8/8 injected faults detected (missing 30 h gap, 24 h replay, `+8.5 hPa` pressure step, `0.35x` wind scaling, `103%` RH saturation, 36 h temp flatline, `-40 C` spike, `-180 min` clock shift).
- **Edge cases:** Passed single-station (0 peers) pack, rain dump with 0 wet peers, non-numeric values, invalid NMEA fields, constant readings across an outage gap, identical rounded values during a clock reset, forward shift + recovery, colliding clock correction rejection, and CLI execution from a separate working directory.

## Known limitations

- **Single changepoint per channel:** Detects the strongest persistent step per channel; multiple consecutive steps on the same channel would require recursive segmentation.
- **Daytime radiation bias:** Marked `exclude` rather than corrected because passive-shield heating varies non-linearly with irradiance and wind speed.
- **S07 wind scaling uncertainty:** Peer sensitivity spans `3.51x`–`3.93x` (median `3.71x`) without independent hardware calibration.

## Not completed / Author-supplied items

- `DECISIONS.md` (to be written by the author).
- `ai_logs/` conversation exports.
- Actual email address and 3-minute video recording link above.
