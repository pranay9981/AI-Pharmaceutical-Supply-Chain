# Week 6: calculated risk assessment

Synthetic data for demonstration only. Not for operational decision making.

The `risks` command calculates alerts from the selected forecast and the existing baseline/API-delay projections. It exports a static offline review, full JSON evidence and a source/output hash manifest. It does not write to the working SQLite database or populate its reserved `risk_event` tables. Mitigation simulation and planner approval workflows remain later work.

```powershell
python -B -m control_tower risks --database data/control_tower.sqlite3 --output data/output/week_06_v2
```

Choose a new output directory for each release. Existing output is refused. Optional arguments are `--forecast`, `--as-of`, `--weeks` (default 26), `--scenario`, `--purchase-order` and `--delay-days`. The default cutoff is the latest inventory snapshot, not today's calendar date. The selected database forecast is used unless explicitly overridden.

## Approved detection and scoring

The user approved the detection rules and the following scoring settings on December 3, 2026. The company brief, page 10, supplies the weights; the other numeric settings are prototype policy choices, not operationally validated thresholds. The executable configuration is `POLICY` in `control_tower/risks.py`.

| Detection | Rule |
|---|---|
| Supplier delay | An outstanding, non-cancelled PO is expected later than planned; planned receipt is before horizon end. Historical receipts completed at the cutoff are excluded. The selected scenario changes only its target PO. |
| Safety stock | Projected weekly ending stock is strictly below the stored SKU-market policy. |
| Stockout | Positive unserved weekly demand, with the existing numerical tolerance of 1e-8 packs. Stock remains nonnegative; unmet demand is not backordered. |
| Expiry exposure | Remaining projected market stock becomes unusable, or a market receipt is rejected by shelf-life eligibility. Each quantity retains its lot/shipment ID, expiry date and reason: actual expiry or minimum shelf-life ineligibility. |
| Demand anomaly | Latest completed week's actual demand differs by more than 30% from the median of exactly eight preceding completed calendar weeks. Positive demand following a zero median is flagged; zero following zero is not. Missing weeks are not silently skipped. |

Inventory alerts have one row per condition, week, SKU and market, separately for baseline and delay. Supplier alerts have one row per PO and linked SKU-market pair. A shortage can generate both a stockout and safety-stock alert: counts are not independent incidents, and overlapping quantities/scores must not be summed. Current-week history is excluded until the week is completed. Demand anomalies are a current review signal, not an archive of every historical anomaly.

| Component | Value from 0 to 100 | Weight |
|---|---|---|
| Shortage | Unserved demand / demand × 100 in the affected week; supplier alerts use the worst weekly ratio from planned receipt onward. Zero demand gives zero. | 30% |
| Timing | Impact in 0–7 / 8–14 / 15–28 / 29–56 / later days gives 100 / 80 / 60 / 40 / 20. Past/current impacts have zero days to impact. | 20% |
| Criticality | Product's stored critical flag: 100 or 0. | 15% |
| Source dependency | 100 when recorded affected materials include a single-source material; otherwise 0 if multiple supplier records support the non-single-source designation. Missing support leaves it unscored. Supplier alerts use their specific material; inventory/anomaly alerts use the SKU's BOM context. | 15% |
| Uncertainty | `(upper - lower) / central × 100`, capped at 100. Zero central and both bounds zero gives 0; zero central with positive range gives 100. | 10% |
| Recovery | No stock/service disruption: 0. Recovery within 7 / 14 / 28 days: 25 / 50 / 75; later or unobserved within horizon: 100. | 10% |

Recovery requires two consecutive weeks with no unserved demand and stock at or above policy. The recovery date is the first healthy week; the second confirms it. Time runs from the affected disrupted week. For supplier alerts, the first downstream disrupted week starts the recovery clock. A single healthy final week cannot establish recovery. The report distinguishes recovery beyond 28 days from recovery not observed, even though both receive 100. This is a recovery-time proxy, not a calculation of action feasibility.

Uncertainty uses the worst-shortage week for a supplier alert, otherwise its alert week. Current demand anomalies use the first forward forecast as uncertainty context, not a claim that a historical forecast was evaluated. A forecast override has no established adjusted interval, so its uncertainty component is missing rather than borrowed from the original central forecast.

