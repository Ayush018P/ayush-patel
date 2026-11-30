# RIDGELINE — Research Decisions

## 01. The Technician Visit

I would prioritise S06 (South Hills Fire Station) because its fault affects the timing of all seven measurement channels, not just one sensor. Following the battery replacement on 24 March, the GPS logs indicated a consistent six-hour offset from UTC. Correcting the affected records in file order reduced unexpected nighttime irradiance readings from 651 to 1, with no timestamp collisions.

I would spend the first 10 minutes comparing the logger clock with a trusted UTC reference, 15 minutes correcting its configuration, 20 minutes verifying new weather records and any available GPS messages, and the final 15 minutes documenting the settings and arranging a follow-up check.

S07 is my second choice. Its fault affects wind speed alone, and a provisional correction is available. Addressing S06 protects the timing of every measurement collected going forward.

## 02. My Least Certain Call

I am least certain about the estimated wind speed correction of ×3.71 at S07. The change following the anemometer replacement and correction estimates ranging from ×3.51 to ×3.93 across five neighbouring stations support a scaling error. However, local terrain, obstacles and sensor exposure could also influence those comparisons.

A side-by-side calibration against a reference anemometer across a range of wind speeds would help resolve this uncertainty. Until then, I would treat the corrected measurements as provisional rather than independently calibrated readings.

## 03. Where the AI Was Wrong

The original clock correction included `collisions = int(df_test.duplicated(subset=["ts"]).sum())`, but the result was not used to reject unsafe corrections. An AI-assisted review exposed this through a synthetic test: shifting timestamps could create collisions and cause valid records to be discarded.

The rainfall check also used `min(wet_peers)` without handling an empty list, causing a runtime failure. Both issues were subsequently addressed and covered by regression tests. These cases highlighted the importance of validating the consequences of a correction, not just the detection itself.

## 04. Scaling to 500 Stations

I would move to incremental processing, maintain precomputed peer groups and assess reference-station reliability before using their observations for comparison. I would retain physical validity, clock integrity and persistent fault checks, but replace repetitive observation-level alerts with consolidated incidents ranked by their impact on usable data.

I would automate verified duplicate removal but require human approval for uncertain calibration factors, conflicting location metadata and ambiguous clock corrections. Raw observations would remain immutable, with every correction recorded and reversible. Where evidence is insufficient, the system should report uncertainty rather than force a decision.

## 05. Solar Noon by Hand — S04, 20 March 2025

**Station:** S04 — Foothills Community Garden  
**Longitude:** −105.1460° (west of the Prime Meridian), from `stations.csv`.

**Assumption:** The Equation of Time is initially ignored to obtain a geometric estimate of mean solar noon.

**Step 1 — Longitude-to-time conversion and mean solar noon (UTC)**

Using the mean solar rotation rate of 15° per hour:

```math
\begin{aligned}
\Delta t &= \frac{-105.1460^\circ}{15^\circ/\text{hour}} \approx -7.0097\ \text{hours} \\
T_{\text{mean}} &= 12 - (-7.0097) = 19.0097\ \text{hours} \\
0.0097\ \text{hours} \times 60 &\approx 0.58\ \text{minutes}\quad (35\ \text{seconds})
\end{aligned}
```

Mean solar noon: **19:00:35 UTC (approximately 19:01 UTC).**

**Step 2 — Equation of Time adjustment**

On 20 March 2025 (day 79), the approximate Equation of Time is −8 minutes. Using my estimate:

```math
T_{\text{apparent}} \approx 19{:}00{:}35 + 8\ \text{minutes} \approx 19{:}09\ \text{UTC}
```

**Relevance to timestamp validation:** A persistent shift in the daily `ghi_wm2` curve relative to expected solar noon can indicate a logger clock or timezone error. Individual irradiance peaks are less reliable because cloud cover, shading and atmospheric conditions can influence them.
