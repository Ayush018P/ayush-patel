"""
RIDGELINE — Weather Data Integrity & Reliability Engine

Offline analytical checker for environmental sensor networks.
Usage: python checker.py /path/to/data-pack
Writes flags.csv to the current working directory.
"""

from __future__ import annotations

import csv
import math
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

# ---------------------------------------------------------------------------
# Centralized analytical thresholds (with documented physical/statistical rationale)
# ---------------------------------------------------------------------------
THRESHOLDS = {
    # Physical validity bounds for surface meteorological sensors
    "TEMP_MIN_C": -50.0,
    "TEMP_MAX_C": 60.0,
    "RH_MIN_PCT": 0.0,
    "RH_MAX_PCT": 100.0,
    "PRESSURE_MIN_HPA": 500.0,
    "PRESSURE_MAX_HPA": 1100.0,
    "WIND_MIN_KMH": 0.0,
    "WIND_MAX_KMH": 250.0,
    "WIND_DIR_MIN_DEG": 0.0,
    "WIND_DIR_MAX_DEG": 360.0,
    "RAIN_MIN_MM": 0.0,
    "RAIN_MAX_10MIN_MM": 50.0,
    "GHI_MIN_WM2": 0.0,
    "GHI_MAX_WM2": 1500.0,

    # Duration-based persistence thresholds (independent of logging interval)
    "FLATLINE_MIN_HOURS": 2.0,           # Constant reading for >= 2 h while peers vary
    "FLATLINE_PEER_MIN_STD": 0.5,        # Peers must vary to rule out uniform weather

    # Humidity saturation fault detection
    "RH_SAT_THRESHOLD": 99.0,            # Near/at saturation
    "RH_SAT_MIN_DURATION_HRS": 12.0,     # Sustained saturation when peers are dry
    "RH_SAT_PEER_MAX_MEDIAN": 85.0,      # Distinguishes fault from regional storm

    # GPS & clock integrity
    "GPS_POS_DISCREPANCY_M": 500.0,      # Persistent position mismatch threshold
    "GPS_MIN_VALID_FIXES": 10,           # Minimum valid fixes for reliable inference
    "CLOCK_OFFSET_MIN_SEC": 120.0,       # Ignore sub-2-min jitter; flag persistent shifts
    "CLOCK_STABILITY_MAD_SEC": 60.0,     # Offset must be tightly clustered

    # Astronomical consistency
    "SOLAR_NIGHT_MAX_ELEV_DEG": -2.0,    # Below civil/nautical margin -> expect 0 GHI
    "SOLAR_NIGHT_GHI_WM2": 20.0,         # Significant irradiance during true night

    # Cross-station pressure step detection
    "PRESSURE_STEP_MIN_HPA": 2.5,        # Persistent step shift across >=2 peers
    "CHANGEPOINT_MIN_SUPPORT_HRS": 24.0, # Minimum duration before & after step
    "CHANGEPOINT_MIN_PEERS": 2,          # Require multi-peer corroboration

    # Cross-station wind scaling detection
    "WIND_PEER_MIN_KMH": 2.0,            # Avoid noisy ratios near calm wind
    "WIND_TARGET_MIN_KMH": 0.5,
    "WIND_SCALE_LOW": 0.50,              # Flag if post/pre ratio < 0.50 or > 2.00
    "WIND_SCALE_HIGH": 2.00,
    "WIND_MIN_PEERS": 3,                 # Require >=3 peers to rule out local wind exposure shifts

    # Daytime radiation / exposure bias on temperature
    "TEMP_RAD_DAY_GHI_MIN": 400.0,       # High solar load threshold
    "TEMP_RAD_BIAS_MIN_C": 1.2,          # Minimum daytime-only residual jump
    "TEMP_RAD_NIGHT_MAX_SHIFT_C": 0.6,   # Nighttime residual must remain stable

    # Isolated single-point / short sensor spike detection
    "TEMP_SPIKE_DEV_C": 15.0,            # Deviation from both local & peer median

    # Rain gauge blockage and dump detection
    "RAIN_BLOCKAGE_MIN_HRS": 48.0,       # Zero-rain window at target station
    "RAIN_BLOCKAGE_PEER_MIN_MM": 10.0,   # Peers must show substantial rain
    "RAIN_DUMP_10MIN_MM": 5.0,           # Implausible burst without peer rain
    "RAIN_DUMP_MAX_RH_PCT": 60.0,        # Low humidity contradicts convective storm
    "RAIN_DUMP_PEER_MAX_MM": 1.0,
    "RAIN_STEADY_TIP_MIN_HOURS": 2.0,    # >= 2 h of identical positive 0.2 mm tips

    # Replay / duplicate sequence detection
    "REPLAY_MIN_BLOCK_ROWS": 6,          # >= 1 hour of identical multi-channel rows
}

MEASUREMENT_COLS = [
    "temp_c",
    "rh_pct",
    "pressure_hpa",
    "wind_kmh",
    "wind_dir_deg",
    "rain_mm",
    "ghi_wm2",
]


@dataclass
class Flag:
    station_id: str
    channel: str
    start_utc: str
    end_utc: str
    issue: str
    action: str
    note: str


@dataclass
class MaintenanceNote:
    date: datetime
    station_id: str
    text: str


# ---------------------------------------------------------------------------
# Utility helpers
# ---------------------------------------------------------------------------
def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2.0 * r * math.asin(math.sqrt(min(1.0, a)))


def solar_elevation_deg(lat: float, lon: float, ts_utc: datetime) -> float:
    """Compute approximate solar elevation angle (degrees) for UTC timestamp."""
    doy = ts_utc.timetuple().tm_yday
    frac_hour = ts_utc.hour + ts_utc.minute / 60.0 + ts_utc.second / 3600.0
    gamma = 2.0 * math.pi / 365.0 * (doy - 1 + (frac_hour - 12.0) / 24.0)

    eq_time = 229.18 * (
        0.000075
        + 0.001868 * math.cos(gamma)
        - 0.032077 * math.sin(gamma)
        - 0.014615 * math.cos(2 * gamma)
        - 0.040849 * math.sin(2 * gamma)
    )
    decl = (
        0.006918
        - 0.399912 * math.cos(gamma)
        + 0.070257 * math.sin(gamma)
        - 0.006758 * math.cos(2 * gamma)
        + 0.000907 * math.sin(2 * gamma)
        - 0.002697 * math.cos(3 * gamma)
        + 0.00148 * math.sin(3 * gamma)
    )
    true_solar_min = (frac_hour * 60.0 + eq_time + 4.0 * lon) % 1440.0
    hour_angle_deg = true_solar_min / 4.0 - 180.0
    ha_rad = math.radians(hour_angle_deg)
    lat_rad = math.radians(lat)

    cos_zenith = (
        math.sin(lat_rad) * math.sin(decl)
        + math.cos(lat_rad) * math.cos(decl) * math.cos(ha_rad)
    )
    cos_zenith = max(-1.0, min(1.0, cos_zenith))
    return 90.0 - math.degrees(math.acos(cos_zenith))


def fmt_ts(ts: pd.Timestamp | datetime) -> str:
    return pd.Timestamp(ts).strftime("%Y-%m-%d %H:%M")


def parse_maintenance_log(pack_dir: Path) -> List[MaintenanceNote]:
    log_path = pack_dir / "maintenance_log.md"
    notes: List[MaintenanceNote] = []
    if not log_path.exists():
        return notes
    pattern = re.compile(r"^(\d{4}-\d{2}-\d{2})\s+([A-Za-z0-9_-]+)\s+(.+)$")
    for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = pattern.match(line.strip())
        if m:
            try:
                dt = datetime.strptime(m.group(1), "%Y-%m-%d")
                notes.append(MaintenanceNote(date=dt, station_id=m.group(2), text=m.group(3).strip()))
            except ValueError:
                continue
    return notes