Weighted scores below 25 are Low; 25 to below 50 Medium; 50 to below 75 High; and 75–100 Critical. Scores express review priority, not probability. No extra severity overrides are applied. Raw component values and weighted contributions are retained without rounding before classification.

## Evidence and completeness

Stock alerts retain the weekly stock arithmetic, forecast row/version, policy key, opening lots, received shipments and their supply links. Source links are context unless a controlled baseline/delay comparison establishes a change. For changed projections, the selected PO, material requirement, production dates, batch, shipment and weekly shortage delta are attached. Supplier alerts explicitly distinguish changed production and additional weekly shortage for the selected PO. Other late POs remain visible but do not receive an invented isolated causal comparison.

Baseline shortages are not attributed to the selected delay. Weekly incremental shortage is delayed minus baseline, retaining both positive and negative values. Net horizon loss is shown separately. Supplier scores include downstream pair risk; that score is not a measure of shortage exclusively attributable to that supplier.

The risk command requires consecutive forecast coverage starting immediately after the cutoff week. A missing first, interior or entire forecast series marks the affected pair not assessed; other pairs remain assessed. The comparison command's established strict error behavior is unchanged. Missing historical anomaly inputs, missing scoring inputs or a late PO without market links make the overall risk assessment incomplete. An alert with missing components has neither a numeric score nor a severity label. No missing evidence is converted into zero risk.

The static report displays coverage/issues before results, a next-four-week table, separate scenario counts, per-alert scores and expandable record evidence. Its JSON includes all source details. No JavaScript or network resources are needed.

## Verified current-data release

Open [the Week 6 review](../data/output/week_06_v1/review.html). Its cutoff is November 1, 2026, with 26 weeks and selected calibrated ARIMA `FCST-CAL-ARIMA-20261101-41bb63be`. All 16 pairs are assessed and all 699 weekly/context alerts are scored.

| Alert type | Baseline | API delay |
|---|---:|---:|
| Safety stock | 217 | 211 |
| Stockout | 134 | 134 |
| Supplier delay | 0 | 1 |
| Demand anomaly | 1 | 1 |
| Expiry | 0 | 0 |

The selected supplier-delay alert scores 62.07 (High). SKU-10/MKT-01 has approximately 21.85 additional unserved packs in the November 9 week and 9.48 in November 16. Later shortage decreases offset these increases: net horizon loss changes by less than 1e-8 packs. The other 15 pairs' projections are unchanged. The report also identifies a demand-anomaly review signal for SKU-30/MKT-08. These are current ARIMA results; the retained teaching guide uses the original regression snapshot.

Source SHA256 remains `00a010fff807aed3952bedba0846458da9254742f23eb040ac5d775d696800e7`. Independent release verification reconciled every score and severity, all referenced stock/supply IDs, unique alert IDs, manifest hashes and database integrity. Removing SKU-30/MKT-08 forecasts only in an in-memory copy produced an incomplete 15/16 assessment naming the missing pair. `verification.json` records these checks.

Tests cover the hand-calculated 40-pack benchmark, scoring boundaries, source preservation, zero/short delays, exact safety-stock boundary, two-week recovery, anomaly threshold/zero median/future leakage, expired/short-life/rejected/consumed lots, missing first/interior/all forecasts, unsupported override uncertainty, escaped static HTML and byte-identical release replay.

Final validation: all 53 tests passed. An absent forecast version is also tested and cannot silently invoke the comparison's seasonal-naive fallback. Headless Edge with JavaScript disabled loaded all 699 alert cards and expanded score details at 1280, 768 and 390 pixels without page errors. The final source reproduced the saved JSON and HTML byte-for-byte.

## Scope limits and next work

Weekly buckets do not establish exact within-week shortage timing. Expiry assessment covers projected market stock and rejected market receipts; raw-material/DC expiry is not assessed. Published intervals remain exploratory. No upper-demand stress simulation, mitigation feasibility, action execution or integrated planner UI is supplied by this command. The current single-source and critical-product metadata provide little differentiation between many alerts. Broader data scale and untouched forecast evaluation remain outstanding.

Review these calculated results before Week 7 mitigation simulation. Preserve the working data, selected forecast, historical releases, accepted ERD and original learning guide.
