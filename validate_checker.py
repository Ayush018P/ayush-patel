"""
Phase Three / Final Regression: Controlled fault-injection, negative-control,
and edge-case validation suite for checker.py.
Runs outside the repository using temporary synthetic data packs.
"""
import subprocess
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd

REPO_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_DIR))
import checker


def nmea_with_checksum(body: str) -> str:
    chk = 0
    for ch in body:
        chk ^= ord(ch)
    return f"${body}*{chk:02X}"


def make_rmc(gt, lat, lon, status="A", lat_hemi=None, lon_hemi=None):
    lat_deg = int(abs(lat))
    lat_min = (abs(lat) - lat_deg) * 60.0
    lon_deg = int(abs(lon))
    lon_min = (abs(lon) - lon_deg) * 60.0
    hl = lat_hemi or ("N" if lat >= 0 else "S")
    ho = lon_hemi or ("W" if lon < 0 else "E")
    body = (
        f"GPRMC,{gt.strftime('%H%M%S')}.00,{status},"
        f"{lat_deg:02d}{lat_min:07.4f},{hl},"
        f"{lon_deg:03d}{lon_min:07.4f},{ho},"
        f"0.0,0.0,{gt.strftime('%d%m%y')},,,A"
    )
    return nmea_with_checksum(body)