def find_corroborating_note(
    notes: List[MaintenanceNote],
    station_id: str,
    target_ts: pd.Timestamp,
    keywords: Optional[List[str]] = None,
    max_days: int = 3,
) -> Optional[MaintenanceNote]:
    best = None
    best_dist = timedelta(days=max_days + 1)
    for n in notes:
        if n.station_id != station_id:
            continue
        dist = abs(pd.Timestamp(n.date) - target_ts.normalize())
        if dist <= timedelta(days=max_days):
            if keywords and not any(k.lower() in n.text.lower() for k in keywords):
                continue
            if dist < best_dist:
                best = n
                best_dist = dist
    return best


# ---------------------------------------------------------------------------
# GPS NMEA parsing & clock / position analysis
# ---------------------------------------------------------------------------
def verify_nmea_checksum(sentence: str) -> bool:
    if "*" not in sentence or not sentence.startswith("$"):
        return False
    body, chk_hex = sentence[1:].split("*", 1)
    chk_hex = chk_hex.strip()[:2]
    if len(chk_hex) != 2:
        return False
    try:
        expected = int(chk_hex, 16)
    except ValueError:
        return False
    calc = 0
    for ch in body:
        calc ^= ord(ch)
    return calc == expected


def parse_nmea_coord(raw: str, hemi: str, is_lon: bool) -> Optional[float]:
    if not raw or not hemi:
        return None
    valid_hemis = ("E", "W") if is_lon else ("N", "S")
    if hemi not in valid_hemis:
        return None
    deg_len = 3 if is_lon else 2
    if len(raw) <= deg_len:
        return None
    try:
        deg = int(raw[:deg_len])
        mins = float(raw[deg_len:])
        if deg < 0 or mins < 0.0 or mins >= 60.0:
            return None
        val = deg + mins / 60.0
        if hemi in ("S", "W"):
            val = -val
        max_abs = 180.0 if is_lon else 90.0
        if abs(val) > max_abs:
            return None
        return val
    except ValueError:
        return None


def analyze_gps_file(
    nmea_path: Path,
    station_meta: pd.Series,
) -> Tuple[pd.DataFrame, Optional[float]]:
    """
    Parse NMEA file in chronological GPS UTC / file order (never sorting by potentially
    faulty logger timestamps). Returns valid GPRMC clock/position records and median
    position discrepancy in meters.
    """
    records = []
    positions = []
    if not nmea_path.exists():
        return pd.DataFrame(), None

    with nmea_path.open("r", encoding="utf-8", errors="replace") as f:
        for order_idx, line in enumerate(f):
            line = line.strip()
            if not line or "$" not in line:
                continue
            dollar_idx = line.find("$")
            logger_str = line[:dollar_idx].rstrip(",").strip()
            sentence = line[dollar_idx:].strip()

            logger_ts = None
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
                try:
                    logger_ts = datetime.strptime(logger_str, fmt)
                    break
                except ValueError:
                    continue
            if logger_ts is None or not verify_nmea_checksum(sentence):
                continue

            fields = sentence.split("*")[0].split(",")
            stype = fields[0]
            if stype == "$GPRMC" and len(fields) >= 10:
                time_s, status = fields[1], fields[2]
                lat_raw, lat_h, lon_raw, lon_h = fields[3], fields[4], fields[5], fields[6]
                date_s = fields[9]
                if status != "A" or len(time_s) < 6 or len(date_s) != 6:
                    continue
                try:
                    gps_ts = datetime.strptime(date_s + time_s[:6], "%d%m%y%H%M%S")
                except ValueError:
                    continue
                offset_sec = (logger_ts - gps_ts).total_seconds()
                lat = parse_nmea_coord(lat_raw, lat_h, is_lon=False)
                lon = parse_nmea_coord(lon_raw, lon_h, is_lon=True)
                records.append({
                    "gps_order": order_idx,
                    "logger_ts": pd.Timestamp(logger_ts),
                    "gps_ts": pd.Timestamp(gps_ts),
                    "offset_sec": offset_sec,
                    "lat": lat,
                    "lon": lon,
                })
                if lat is not None and lon is not None:
                    positions.append((lat, lon))
            elif stype == "$GPGGA" and len(fields) >= 10:
                quality = fields[6]
                if quality.isdigit() and int(quality) > 0:
                    lat = parse_nmea_coord(fields[2], fields[3], is_lon=False)
                    lon = parse_nmea_coord(fields[4], fields[5], is_lon=True)
                    if lat is not None and lon is not None:
                        positions.append((lat, lon))

    gps_df = pd.DataFrame(records)
    if not gps_df.empty:
        gps_df = gps_df.sort_values(["gps_ts", "gps_order"]).reset_index(drop=True)

    pos_err_m = None
    if len(positions) >= THRESHOLDS["GPS_MIN_VALID_FIXES"]:
        med_lat = float(np.median([p[0] for p in positions]))
        med_lon = float(np.median([p[1] for p in positions]))
        pos_err_m = haversine_m(
            float(station_meta["lat"]), float(station_meta["lon"]), med_lat, med_lon
        )
    return gps_df, pos_err_m


# ---------------------------------------------------------------------------
# Stage 1: Clock correction (file-order), duplicate/replay removal, gaps
# ---------------------------------------------------------------------------
def _find_segment_bounds_in_raw(
    df: pd.DataFrame,
    gps_sorted: pd.DataFrame,
    run: np.ndarray,
    med_off_sec: float,
) -> Tuple[int, int]:
    """
    Map a contiguous GPS-offset run (ordered by true GPS UTC) onto original
    file-order row indices [start_idx, end_idx] without relying on sorted timestamps.
    """
    first_gps_ts = gps_sorted.loc[run[0], "gps_ts"]
    last_gps_ts = gps_sorted.loc[run[-1], "gps_ts"]
    first_logger_ts = gps_sorted.loc[run[0], "logger_ts"]
    last_logger_ts = gps_sorted.loc[run[-1], "logger_ts"]

    # If the shift begins after the start of the file, look for a jump in raw file order
    if run[0] == 0:
        start_idx = 0
    else:
        prev_gps_ts = gps_sorted.loc[run[0] - 1, "gps_ts"]
        diffs = df["ts"].diff()
        start_idx = None
        # Backward jump near transition (negative clock shift)
        if med_off_sec < 0:
            for bj_idx in diffs[diffs < pd.Timedelta(0)].index:
                if abs((df.loc[bj_idx, "ts"] - first_logger_ts).total_seconds()) <= 86400:
                    start_idx = int(bj_idx)
                    break
        # Forward jump near transition (positive clock shift)
        elif med_off_sec > 0:
            for fj_idx in diffs[diffs > pd.Timedelta(minutes=abs(med_off_sec) / 60.0 * 0.5)].index:
                if abs((df.loc[fj_idx, "ts"] - first_logger_ts).total_seconds()) <= 86400:
                    start_idx = int(fj_idx)
                    break
        if start_idx is None:
            # Fallback: first row in file order after previous unshifted GPS time
            cand = df.index[df["ts"] > prev_gps_ts]
            start_idx = int(cand[0]) if len(cand) > 0 else 0

    # If the clock recovers before the end of the file, locate the recovery jump
    if run[-1] >= len(gps_sorted) - 2:
        end_idx = len(df) - 1
    else:
        next_gps_ts = gps_sorted.loc[run[-1] + 1, "gps_ts"]
        diffs = df["ts"].diff()
        end_idx = None
        for idx in range(start_idx + 1, len(df)):
            # Recovery from negative shift -> forward jump; from positive shift -> backward jump
            d_sec = diffs.iloc[idx].total_seconds() if pd.notna(diffs.iloc[idx]) else 0.0
            if med_off_sec < 0 and d_sec > abs(med_off_sec) * 0.5:
                if abs((df.loc[idx - 1, "ts"] - last_logger_ts).total_seconds()) <= 86400:
                    end_idx = idx - 1
                    break
            elif med_off_sec > 0 and d_sec < 0:
                if abs((df.loc[idx - 1, "ts"] - last_logger_ts).total_seconds()) <= 86400:
                    end_idx = idx - 1
                    break
        if end_idx is None:
            cand = df.index[(df.index >= start_idx) & (df["ts"] <= next_gps_ts)]
            end_idx = int(cand[-1]) if len(cand) > 0 else len(df) - 1

    return start_idx, end_idx


