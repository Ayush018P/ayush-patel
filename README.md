Full Name: Ayush Patel  
Email: ayushnjp@gmail.com  
Video: https://drive.google.com/file/d/1X0-IrB_xBaalUQDhRHC7P_hGfBE7KglV/view?usp=sharing  
Run: python checker.py /path/to/data-pack

# RIDGELINE — Weather Data Integrity & Reliability Engine

RIDGELINE is an offline, evidence-driven data quality checker designed for multi-station environmental monitoring networks.

The objective is to distinguish genuine weather events from sensor failures, calibration inconsistencies and data collection errors. Rather than discarding every unusual observation, the system evaluates whether measurements can be recovered, should be excluded or can be retained with supporting evidence.

Developed for the Aeron Systems AI Research Engineer Intern assignment.

## 1. Getting Started

### Requirements

- Python 3.10+
- NumPy
- Pandas

### Installation

```bash
pip install -r requirements.txt
```

### Execution

```bash
python checker.py /path/to/data-pack
```

If the data pack is located in the current working directory:

```bash
python checker.py .
```

The checker generates `flags.csv` in the current working directory. All analytical operations run locally without external APIs or internet connectivity.

## 2. Input and Output

The checker accepts a data pack containing:

- `stations.csv` — station metadata and logging intervals.
- `data/*.csv` — weather observations.
- `gps/*.nmea` — raw GPS sentences.
- `maintenance_log.md` — optional maintenance records.

The generated `flags.csv` follows the required schema:

```text
station_id,channel,start_utc,end_utc,issue,action,note
```

Each finding is classified into one of three actions:

| Action | Interpretation |
|---|---|
| `correct` | Recoverable error with an evidence-supported correction. |
| `exclude` | Unreliable or missing observations that cannot be confidently recovered. |
| `keep` | Unusual but supported observations, or metadata issues that do not independently justify excluding weather measurements. |

The checker preserves the original data and provides correction instructions rather than overwriting the source observations.

## 3. Analytical Methodology

### GPS and Timestamp Integrity

Parses GPRMC and GPGGA sentences, validates NMEA checksums and coordinate fields, and compares logger timestamps against GPS-derived UTC.

Persistent clock offsets are evaluated in original file order. Proposed corrections that introduce timestamp collisions are rejected. Solar elevation and nighttime irradiance provide additional consistency checks.

Clock overlaps are addressed before duplicate and replay detection to reduce the risk of removing legitimate observations.

### Physical Validity and Sensor Persistence

Identifies physically implausible measurements, humidity saturation, isolated temperature spikes and persistent sensor flatlines.

Duration-based thresholds account for different logging intervals. Missing observation gaps interrupt persistence checks, while expected overnight zero irradiance, dry rainfall measurements and brief calm wind are not automatically treated as faults.

### Cross-Station Validation

Uses leave-one-station-out comparisons with geographically and elevation-compatible reference stations.

Robust median and median absolute deviation (MAD) statistics support the identification of persistent pressure offsets, wind scaling inconsistencies and temperature exposure bias.

Rainfall comparisons help distinguish blocked rain gauges and abnormal discharge events from genuine sustained rainfall.

### Maintenance Corroboration

Maintenance records provide additional context for detected changes, including battery replacements, pressure board replacements and anemometer changes.

Station identifiers, observation dates and correction values are not intended to be hardcoded into the detection logic.

## 4. Findings from the Provided Dataset

The checker identified 16 findings across eight stations over 42 days.

| Classification | Findings |
|---|---:|
| Correct | 4 |
| Exclude | 9 |
| Keep | 3 |
| Total | 16 |

### Key Findings