def generate_synthetic_pack(root: Path, inject_faults: bool = True, interval_min: int = 10, n_stations: int = 5) -> dict:
    rng = np.random.default_rng(42)
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "gps").mkdir(parents=True, exist_ok=True)

    all_stations = [
        ("ST_A", "Alpha Peak", 40.10, -105.20, 1600, "2024-01-01", interval_min),
        ("ST_B", "Bravo Mesa", 40.22, -105.12, 1550, "2024-01-01", interval_min),
        ("ST_C", "Charlie Valley", 40.30, -105.05, 1500, "2024-01-01", interval_min),
        ("ST_D", "Delta Farm", 40.05, -104.95, 1480, "2024-01-01", interval_min),
        ("ST_E", "Echo Ridge", 39.95, -105.10, 1700, "2024-01-01", interval_min),
    ][:n_stations]
    pd.DataFrame(
        all_stations,
        columns=["station_id", "name", "lat", "lon", "elevation_m", "installed", "logger_interval_min"],
    ).to_csv(root / "stations.csv", index=False)

    start = pd.Timestamp("2026-06-01 00:00")
    per_day = 1440 // interval_min
    n_rows = 42 * per_day
    ts_grid = [start + pd.Timedelta(minutes=interval_min * i) for i in range(n_rows)]

    t_idx = np.arange(n_rows)
    base_pressure = 840.0 + 10.0 * np.sin(2 * np.pi * t_idx / (7 * per_day)) - 15.0 * np.exp(-((t_idx - 2500 * 10 // interval_min) / (180 * 10 // interval_min)) ** 2)
    hour_frac = np.array([t.hour + t.minute / 60.0 for t in ts_grid])
    ghi_base = np.maximum(0.0, 950.0 * np.cos((hour_frac - 19.0) * np.pi / 13.0))
    ghi_base[(hour_frac >= 1.5) & (hour_frac <= 12.5)] = 0.0

    temp_base = 14.0 + 8.0 * np.sin((hour_frac - 14.0) * np.pi / 12.0) + 3.0 * np.sin(2 * np.pi * t_idx / (10 * per_day))
    wind_base = np.maximum(0.0, 10.0 + 6.0 * np.sin(2 * np.pi * t_idx / (3 * per_day)) + rng.normal(0, 1.5, n_rows))
    # Negative controls: prolonged calm wind (3 h) & genuine 100% RH storm (4 h)
    calm_s, calm_e = 10 * per_day, 10 * per_day + int(3 * 60 / interval_min)
    storm_s, storm_e = 12 * per_day, 12 * per_day + int(4 * 60 / interval_min)
    wind_base[calm_s:calm_e] = 0.0

    rh_base = np.clip(50.0 - 20.0 * np.sin((hour_frac - 14.0) * np.pi / 12.0) + rng.normal(0, 3.0, n_rows), 10.0, 95.0)
    rh_base[storm_s:storm_e] = 100.0
    rain_base = np.zeros(n_rows)
    rain_base[storm_s:storm_e] = 0.4

    for idx_s, (sid, _, lat, lon, elev, _, _) in enumerate(all_stations):
        df = pd.DataFrame({
            "timestamp_utc": [t.strftime("%Y-%m-%d %H:%M") for t in ts_grid],
            "temp_c": np.round(temp_base - 0.0065 * (elev - 1500) + rng.normal(0, 0.3, n_rows), 1),
            "rh_pct": np.round(np.clip(rh_base + rng.normal(0, 1.5, n_rows), 5, 100), 1),
            "pressure_hpa": np.round(base_pressure - (elev - 1500) * 0.095 + rng.normal(0, 0.25, n_rows), 1),
            "wind_kmh": np.round(np.maximum(0, wind_base * (1.0 + 0.05 * idx_s) + rng.normal(0, 0.6, n_rows)), 1),
            "wind_dir_deg": rng.integers(0, 360, size=n_rows),
            "rain_mm": rain_base.copy(),
            "ghi_wm2": np.round(np.maximum(0, ghi_base + rng.normal(0, 8, n_rows)) * (ghi_base > 0), 0).astype(int),
        })
        df.loc[calm_s : calm_e - 1, "wind_kmh"] = 0.0

        gps_lines = []
        gps_step = max(1, 60 // interval_min)
        for i in range(0, n_rows, gps_step):
            lt = ts_grid[i]
            gt = lt - timedelta(seconds=1)
            if inject_faults and sid == "ST_E" and i >= 15 * per_day:
                lt_file = lt - timedelta(minutes=180)
            else:
                lt_file = lt
            sent = make_rmc(gt, lat, lon)
            if sid == "ST_A" and i in (10 * gps_step, 20 * gps_step):
                sent = sent[:-2] + "FF"
            gps_lines.append(f"{lt_file.strftime('%Y-%m-%d %H:%M:%S')},{sent}")

        if inject_faults:
            if sid == "ST_B":
                df.loc[18 * per_day :, "pressure_hpa"] = np.round(df.loc[18 * per_day :, "pressure_hpa"] + 8.5, 1)
            elif sid == "ST_D":
                df.loc[22 * per_day :, "wind_kmh"] = np.round(df.loc[22 * per_day :, "wind_kmh"] * 0.35, 1)
            elif sid == "ST_C":
                df.loc[13 * per_day : 15 * per_day - 1, "rh_pct"] = 103.0
                df.loc[20 * per_day : 21 * per_day + int(12 * 60 / interval_min) - 1, "temp_c"] = 12.3
                df.loc[4 * per_day, "temp_c"] = -40.0
            elif sid == "ST_E":
                shifted_ts = pd.to_datetime(df.loc[15 * per_day :, "timestamp_utc"]) - pd.Timedelta(minutes=180)
                df.loc[15 * per_day :, "timestamp_utc"] = shifted_ts.dt.strftime("%Y-%m-%d %H:%M")
            elif sid == "ST_A":
                replay_block = df.iloc[35 * per_day : 36 * per_day].copy()
                drop_end = 6 * per_day + int(30 * 60 / interval_min)
                df = df.drop(index=range(6 * per_day, drop_end)).reset_index(drop=True)
                df = pd.concat([df, replay_block], ignore_index=True)

        df.to_csv(root / "data" / f"{sid}.csv", index=False)
        (root / "gps" / f"{sid}.nmea").write_text("\n".join(gps_lines) + "\n", encoding="utf-8")


def run_edge_case_tests(tmp_path: Path):
    print("\n--- EDGE-CASE REGRESSION TESTS ---")

    # 1. Single-station pack (no reference stations) + rain dump with 0 wet peers + malformed NMEA + non-numeric values
    ec1 = tmp_path / "ec_single_station"
    generate_synthetic_pack(ec1, inject_faults=False, n_stations=1)
    df1 = pd.read_csv(ec1 / "data" / "ST_A.csv", dtype=str)
    # Rain dump with 0 wet peers
    df1.loc[3000, "rain_mm"] = "12.0"
    df1.loc[3000, "rh_pct"] = "30.0"
    # Non-numeric measurement
    df1.loc[100, "temp_c"] = "BAD_VAL"
    df1.to_csv(ec1 / "data" / "ST_A.csv", index=False)
    # Invalid NMEA hemisphere & minutes >= 60
    with (ec1 / "gps" / "ST_A.nmea").open("a", encoding="utf-8") as f:
        f.write("2026-06-05 00:00:00," + make_rmc(pd.Timestamp("2026-06-05 00:00:00"), 40.1, -105.2, lat_hemi="X") + "\n")
    flags_ec1 = checker.run_checker(ec1)
    assert any(f.issue == "non-numeric measurement" for f in flags_ec1), "Failed non-numeric detection"
    assert checker.parse_nmea_coord("4065.0000", "N", False) is None, "Failed NMEA minute >= 60 check"
    assert checker.parse_nmea_coord("4010.0000", "Z", False) is None, "Failed NMEA hemisphere check"
    print("  [PASS] Single station (0 peers), rain dump w/ 0 wet peers, non-numeric, invalid NMEA")

    # 2. Constant readings separated by a communication outage (must NOT merge across gap)
    ec2 = tmp_path / "ec_gap_flatline"
    generate_synthetic_pack(ec2, inject_faults=False, n_stations=3)
    df2 = pd.read_csv(ec2 / "data" / "ST_A.csv")
    # 1 hour constant (6 rows), then 4-hour gap, then 1 hour same constant (6 rows) -> neither side is >=2h!
    df2.loc[500:505, "temp_c"] = 9.9
    df2.loc[530:535, "temp_c"] = 9.9
    df2 = df2.drop(index=range(506, 530)).reset_index(drop=True)
    df2.to_csv(ec2 / "data" / "ST_A.csv", index=False)
    flags_ec2 = checker.run_checker(ec2)
    assert not any(f.issue == "sensor flatline" for f in flags_ec2), "Merged flatline across gap!"
    assert any(f.issue == "missing observations" for f in flags_ec2), "Missed gap!"
    print("  [PASS] Constant readings separated by outage not falsely merged into flatline")

    # 3. Identical rounded measurements during genuine clock reset (-180 min) -> must NOT drop overlap as duplicates!
    ec3 = tmp_path / "ec_clock_identical_overlap"
    generate_synthetic_pack(ec3, inject_faults=False, n_stations=2)
    df3 = pd.read_csv(ec3 / "data" / "ST_B.csv")
    # Force identical rounded values for 3 hours before and after reset at row 2000
    for c in ["temp_c", "rh_pct", "pressure_hpa", "wind_kmh", "wind_dir_deg", "rain_mm", "ghi_wm2"]:
        df3.loc[1982:2017, c] = df3.loc[1982, c]
    shifted = pd.to_datetime(df3.loc[2000:, "timestamp_utc"]) - pd.Timedelta(minutes=180)
    df3.loc[2000:, "timestamp_utc"] = shifted.dt.strftime("%Y-%m-%d %H:%M")
    df3.to_csv(ec3 / "data" / "ST_B.csv", index=False)
    # Update GPS for ST_B
    gps_lines = []
    start = pd.Timestamp("2026-06-01 00:00")
    for i in range(0, len(df3), 6):
        true_t = start + pd.Timedelta(minutes=10 * i)
        lt = true_t - pd.Timedelta(minutes=180) if i >= 2000 else true_t
        gps_lines.append(f"{lt.strftime('%Y-%m-%d %H:%M:%S')},{make_rmc(true_t - timedelta(seconds=1), 40.22, -105.12)}")
    (ec3 / "gps" / "ST_B.nmea").write_text("\n".join(gps_lines) + "\n", encoding="utf-8")
    flags_ec3 = checker.run_checker(ec3)
    assert any(f.station_id == "ST_B" and f.issue == "clock offset" and f.action == "correct" for f in flags_ec3), "Clock reset with identical values failed!"
    assert not any(f.station_id == "ST_B" and f.issue in ("exact duplicate record", "replayed data block") for f in flags_ec3), "Falsely dropped clock-overlap rows as duplicates!"
    print("  [PASS] Identical rounded measurements during clock reset preserved & clock corrected")

    # 4. Forward clock shift (+120 min) and recovery back to correct time
    ec4 = tmp_path / "ec_forward_recovery"
    generate_synthetic_pack(ec4, inject_faults=False, n_stations=2)
    df4 = pd.read_csv(ec4 / "data" / "ST_B.csv")
    shifted4 = pd.to_datetime(df4.loc[1500:2500, "timestamp_utc"]) + pd.Timedelta(minutes=120)
    df4.loc[1500:2500, "timestamp_utc"] = shifted4.dt.strftime("%Y-%m-%d %H:%M")
    df4.to_csv(ec4 / "data" / "ST_B.csv", index=False)
    gps_lines4 = []
    for i in range(0, len(df4), 6):
        true_t = start + pd.Timedelta(minutes=10 * i)
        lt = true_t + pd.Timedelta(minutes=120) if 1500 <= i <= 2500 else true_t
        gps_lines4.append(f"{lt.strftime('%Y-%m-%d %H:%M:%S')},{make_rmc(true_t - timedelta(seconds=1), 40.22, -105.12)}")
    (ec4 / "gps" / "ST_B.nmea").write_text("\n".join(gps_lines4) + "\n", encoding="utf-8")
    flags_ec4 = checker.run_checker(ec4)
    assert any(f.station_id == "ST_B" and f.issue == "clock offset" and "-120 min" in f.note for f in flags_ec4), f"Forward shift + recovery failed: {flags_ec4}"
    print("  [PASS] Forward clock shift (+120 min) & recovery detected cleanly")

    # 5. Timestamp correction introducing collisions -> must be REJECTED
    ec5 = tmp_path / "ec_collision_reject"
    generate_synthetic_pack(ec5, inject_faults=False, n_stations=2)
    # GPS says -180 min offset for rows 2000..2500 while weather timestamps are unshifted -> shifting +180 min collides with row 2501+!
    gps_lines5 = []
    for i in range(0, 42 * 144, 6):
        true_t = start + pd.Timedelta(minutes=10 * i)
        lt = true_t - pd.Timedelta(minutes=180) if 2000 <= i <= 2500 else true_t
        gps_lines5.append(f"{lt.strftime('%Y-%m-%d %H:%M:%S')},{make_rmc(true_t - timedelta(seconds=1), 40.22, -105.12)}")
    (ec5 / "gps" / "ST_B.nmea").write_text("\n".join(gps_lines5) + "\n", encoding="utf-8")
    flags_ec5 = checker.run_checker(ec5)
    assert any(f.station_id == "ST_B" and f.issue == "ambiguous clock offset" and f.action == "exclude" for f in flags_ec5), "Failed to reject colliding clock correction!"
    print("  [PASS] Timestamp correction introducing collisions rejected")

    # 6. Different sampling interval (30-min cadence) -> negative control = 0 flags
    ec6 = tmp_path / "ec_30min"
    generate_synthetic_pack(ec6, inject_faults=False, interval_min=30, n_stations=3)
    flags_ec6 = checker.run_checker(ec6)
    assert len(flags_ec6) == 0, f"30-min negative control had FPs: {flags_ec6}"
    print("  [PASS] 30-min sampling interval negative control: 0 false positives")

    # 7. CLI invocation from a separate working directory
    cli_cwd = tmp_path / "cli_run_dir"
    cli_cwd.mkdir()
    subprocess.run([sys.executable, str(REPO_DIR / "checker.py"), str(ec6)], cwd=str(cli_cwd), check=True)
    assert (cli_cwd / "flags.csv").exists(), "flags.csv not created in separate working directory!"
    print("  [PASS] CLI execution from separate working directory writes flags.csv")


def main():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)

        neg_dir = tmp_path / "neg_pack"
        generate_synthetic_pack(neg_dir, inject_faults=False)
        neg_flags = checker.run_checker(neg_dir)
        print(f"NEGATIVE CONTROL (10-min, 5 stations): {len(neg_flags)} flags emitted (expected 0)")
        assert len(neg_flags) == 0, f"Unexpected FP: {neg_flags}"

        pos_dir = tmp_path / "pos_pack"
        generate_synthetic_pack(pos_dir, inject_faults=True)
        pos_flags = checker.run_checker(pos_dir)
        print(f"FAULT INJECTION: {len(pos_flags)}/8 faults detected")
        for f in pos_flags:
            print(f"  {f.station_id:5s} | {f.channel:12s} | {f.start_utc} -> {f.end_utc} | {f.action:7s} | {f.issue}")
        assert len(pos_flags) == 8, f"Expected 8 flags, got {len(pos_flags)}"

        run_edge_case_tests(tmp_path)
        print("\nALL REGRESSION & EDGE-CASE TESTS PASSED.")


if __name__ == "__main__":
    main()