def inspect_raw_sequence_and_clock(
    sid: str,
    raw_df: pd.DataFrame,
    interval_min: int,
    gps_df: pd.DataFrame,
    station_meta: pd.Series,
    maint_notes: List[MaintenanceNote],
) -> Tuple[pd.DataFrame, List[Flag]]:
    """
    1. Coerce numeric measurement columns safely.
    2. Detect & validate GPS clock shifts in original file order BEFORE deduplication
       (so identical rounded measurements during a clock-reset overlap are not deleted).
    3. Detect trailing replayed blocks, exact duplicates, conflicting duplicates, and gaps.
    """
    flags: List[Flag] = []
    df = raw_df.copy()
    df["ts"] = pd.to_datetime(df["timestamp_utc"], errors="coerce")
    bad_ts_count = int(df["ts"].isna().sum())
    if bad_ts_count > 0:
        flags.append(Flag(
            station_id=sid,
            channel="all",
            start_utc=fmt_ts(df["ts"].dropna().min()) if df["ts"].notna().any() else "1970-01-01 00:00",
            end_utc=fmt_ts(df["ts"].dropna().max()) if df["ts"].notna().any() else "1970-01-01 00:00",
            issue="malformed timestamps",
            action="exclude",
            note=f"{bad_ts_count} rows had unparseable timestamp_utc values and were excluded.",
        ))
    df = df.dropna(subset=["ts"]).reset_index(drop=True)

    present_cols = [c for c in MEASUREMENT_COLS if c in df.columns]
    for col in present_cols:
        coerced = pd.to_numeric(df[col], errors="coerce")
        non_num = int((df[col].notna() & coerced.isna()).sum())
        if non_num > 0:
            bad_rows = df.loc[df[col].notna() & coerced.isna(), "ts"]
            flags.append(Flag(
                station_id=sid,
                channel=col,
                start_utc=fmt_ts(bad_rows.min()),
                end_utc=fmt_ts(bad_rows.max()),
                issue="non-numeric measurement",
                action="exclude",
                note=f"{non_num} non-numeric entries in {col} coerced to missing.",
            ))
        df[col] = coerced

    if df.empty:
        return df.set_index("ts"), flags

    # 1. GPS-verified clock shift detection & validation (before duplicate removal)
    if not gps_df.empty and len(gps_df) >= THRESHOLDS["GPS_MIN_VALID_FIXES"]:
        gps_sorted = gps_df.sort_values(["gps_ts", "gps_order"]).reset_index(drop=True)
        offsets = gps_sorted["offset_sec"].values
        shifted_mask = np.abs(offsets) > THRESHOLDS["CLOCK_OFFSET_MIN_SEC"]
        if shifted_mask.any():
            idx_shifted = np.where(shifted_mask)[0]
            runs = np.split(idx_shifted, np.where(np.diff(idx_shifted) != 1)[0] + 1)
            for run in runs:
                if len(run) < 3:
                    continue
                seg_offsets = offsets[run]
                med_off_sec = float(np.median(seg_offsets))
                mad_sec = float(np.median(np.abs(seg_offsets - med_off_sec)))
                if mad_sec > THRESHOLDS["CLOCK_STABILITY_MAD_SEC"]:
                    continue

                corr_min = int(round(-med_off_sec / 60.0))
                if corr_min == 0:
                    continue

                start_idx, end_idx = _find_segment_bounds_in_raw(df, gps_sorted, run, med_off_sec)
                if end_idx < start_idx:
                    continue

                start_ts = df.loc[start_idx, "ts"]
                end_ts = df.loc[end_idx, "ts"]

                # Test candidate correction on the file-order segment only
                df_test = df.copy()
                df_test.loc[start_idx:end_idx, "ts"] = df_test.loc[start_idx:end_idx, "ts"] + pd.Timedelta(minutes=corr_min)

                # Reject if correction introduces timestamp collisions or breaks continuity
                # (ignoring any trailing replay block at the very end that hasn't been stripped yet)
                seg_collisions = int(df_test.loc[start_idx:end_idx, "ts"].duplicated().sum())
                overlap_with_prior = int(
                    df_test.loc[start_idx:end_idx, "ts"].isin(df_test.loc[: max(0, start_idx - 1), "ts"]).sum()
                ) if start_idx > 0 else 0
                overlap_with_after = int(
                    df_test.loc[start_idx:end_idx, "ts"].isin(df_test.loc[end_idx + 1 :, "ts"]).sum()
                ) if end_idx < len(df_test) - 1 else 0
                seg_non_mono = int((df_test.loc[start_idx:end_idx, "ts"].diff() <= pd.Timedelta(0)).sum())

                if seg_collisions > 0 or overlap_with_prior > 0 or overlap_with_after > 0 or seg_non_mono > 0:
                    flags.append(Flag(
                        station_id=sid,
                        channel="all",
                        start_utc=fmt_ts(start_ts),
                        end_utc=fmt_ts(end_ts),
                        issue="ambiguous clock offset",
                        action="exclude",
                        note=(
                            f"GPS indicates {med_off_sec / 60.0:+.1f} min offset (MAD {mad_sec:.0f}s), "
                            f"but shifting introduces {seg_collisions + overlap_with_prior + overlap_with_after} collisions "
                            f"and {seg_non_mono} non-monotonic steps; correction rejected."
                        ),
                    ))
                    continue

                # Astronomical consistency across ALL affected observations
                lat, lon = float(station_meta["lat"]), float(station_meta["lon"])
                seg_df = df.iloc[start_idx : end_idx + 1]
                night_bad_before = 0
                night_bad_after = 0
                if "ghi_wm2" in seg_df.columns:
                    for _, row in seg_df.iterrows():
                        ghi = row["ghi_wm2"]
                        if pd.notna(ghi) and ghi > THRESHOLDS["SOLAR_NIGHT_GHI_WM2"]:
                            if solar_elevation_deg(lat, lon, row["ts"].to_pydatetime()) < THRESHOLDS["SOLAR_NIGHT_MAX_ELEV_DEG"]:
                                night_bad_before += 1
                            corr_t = (row["ts"] + pd.Timedelta(minutes=corr_min)).to_pydatetime()
                            if solar_elevation_deg(lat, lon, corr_t) < THRESHOLDS["SOLAR_NIGHT_MAX_ELEV_DEG"]:
                                night_bad_after += 1

                m_note = find_corroborating_note(maint_notes, sid, start_ts, ["clock", "battery", "reboot", "time"])
                solar_msg = (
                    f"; nighttime GHI>{THRESHOLDS['SOLAR_NIGHT_GHI_WM2']:.0f} W/m2 anomalies drop from {night_bad_before} to {night_bad_after}"
                    if night_bad_before > night_bad_after
                    else ""
                )
                maint_msg = f"; coincides with maintenance ({m_note.date.strftime('%Y-%m-%d')})" if m_note else ""
                sign_str = f"{corr_min:+d} min ({corr_min / 60.0:+.1f} h)"

                flags.append(Flag(
                    station_id=sid,
                    channel="all",
                    start_utc=fmt_ts(start_ts),
                    end_utc=fmt_ts(end_ts),
                    issue="clock offset",
                    action="correct",
                    note=(
                        f"Add {sign_str} to timestamp_utc for file segment {fmt_ts(start_ts)} to {fmt_ts(end_ts)}: "
                        f"GPS offset {med_off_sec / 60.0:+.1f} min (MAD {mad_sec:.0f}s){solar_msg}{maint_msg}; "
                        f"0 collisions and continuous sequence post-correction."
                    ),
                ))
                df = df_test

    # 2. Detect replayed blocks & exact duplicate rows (now safe after clock resolution)
    replay_indices = set()
    block_len = THRESHOLDS["REPLAY_MIN_BLOCK_ROWS"]
    if len(df) >= 2 and present_cols:
        dup_mask = df.duplicated(subset=["ts"] + present_cols, keep="first")
        if dup_mask.any():
            dup_idx = np.where(dup_mask.values)[0]
            runs = np.split(dup_idx, np.where(np.diff(dup_idx) != 1)[0] + 1)
            for run in runs:
                if len(run) >= block_len:
                    replay_indices.update(run.tolist())
                    start_ts = df.loc[run[0], "ts"]
                    end_ts = df.loc[run[-1], "ts"]
                    m_note = find_corroborating_note(maint_notes, sid, start_ts, ["twice", "same day", "repeat", "duplicate"])
                    extra = f"; corroborated by maintenance note ({m_note.date.strftime('%Y-%m-%d')})" if m_note else ""
                    flags.append(Flag(
                        station_id=sid,
                        channel="all",
                        start_utc=fmt_ts(start_ts),
                        end_utc=fmt_ts(end_ts),
                        issue="replayed data block",
                        action="correct",
                        note=(
                            f"Remove {len(run)} trailing duplicate rows replaying {fmt_ts(start_ts)} to {fmt_ts(end_ts)} "
                            f"and retain one valid original copy{extra}."
                        ),
                    ))
                else:
                    for idx in run:
                        replay_indices.add(int(idx))
                        ts_val = df.loc[idx, "ts"]
                        flags.append(Flag(
                            station_id=sid,
                            channel="all",
                            start_utc=fmt_ts(ts_val),
                            end_utc=fmt_ts(ts_val),
                            issue="exact duplicate record",
                            action="correct",
                            note=f"Remove exact duplicate row at {fmt_ts(ts_val)} and retain one valid original copy.",
                        ))

    if replay_indices:
        df = df.drop(index=list(replay_indices)).reset_index(drop=True)

    # 3. Conflicting duplicate timestamps (exclude from peer pool so they don't contaminate references)
    conflicting_ts = set()
    ts_dups = df[df.duplicated(subset=["ts"], keep=False)]
    if not ts_dups.empty:
        for ts_val, grp in ts_dups.groupby("ts"):
            if grp[present_cols].drop_duplicates().shape[0] > 1:
                conflicting_ts.add(ts_val)
                flags.append(Flag(
                    station_id=sid,
                    channel="all",
                    start_utc=fmt_ts(ts_val),
                    end_utc=fmt_ts(ts_val),
                    issue="conflicting duplicate timestamp",
                    action="exclude",
                    note=f"Multiple distinct measurement rows share timestamp {fmt_ts(ts_val)} without resolved clock offset.",
                ))

    df = df.sort_values("ts").drop_duplicates(subset=["ts"], keep="first").reset_index(drop=True)
    if conflicting_ts:
        df.loc[df["ts"].isin(conflicting_ts), present_cols] = np.nan

    # 4. Detect missing observation intervals (gaps > expected logger_interval_min)
    expected_td = pd.Timedelta(minutes=interval_min)
    ts_diffs = df["ts"].diff()
    for idx in ts_diffs[ts_diffs > expected_td].index:
        prev_ts = df.loc[idx - 1, "ts"]
        next_ts = df.loc[idx, "ts"]
        missing_start = prev_ts + expected_td
        missing_end = next_ts - expected_td
        n_missing = int((next_ts - prev_ts) / expected_td) - 1
        if n_missing <= 0:
            continue
        m_note = find_corroborating_note(maint_notes, sid, missing_start, ["sim", "data", "stopped", "link", "comm", "offline"])
        cause = f" (maintenance note {m_note.date.strftime('%Y-%m-%d')}: communication/SIM outage)" if m_note else ""
        flags.append(Flag(
            station_id=sid,
            channel="all",
            start_utc=fmt_ts(missing_start),
            end_utc=fmt_ts(missing_end),
            issue="missing observations",
            action="exclude",
            note=f"{n_missing} consecutive {interval_min}-min intervals missing ({(n_missing * interval_min) / 60.0:.1f} h){cause}.",
        ))

    return df.set_index("ts"), flags