| Station | Finding | Recommended action |
|---|---|---|
| S01 | No significant faults detected | Use observations as recorded |
| S02 | Pressure calibration offset | Apply −6.70 hPa adjustment |
| S03 | Temperature spikes and flatline | Exclude affected temperature readings |
| S04 | Temperature exposure bias and rain gauge blockage | Exclude unreliable measurements |
| S05 | Humidity saturation and GPS coordinate discrepancy | Exclude affected humidity readings; verify location metadata |
| S06 | Six-hour logger clock offset | Correct affected timestamps |
| S07 | Anemometer scaling inconsistency | Apply estimated ×3.71 correction |
| S08 | Missing observations and replayed records | Document outage and remove duplicate copies |

### Priority Field Intervention

S06 is recommended for the technician visit because its clock discrepancy affects all seven measurement channels.

Correcting the affected timestamps by six hours reduced unexpected nighttime irradiance observations from 651 to 1, with no reported timestamp collisions.

S07 remains the second priority because its estimated wind correction requires independent calibration verification.

Detailed incident boundaries, evidence and correction instructions are available in `flags.csv`.

## 5. Network Health Report

The report translates analytical findings into practical decisions for a non-technical network coordinator.

- `report.html` — interactive station explorer, incident timeline, diagnostic evidence and maintenance recommendations.
- `Report.pdf` — two-page printable network health briefing.

Open `report.html` directly in a browser. No web server or external dependencies are required.

## 6. Reproducible Validation

Run the validation suite using:

```bash
python validate_checker.py
```

The suite generates temporary synthetic datasets and does not require access to the confidential assignment data pack.

### Reported Results

| Validation | Result |
|---|---|
| Injected faults detected | 8/8 |
| Edge-case regression test groups passed | 7/7 |
| Clean 10-minute dataset | 0 false-positive flags |
| Clean 30-minute dataset | 0 false-positive flags |
| Execution from a separate working directory | Passed |

Fault-injection experiments cover missing observations, replayed records, pressure offsets, wind scaling errors, humidity saturation, temperature spikes, sensor flatlines and clock discrepancies.

Additional regression tests cover timestamp collisions, communication gaps, forward clock shifts and recovery, insufficient peer data, invalid NMEA fields and malformed measurements.

These results demonstrate performance on the tested scenarios and should not be interpreted as a guarantee of accuracy on every unseen dataset.

## 7. Assumptions and Correction Conventions

- Reference stations are assumed to share broadly comparable regional weather conditions.
- Expected observation frequency is obtained from `logger_interval_min` in the station metadata.
- Clock corrections apply to the affected original file-order segment rather than every observation sharing the same raw timestamp range.
- Pressure and wind adjustments restore historical relative consistency; they do not establish absolute instrument calibration.
- Replayed observations are removed while retaining one valid original copy.
- Original measurements remain unchanged.

## 8. Limitations and Future Work

The current checker is designed around interpretable, evidence-supported detection rather than unrestricted automated correction.

Known limitations include:

- Persistent change-point analysis primarily identifies the strongest shift per measurement channel. Multiple successive calibration changes would require recursive segmentation.
- Temperature exposure bias is not numerically corrected because its magnitude depends on irradiance, wind and sensor shielding.
- The S07 wind correction remains provisional. Peer estimates range from ×3.51 to ×3.93, without an independently calibrated reference instrument.
- Spatial comparisons may be less reliable where stations experience substantially different local conditions.

An unattended deployment across a substantially larger network would benefit from incremental processing, reference-station reliability monitoring and incident prioritisation. These extensions were not implemented within the assignment scope.

## 9. Repository Structure

```text
ayush-patel/
├── checker.py
├── validate_checker.py
├── flags.csv
├── report.html
├── Report.pdf
├── DECISIONS.md
├── README.md
├── requirements.txt
├── .gitignore
└── ai_logs/
```

`DECISIONS.md` documents research decisions, scientific uncertainty, implementation mistakes, scalability considerations and the solar-noon calculation.

The `ai_logs/` directory documents the AI-assisted development process.

The original assignment data pack is intentionally excluded from this repository.

## 10. Author

Ayush Patel

AI Research Engineer Intern — Assignment Submission

GitHub: https://github.com/Ayush018P