# ---------------------------------------------------------------------------
# Stage 2: Single-station physical bounds & duration-based flatlines
# ---------------------------------------------------------------------------
def check_physical_bounds_and_flatlines(
    sid: str,
    df: pd.DataFrame,
    peer_dfs: Dict[str, pd.DataFrame],
    interval_min: int,
) -> Tuple[pd.DataFrame, List[Flag]]:
    """
    Detect physically impossible values and persistent sensor flatlines.
    Breaks flatline runs at missing observation gaps and scales thresholds by interval_min.
    """
    flags: List[Flag] = []
    clean = df.copy()
    if clean.empty:
        return clean, flags

    bounds = {
        "temp_c": (THRESHOLDS["TEMP_MIN_C"], THRESHOLDS["TEMP_MAX_C"]),
        "rh_pct": (THRESHOLDS["RH_MIN_PCT"], THRESHOLDS["RH_MAX_PCT"]),
        "pressure_hpa": (THRESHOLDS["PRESSURE_MIN_HPA"], THRESHOLDS["PRESSURE_MAX_HPA"]),
        "wind_kmh": (THRESHOLDS["WIND_MIN_KMH"], THRESHOLDS["WIND_MAX_KMH"]),
        "wind_dir_deg": (THRESHOLDS["WIND_DIR_MIN_DEG"], THRESHOLDS["WIND_DIR_MAX_DEG"]),
        "rain_mm": (THRESHOLDS["RAIN_MIN_MM"], THRESHOLDS["RAIN_MAX_10MIN_MM"]),
        "ghi_wm2": (THRESHOLDS["GHI_MIN_WM2"], THRESHOLDS["GHI_MAX_WM2"]),
    }

    # 1. Physical bounds (special handling for RH > 100% saturation episodes)
    for col, (lo, hi) in bounds.items():
        if col not in clean.columns:
            continue
        bad_mask = (clean[col] < lo) | (clean[col] > hi)
        if not bad_mask.any():
            continue

        if col == "rh_pct" and (clean[col] > hi).sum() >= max(3, int(round(60.0 / interval_min))):
            sat_mask = clean[col] >= THRESHOLDS["RH_SAT_THRESHOLD"]
            ts_gap = clean.index.to_series().diff() > pd.Timedelta(minutes=interval_min * 1.5)
            groups = (sat_mask.ne(sat_mask.shift()) | ts_gap).cumsum()
            for _, grp in clean[sat_mask].groupby(groups[sat_mask]):
                if (grp[col] > hi).any():
                    s_ts, e_ts = grp.index[0], grp.index[-1]
                    n_over = int((grp[col] > hi).sum())
                    max_val = float(grp[col].max())
                    peer_meds = [
                        float(p.loc[s_ts:e_ts, "rh_pct"].median())
                        for p in peer_dfs.values()
                        if "rh_pct" in p.columns and p.loc[s_ts:e_ts, "rh_pct"].notna().any()
                    ]
                    peer_str = f" (peers median {np.median(peer_meds):.0f}%)" if peer_meds else ""
                    flags.append(Flag(
                        station_id=sid,
                        channel="rh_pct",
                        start_utc=fmt_ts(s_ts),
                        end_utc=fmt_ts(e_ts),
                        issue="humidity sensor saturation",
                        action="exclude",
                        note=f"RH reached {max_val:.0f}% ({n_over} readings >100%) across {len(grp)} intervals{peer_str}.",
                    ))
                    clean.loc[s_ts:e_ts, col] = np.nan

            rem_bad = (clean[col] < lo) | (clean[col] > hi)
            for ts_val in clean.index[rem_bad]:
                val = clean.loc[ts_val, col]
                flags.append(Flag(
                    station_id=sid,
                    channel=col,
                    start_utc=fmt_ts(ts_val),
                    end_utc=fmt_ts(ts_val),
                    issue="out-of-bounds value",
                    action="exclude",
                    note=f"Physically invalid {col}={val:.1f} (valid [{lo}, {hi}]).",
                ))
                clean.loc[ts_val, col] = np.nan
        else:
            for ts_val in clean.index[bad_mask]:
                val = clean.loc[ts_val, col]
                flags.append(Flag(
                    station_id=sid,
                    channel=col,
                    start_utc=fmt_ts(ts_val),
                    end_utc=fmt_ts(ts_val),
                    issue="sensor error spike",
                    action="exclude",
                    note=f"Physically implausible {col}={val:.1f} (outside [{lo}, {hi}]).",
                ))
                clean.loc[ts_val, col] = np.nan

    # 1b. Isolated temperature spikes (deviating >=15 C from both local trend & peer median)
    if "temp_c" in clean.columns and peer_dfs:
        t_series = clean["temp_c"]
        win = max(5, int(round(60.0 / interval_min)) | 1)
        local_med = t_series.rolling(window=win, center=True, min_periods=3).median()
        local_dev = (t_series - local_med).abs()
        for ts_val in clean.index[local_dev >= THRESHOLDS["TEMP_SPIKE_DEV_C"]]:
            val = float(clean.loc[ts_val, "temp_c"])
            peer_vals = [
                float(p.loc[ts_val, "temp_c"])
                for p in peer_dfs.values()
                if "temp_c" in p.columns and ts_val in p.index and pd.notna(p.loc[ts_val, "temp_c"])
            ]
            if peer_vals:
                p_med = float(np.median(peer_vals))
                if abs(val - p_med) >= THRESHOLDS["TEMP_SPIKE_DEV_C"]:
                    flags.append(Flag(
                        station_id=sid,
                        channel="temp_c",
                        start_utc=fmt_ts(ts_val),
                        end_utc=fmt_ts(ts_val),
                        issue="sensor error spike",
                        action="exclude",
                        note=f"Isolated temp_c={val:.1f} C deviates {val - p_med:+.1f} C from peer median ({p_med:.1f} C) and local trend.",
                    ))
                    clean.loc[ts_val, "temp_c"] = np.nan

    # 2. Persistent flatlines (duration-based >= 2h AND >= 6 samples, broken at missing gaps)
    min_run = max(6, int(round(THRESHOLDS["FLATLINE_MIN_HOURS"] * 60.0 / interval_min)))
    ts_gap = clean.index.to_series().diff() > pd.Timedelta(minutes=interval_min * 1.5)
    for col in ("temp_c", "pressure_hpa", "wind_kmh", "rh_pct"):
        if col not in clean.columns:
            continue
        vals = clean[col]
        valid = vals.notna()
        run_id = (vals.ne(vals.shift()) | ~valid | ts_gap).cumsum()
        for _, grp in clean[valid].groupby(run_id[valid]):
            if len(grp) < min_run:
                continue
            stuck_val = float(grp[col].iloc[0])
            if col == "wind_kmh" and stuck_val == 0.0 and len(grp) < min_run * 2:
                continue
            s_ts, e_ts = grp.index[0], grp.index[-1]
            peer_stds = [
                float(p.loc[s_ts:e_ts, col].std())
                for p in peer_dfs.values()
                if col in p.columns and p.loc[s_ts:e_ts, col].notna().sum() >= min_run
            ]
            if peer_stds and np.median(peer_stds) < THRESHOLDS["FLATLINE_PEER_MIN_STD"]:
                continue
            if col == "rh_pct" and stuck_val >= THRESHOLDS["RH_SAT_THRESHOLD"]:
                dur_hrs = len(grp) * interval_min / 60.0
                peer_meds = [
                    float(p.loc[s_ts:e_ts, "rh_pct"].median())
                    for p in peer_dfs.values()
                    if "rh_pct" in p.columns and p.loc[s_ts:e_ts, "rh_pct"].notna().any()
                ]
                if not peer_stds or dur_hrs < THRESHOLDS["RH_SAT_MIN_DURATION_HRS"] or (
                    peer_meds and np.median(peer_meds) >= THRESHOLDS["RH_SAT_PEER_MAX_MEDIAN"]
                ):
                    continue

            peer_info = f"; peer std={np.median(peer_stds):.2f}" if peer_stds else ""
            flags.append(Flag(
                station_id=sid,
                channel=col,
                start_utc=fmt_ts(s_ts),
                end_utc=fmt_ts(e_ts),
                issue="sensor flatline",
                action="exclude",
                note=f"{col} stuck at {stuck_val} for {len(grp)} consecutive intervals ({len(grp)*interval_min/60.0:.1f} h){peer_info}.",
            ))
            clean.loc[s_ts:e_ts, col] = np.nan

    return clean, flags


# ---------------------------------------------------------------------------
# Stage 3: Spatially aware peer comparisons & change-point detection
# ---------------------------------------------------------------------------
def select_peers(
    sid: str,
    stations: pd.DataFrame,
    clean_dfs: Dict[str, pd.DataFrame],
    max_peers: int = 5,
) -> List[str]:
    """Rank peer stations by geographic proximity and elevation similarity."""
    row = stations[stations["station_id"] == sid].iloc[0]
    scored = []
    for _, other in stations.iterrows():
        oid = str(other["station_id"])
        if oid == sid or oid not in clean_dfs or clean_dfs[oid].empty:
            continue
        dist_km = haversine_m(float(row["lat"]), float(row["lon"]), float(other["lat"]), float(other["lon"])) / 1000.0
        elev_diff_m = abs(float(row["elevation_m"]) - float(other["elevation_m"]))
        score = dist_km + 0.1 * elev_diff_m
        scored.append((score, oid))
    scored.sort(key=lambda x: x[0])
    return [oid for _, oid in scored[:max_peers]]


def find_best_step_changepoint(series: pd.Series, min_support: int) -> Optional[Tuple[pd.Timestamp, float, float, float]]:
    """
    Find the single most significant persistent step change in a 1D residual series
    using sample-size-weighted robust location shift (CUSUM-style two-sample median test).
    Returns (changepoint_ts, before_median, after_median, step_magnitude) or None.
    """
    s = series.dropna()
    n = len(s)
    if n < 2 * min_support or min_support < 3:
        return None

    vals = s.values
    best_score = 0.0
    best_result = None
    best_effect = 0.0
    step = max(1, min(12, n // 30))
    for k in range(min_support, n - min_support + 1, step):
        pre = vals[:k]
        post = vals[k:]
        med_pre = float(np.median(pre))
        med_post = float(np.median(post))
        delta = med_post - med_pre
        mad_pre = float(np.median(np.abs(pre - med_pre)))
        mad_post = float(np.median(np.abs(post - med_post)))
        pooled_scale = max(0.2, 0.5 * (mad_pre + mad_post) * 1.4826)
        effect = abs(delta) / pooled_scale
        score = effect * math.sqrt((k * (n - k)) / n)
        if score > best_score:
            best_score = score
            best_effect = effect
            best_result = (s.index[k], med_pre, med_post, delta)

    if best_result is None or best_score < 6.0 or best_effect < 0.6:
        return None

    # Refine exact index within +/- 3 coarse steps around the peak
    coarse_ts = best_result[0]
    pos = s.index.get_loc(coarse_ts)
    lo = max(min_support, pos - step * 3)
    hi = min(n - min_support, pos + step * 3)
    best_refine = best_result
    best_var_red = -float("inf")
    for k in range(lo, hi + 1):
        pre = vals[:k]
        post = vals[k:]
        med_pre = float(np.median(pre))
        med_post = float(np.median(post))
        abs_dev = float(np.sum(np.abs(pre - med_pre)) + np.sum(np.abs(post - med_post)))
        score = -abs_dev
        if score > best_var_red:
            best_var_red = score
            best_refine = (s.index[k], med_pre, med_post, med_post - med_pre)

    return best_refine


def check_pressure_steps(
    sid: str,
    clean_df: pd.DataFrame,
    peer_ids: List[str],
    clean_dfs: Dict[str, pd.DataFrame],
    interval_min: int,
    maint_notes: List[MaintenanceNote],
) -> List[Flag]:
    if clean_df.empty or "pressure_hpa" not in clean_df.columns or len(peer_ids) < THRESHOLDS["CHANGEPOINT_MIN_PEERS"]:
        return []
    min_support = max(6, int(round(THRESHOLDS["CHANGEPOINT_MIN_SUPPORT_HRS"] * 60.0 / interval_min)))
    peer_steps = []
    for pid in peer_ids:
        if "pressure_hpa" not in clean_dfs[pid].columns:
            continue
        diff = (clean_df["pressure_hpa"] - clean_dfs[pid]["pressure_hpa"]).dropna()
        cp = find_best_step_changepoint(diff, min_support)
        if cp and abs(cp[3]) >= THRESHOLDS["PRESSURE_STEP_MIN_HPA"]:
            cp_ts, med_pre, med_post, delta = cp
            mad_pre = float(np.median(np.abs(diff[:cp_ts].iloc[:-1] - med_pre)))
            mad_post = float(np.median(np.abs(diff[cp_ts:] - med_post)))
            if abs(delta) > 3.0 * max(0.3, mad_pre, mad_post):
                peer_steps.append((pid, cp_ts, delta))

    if len(peer_steps) < THRESHOLDS["CHANGEPOINT_MIN_PEERS"]:
        return []

    ts_list = sorted([x[1] for x in peer_steps])
    med_ts = ts_list[len(ts_list) // 2]
    aligned = [x for x in peer_steps if abs((x[1] - med_ts).total_seconds()) <= 172800]
    if len(aligned) < THRESHOLDS["CHANGEPOINT_MIN_PEERS"]:
        return []

    deltas = [x[2] for x in aligned]
    if not (all(d > 0 for d in deltas) or all(d < 0 for d in deltas)):
        return []

    est_offset = float(np.median(deltas))
    aligned_diffs = []
    for pid, _, _ in aligned:
        d = (clean_df["pressure_hpa"] - clean_dfs[pid]["pressure_hpa"]).dropna()
        if not d[:med_ts].empty:
            d = d - d[:med_ts].median()
            aligned_diffs.append(d)
    step_ts = aligned[0][1]
    if aligned_diffs:
        comp = pd.concat(aligned_diffs, axis=1).median(axis=1).dropna()
        comp_cp = find_best_step_changepoint(comp, min_support)
        if comp_cp is not None:
            step_ts = comp_cp[0]

    end_ts = clean_df.index[-1]
    m_note = find_corroborating_note(maint_notes, sid, step_ts, ["pressure", "board", "calibrat", "swap"])
    maint_str = f"; corroborated by maintenance note ({m_note.date.strftime('%Y-%m-%d')})" if m_note else ""
    corr_val = -est_offset

    return [Flag(
        station_id=sid,
        channel="pressure_hpa",
        start_utc=fmt_ts(step_ts),
        end_utc=fmt_ts(end_ts),
        issue="pressure calibration offset",
        action="correct",
        note=(
            f"Add {corr_val:+.2f} hPa to pressure_hpa from {fmt_ts(step_ts)} onward to restore historical relative "
            f"consistency (no absolute barometric reference): {est_offset:+.2f} hPa step across {len(aligned)} peers "
            f"(range {min(deltas):+.2f} to {max(deltas):+.2f} hPa){maint_str}."
        ),
    )]


def check_wind_scaling(
    sid: str,
    clean_df: pd.DataFrame,
    peer_ids: List[str],
    clean_dfs: Dict[str, pd.DataFrame],
    interval_min: int,
    maint_notes: List[MaintenanceNote],
) -> List[Flag]:
    if clean_df.empty or "wind_kmh" not in clean_df.columns or not peer_ids:
        return []
    req_peers = min(THRESHOLDS["WIND_MIN_PEERS"], len(peer_ids))
    if req_peers < 2:
        return []
    min_support = max(6, int(round(THRESHOLDS["CHANGEPOINT_MIN_SUPPORT_HRS"] * 60.0 / interval_min)))
    peer_shifts = []

    for pid in peer_ids:
        if "wind_kmh" not in clean_dfs[pid].columns:
            continue
        joined = clean_df[["wind_kmh"]].join(clean_dfs[pid][["wind_kmh"]], rsuffix="_p").dropna()
        valid = joined[
            (joined["wind_kmh"] > THRESHOLDS["WIND_TARGET_MIN_KMH"])
            & (joined["wind_kmh_p"] > THRESHOLDS["WIND_PEER_MIN_KMH"])
        ]
        if len(valid) < 2 * min_support:
            continue
        log_ratio = np.log(valid["wind_kmh"] / valid["wind_kmh_p"])
        cp = find_best_step_changepoint(log_ratio, min_support)
        if cp:
            cp_ts, pre_lr, post_lr, _ = cp
            scale_factor = math.exp(post_lr - pre_lr)
            if scale_factor < THRESHOLDS["WIND_SCALE_LOW"] or scale_factor > THRESHOLDS["WIND_SCALE_HIGH"]:
                peer_shifts.append((pid, cp_ts, scale_factor))

    if len(peer_shifts) < req_peers:
        return []

    ts_list = sorted([x[1] for x in peer_shifts])
    med_ts = ts_list[len(ts_list) // 2]
    aligned = [x for x in peer_shifts if abs((x[1] - med_ts).total_seconds()) <= 172800]
    if len(aligned) < req_peers:
        return []

    scales = [x[2] for x in aligned]
    med_scale = float(np.median(scales))
    corr_factor = 1.0 / med_scale
    inv_factors = [1.0 / s for s in scales]
    step_ts = med_ts
    end_ts = clean_df.index[-1]
    m_note = find_corroborating_note(maint_notes, sid, step_ts, ["anemometer", "wind", "cups", "spare"])
    maint_str = f"; corroborated by maintenance note ({m_note.date.strftime('%Y-%m-%d')})" if m_note else ""

    return [Flag(
        station_id=sid,
        channel="wind_kmh",
        start_utc=fmt_ts(step_ts),
        end_utc=fmt_ts(end_ts),
        issue="anemometer scaling error",
        action="correct",
        note=(
            f"Estimated relative scaling correction: multiply wind_kmh by {corr_factor:.2f} from {fmt_ts(step_ts)} onward "
            f"(peer sensitivity {min(inv_factors):.2f}x-{max(inv_factors):.2f}x across {len(aligned)} peers, "
            f"no independent hardware calibration){maint_str}."
        ),
    )]


def check_temp_radiation_bias(
    sid: str,
    clean_df: pd.DataFrame,
    peer_ids: List[str],
    clean_dfs: Dict[str, pd.DataFrame],
    interval_min: int,
    maint_notes: List[MaintenanceNote],
) -> List[Flag]:
    if clean_df.empty or "temp_c" not in clean_df.columns or "ghi_wm2" not in clean_df.columns or len(peer_ids) < THRESHOLDS["CHANGEPOINT_MIN_PEERS"]:
        return []
    min_support = max(6, int(round(THRESHOLDS["CHANGEPOINT_MIN_SUPPORT_HRS"] * 60.0 / interval_min)) // 3)
    day_shifts = []
    night_shifts = []

    for pid in peer_ids:
        if "temp_c" not in clean_dfs[pid].columns:
            continue
        joined = clean_df[["temp_c", "ghi_wm2"]].join(clean_dfs[pid][["temp_c"]], rsuffix="_p").dropna()
        joined["diff"] = joined["temp_c"] - joined["temp_c_p"]
        day_s = joined[joined["ghi_wm2"] > THRESHOLDS["TEMP_RAD_DAY_GHI_MIN"]]["diff"]
        night_s = joined[joined["ghi_wm2"] == 0]["diff"]
        cp_day = find_best_step_changepoint(day_s, min_support)
        if cp_day and cp_day[3] >= THRESHOLDS["TEMP_RAD_BIAS_MIN_C"]:
            cp_ts = cp_day[0]
            n_pre = night_s[:cp_ts].median() if len(night_s[:cp_ts]) > 10 else np.nan
            n_post = night_s[cp_ts:].median() if len(night_s[cp_ts:]) > 10 else np.nan
            if not np.isnan(n_pre) and not np.isnan(n_post):
                n_delta = float(n_post - n_pre)
                if abs(n_delta) <= THRESHOLDS["TEMP_RAD_NIGHT_MAX_SHIFT_C"]:
                    day_shifts.append((pid, cp_ts, cp_day[3]))
                    night_shifts.append(n_delta)

    if len(day_shifts) < THRESHOLDS["CHANGEPOINT_MIN_PEERS"]:
        return []

    best_cluster = []
    for anchor in day_shifts:
        cand = [x for x in day_shifts if abs((x[1] - anchor[1]).total_seconds()) <= 432000]
        if len(cand) > len(best_cluster):
            best_cluster = cand
    aligned = best_cluster
    if len(aligned) < THRESHOLDS["CHANGEPOINT_MIN_PEERS"]:
        return []

    med_day_bias = float(np.median([x[2] for x in aligned]))
    med_night_delta = float(np.median(night_shifts))
    start_ts = min(x[1] for x in aligned)
    end_ts = clean_df.index[-1]
    m_note = find_corroborating_note(maint_notes, sid, start_ts, ["shield", "paint", "fence", "post", "radiation"])
    maint_str = f"; coincides with maintenance ({m_note.date.strftime('%Y-%m-%d')})" if m_note else ""

    return [Flag(
        station_id=sid,
        channel="temp_c",
        start_utc=fmt_ts(start_ts),
        end_utc=fmt_ts(end_ts),
        issue="daytime radiation exposure bias",
        action="exclude",
        note=(
            f"Daytime (GHI>{THRESHOLDS['TEMP_RAD_DAY_GHI_MIN']:.0f} W/m2) temp_c biased {med_day_bias:+.2f} C across "
            f"{len(aligned)} peers while nighttime (GHI=0) residual stayed {med_night_delta:+.2f} C "
            f"(nighttime readings remain unbiased){maint_str}."
        ),
    )]


def check_rain_gauge(
    sid: str,
    clean_df: pd.DataFrame,
    peer_ids: List[str],
    clean_dfs: Dict[str, pd.DataFrame],
    interval_min: int,
    maint_notes: List[MaintenanceNote],
) -> List[Flag]:
    if clean_df.empty or "rain_mm" not in clean_df.columns:
        return []
    flags: List[Flag] = []
    rain = clean_df["rain_mm"]

    # 1. Detect implausible dump spikes (large rain at low RH while peers are dry)
    dump_mask = rain >= THRESHOLDS["RAIN_DUMP_10MIN_MM"]
    dump_windows: List[Tuple[pd.Timestamp, pd.Timestamp, float]] = []
    if dump_mask.any():
        groups = dump_mask.ne(dump_mask.shift()).cumsum()
        for _, grp in clean_df[dump_mask].groupby(groups[dump_mask]):
            s_ts, e_ts = grp.index[0], grp.index[-1]
            total_dump = float(grp["rain_mm"].sum())
            rh_med = float(grp["rh_pct"].median()) if "rh_pct" in grp.columns and grp["rh_pct"].notna().any() else 100.0
            peer_totals = [
                float(clean_dfs[p].loc[s_ts - pd.Timedelta(hours=1) : e_ts + pd.Timedelta(hours=1), "rain_mm"].sum())
                for p in peer_ids[:3]
                if "rain_mm" in clean_dfs[p].columns
            ]
            if rh_med < THRESHOLDS["RAIN_DUMP_MAX_RH_PCT"] and peer_totals and max(peer_totals) <= THRESHOLDS["RAIN_DUMP_PEER_MAX_MM"]:
                dump_windows.append((s_ts, e_ts, total_dump))

    # 2. Detect multi-day zero-rain blockage preceding a dump or while >=2 peers record >=10 mm
    dry_mask = rain == 0.0
    dry_groups = dry_mask.ne(dry_mask.shift()).cumsum()
    min_dry_rows = max(6, int(round(THRESHOLDS["RAIN_BLOCKAGE_MIN_HRS"] * 60.0 / interval_min)))
    used_dumps = set()

    for _, grp in clean_df[dry_mask].groupby(dry_groups[dry_mask]):
        if len(grp) < min_dry_rows:
            continue
        s_ts, e_ts = grp.index[0], grp.index[-1]
        peer_sums = [
            float(clean_dfs[p].loc[s_ts:e_ts, "rain_mm"].sum())
            for p in peer_ids[:4]
            if "rain_mm" in clean_dfs[p].columns
        ]
        wet_peers = [x for x in peer_sums if x >= THRESHOLDS["RAIN_BLOCKAGE_PEER_MIN_MM"]]

        linked_dump = None
        for idx, (ds, de, dval) in enumerate(dump_windows):
            if pd.Timedelta(0) <= (ds - e_ts) <= pd.Timedelta(hours=24):
                linked_dump = (idx, ds, de, dval)
                break

        if len(wet_peers) >= 2 or linked_dump is not None:
            eff_start = s_ts
            if peer_ids:
                peer_rain_df = pd.DataFrame({
                    p: clean_dfs[p].loc[s_ts:e_ts, "rain_mm"]
                    for p in peer_ids[:4]
                    if "rain_mm" in clean_dfs[p].columns
                })
                if not peer_rain_df.empty:
                    # Start blockage at first day/interval where >=2 peers record >0.2 mm or daily sum >=1.0 mm
                    daily_p = peer_rain_df.resample("D").sum()
                    wet_days = daily_p.index[(daily_p >= 1.0).sum(axis=1) >= min(2, daily_p.shape[1])]
                    if len(wet_days) > 0:
                        first_day = wet_days[0]
                        day_slice = peer_rain_df.loc[first_day : first_day + pd.Timedelta(days=1)]
                        wet_times = day_slice.index[day_slice.sum(axis=1) > 0]
                        if len(wet_times) > 0:
                            eff_start = wet_times[0]

            eff_end = linked_dump[2] if linked_dump is not None else e_ts
            if linked_dump is not None:
                used_dumps.add(linked_dump[0])

            m_note = find_corroborating_note(maint_notes, sid, eff_end, ["rain", "funnel", "leaves", "nest", "clean", "block"])
            maint_str = f"; corroborated by maintenance ({m_note.date.strftime('%Y-%m-%d')})" if m_note else ""
            dump_str = f" followed by {linked_dump[3]:.1f} mm dry-air dump" if linked_dump else ""
            if wet_peers:
                peer_msg = f"{len(wet_peers)} peers recorded {min(wet_peers):.1f}-{max(wet_peers):.1f} mm"
            else:
                peer_msg = f"0 peers recorded >={THRESHOLDS['RAIN_BLOCKAGE_PEER_MIN_MM']:.0f} mm"

            flags.append(Flag(
                station_id=sid,
                channel="rain_mm",
                start_utc=fmt_ts(eff_start),
                end_utc=fmt_ts(eff_end),
                issue="rain gauge blockage and dump" if linked_dump else "rain gauge blockage",
                action="exclude",
                note=f"Recorded 0.0 mm while {peer_msg}{dump_str}{maint_str}.",
            ))

    for idx, (ds, de, dval) in enumerate(dump_windows):
        if idx not in used_dumps:
            flags.append(Flag(
                station_id=sid,
                channel="rain_mm",
                start_utc=fmt_ts(ds),
                end_utc=fmt_ts(de),
                issue="implausible rain dump",
                action="exclude",
                note=f"Recorded {dval:.1f} mm burst at low RH while peers recorded <= {THRESHOLDS['RAIN_DUMP_PEER_MAX_MM']:.1f} mm.",
            ))

    # 3. Legitimate steady tipping pattern (duration-based >= 2 h AND >= 6 samples, corroborated by peers -> keep)
    min_tip_rows = max(6, int(round(THRESHOLDS["RAIN_STEADY_TIP_MIN_HOURS"] * 60.0 / interval_min)))
    tip_mask = rain == 0.2
    ts_gap = clean_df.index.to_series().diff() > pd.Timedelta(minutes=interval_min * 1.5)
    tip_groups = (tip_mask.ne(tip_mask.shift()) | ts_gap).cumsum()
    for _, grp in clean_df[tip_mask].groupby(tip_groups[tip_mask]):
        if len(grp) >= min_tip_rows:
            s_ts, e_ts = grp.index[0], grp.index[-1]
            peer_totals = [
                float(clean_dfs[p].loc[s_ts - pd.Timedelta(hours=2) : e_ts + pd.Timedelta(hours=2), "rain_mm"].sum())
                for p in peer_ids[:4]
                if "rain_mm" in clean_dfs[p].columns
            ]
            wet_peers = [x for x in peer_totals if x > 0.5]
            if len(wet_peers) >= min(2, len(peer_ids)):
                flags.append(Flag(
                    station_id=sid,
                    channel="rain_mm",
                    start_utc=fmt_ts(s_ts),
                    end_utc=fmt_ts(e_ts),
                    issue="steady light rain",
                    action="keep",
                    note=(
                        f"{len(grp)} consecutive 0.2 mm tips ({len(grp)*0.2:.1f} mm total); "
                        f"corroborated by {len(wet_peers)} peers recording {min(wet_peers):.1f}-{max(wet_peers):.1f} mm."
                    ),
                ))

    return flags


# ---------------------------------------------------------------------------
# Pipeline entry point
# ---------------------------------------------------------------------------
def run_checker(pack_dir: Path) -> List[Flag]:
    stations_path = pack_dir / "stations.csv"
    if not stations_path.exists():
        raise FileNotFoundError(f"stations.csv not found in {pack_dir}")

    stations = pd.read_csv(stations_path)
    maint_notes = parse_maintenance_log(pack_dir)
    all_flags: List[Flag] = []
    clean_dfs: Dict[str, pd.DataFrame] = {}

    # Pass 1: GPS analysis + raw sequence integrity + clock correction
    raw_cleaned: Dict[str, pd.DataFrame] = {}
    for _, srow in stations.iterrows():
        sid = str(srow["station_id"])
        interval_min = int(srow.get("logger_interval_min", 10))
        csv_path = pack_dir / "data" / f"{sid}.csv"
        nmea_path = pack_dir / "gps" / f"{sid}.nmea"
        if not csv_path.exists():
            continue

        raw_df = pd.read_csv(csv_path)
        gps_df, pos_err_m = analyze_gps_file(nmea_path, srow)

        if pos_err_m is not None and pos_err_m > THRESHOLDS["GPS_POS_DISCREPANCY_M"] and not raw_df.empty:
            med_lat = float(gps_df["lat"].median()) if not gps_df.empty else float("nan")
            med_lon = float(gps_df["lon"].median()) if not gps_df.empty else float("nan")
            ts_parsed = pd.to_datetime(raw_df["timestamp_utc"], errors="coerce").dropna()
            if not ts_parsed.empty:
                all_flags.append(Flag(
                    station_id=sid,
                    channel="metadata",
                    start_utc=fmt_ts(ts_parsed.min()),
                    end_utc=fmt_ts(ts_parsed.max()),
                    issue="unresolved GPS coordinate discrepancy",
                    action="keep",
                    note=(
                        f"GPS median ({med_lat:.4f}, {med_lon:.4f}) differs from stations.csv "
                        f"({srow['lat']:.4f}, {srow['lon']:.4f}) by {pos_err_m/1000.0:.1f} km; "
                        f"requires independent site verification; weather measurements unaffected."
                    ),
                ))

        seq_df, seq_flags = inspect_raw_sequence_and_clock(
            sid, raw_df, interval_min, gps_df, srow, maint_notes
        )
        raw_cleaned[sid] = seq_df
        all_flags.extend(seq_flags)

    # Pass 2: Physical bounds & flatlines (mask bad points before peer comparisons)
    for _, srow in stations.iterrows():
        sid = str(srow["station_id"])
        if sid not in raw_cleaned:
            continue
        interval_min = int(srow.get("logger_interval_min", 10))
        peers = {k: v for k, v in raw_cleaned.items() if k != sid and not v.empty}
        cdf, phys_flags = check_physical_bounds_and_flatlines(sid, raw_cleaned[sid], peers, interval_min)
        clean_dfs[sid] = cdf
        all_flags.extend(phys_flags)

    # Pass 3: Spatial peer comparisons (pressure steps, wind scaling, radiation bias, rain blockage)
    for _, srow in stations.iterrows():
        sid = str(srow["station_id"])
        if sid not in clean_dfs or clean_dfs[sid].empty:
            continue
        interval_min = int(srow.get("logger_interval_min", 10))
        peer_ids = select_peers(sid, stations, clean_dfs)
        cdf = clean_dfs[sid]

        all_flags.extend(check_pressure_steps(sid, cdf, peer_ids, clean_dfs, interval_min, maint_notes))
        all_flags.extend(check_wind_scaling(sid, cdf, peer_ids, clean_dfs, interval_min, maint_notes))
        all_flags.extend(check_temp_radiation_bias(sid, cdf, peer_ids, clean_dfs, interval_min, maint_notes))
        all_flags.extend(check_rain_gauge(sid, cdf, peer_ids, clean_dfs, interval_min, maint_notes))

    # Deterministic sort
    all_flags.sort(key=lambda f: (f.station_id, f.start_utc, f.end_utc, f.channel, f.issue))
    return all_flags


def write_flags_csv(flags: List[Flag], output_path: Path) -> None:
    with output_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["station_id", "channel", "start_utc", "end_utc", "issue", "action", "note"])
        for fl in flags:
            writer.writerow([fl.station_id, fl.channel, fl.start_utc, fl.end_utc, fl.issue, fl.action, fl.note])


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python checker.py /path/to/data-pack", file=sys.stderr)
        return 1
    pack_dir = Path(sys.argv[1]).resolve()
    if not pack_dir.is_dir():
        print(f"Error: data pack directory not found: {pack_dir}", file=sys.stderr)
        return 1

    flags = run_checker(pack_dir)
    out_path = Path.cwd() / "flags.csv"
    write_flags_csv(flags, out_path)
    print(f"Wrote {len(flags)} flags to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
