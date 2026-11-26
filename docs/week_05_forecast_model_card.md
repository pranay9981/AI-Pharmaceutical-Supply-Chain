# Week 5 demand forecast model card

**Synthetic data for demonstration only. Not for operational decision making.**

## Published forecast

Version `FCST-W05-20261101-3e542ba4` contains 416 weekly forecasts for 16 SKU–market pairs. It was issued as of November 1, 2026 and covers 26 Mondays from November 2, 2026 through April 26, 2027. Each prediction has lower and upper bounds in packs. The API-delay comparison reads one version for both runs.

```powershell
python -m control_tower forecast
python -m control_tower compare --database data/output/week_05_v1/control_tower.sqlite3 --forecast FCST-W05-20261101-3e542ba4
```

The forecast command reads the Week 3 database and publishes to a new directory. Use `--output` to choose a fresh directory for a replay. The default output contains a forecast-enabled SQLite copy, published forecast CSV, holdout predictions CSV, evaluation JSON, forecast review HTML, and the linked inventory comparison HTML. The source database retains its original records.

## Model and data

Three models run independently for each SKU–market pair. The naïve model repeats the last observation, the seasonal-naïve model repeats the same week from 52 weeks earlier, and the candidate fits a linear trend plus an annual sine and cosine to historical demand. The candidate clips negative predictions to zero. The pipeline uses observed weekly demand in packs and the calendar index. It requires 104 consecutive completed weeks per served pair.

| Stage | Dates | Use |
|---|---|---|
| Training | Nov 4, 2024–Oct 27, 2025 | Fit each model at the validation origin. |
| Validation | Nov 3, 2025–Apr 27, 2026 | Compare fixed-origin 26-week forecasts and choose one model using pooled WAPE. Calibrate prediction bounds with the selected model's validation residuals. |
| Holdout | May 4–Oct 26, 2026 | Refit each model on the first 78 weeks and predict all 26 holdout weeks from one origin. Score the selected model and baselines after selection. |
| Publication | Training through Nov 1, 2026 | Refit the selected model on all 104 observed weeks after evaluation. |

Every evaluation call passes the model observations strictly before the origin. It uses no synthetic generator driver values or observed demand from the forecast window. A regression test changes holdout observations and verifies unchanged model selection, calibration widths, and holdout predictions. Publication uses only completed weeks available by its cutoff.

## Evaluation

| Model | Validation WAPE | Holdout WAPE | Holdout bias | Holdout MAE |
|---|---:|---:|---:|---:|
| Seasonal naïve | 7.58% | 8.12% | −7.11% | 8.77 packs |
| Naïve | 13.24% | 11.03% | +10.32% | 11.92 packs |
| Seasonal trend regression | **5.20%** | **4.41%** | **+1.73%** | **4.76 packs** |

WAPE divides total absolute error by total observed demand. Bias divides signed forecast minus actual error by total observed demand, so positive values indicate overforecasting. MAE is the mean absolute error in packs. The JSON and forecast review show errors by SKU and market.

For bounds, each SKU–market's 26 validation residuals supply an empirical 90% half-width using the 25th smallest absolute residual. Apply the width symmetrically and clip the lower bound at zero. On the held-out half-year, 413 of 416 observations fell inside these bounds (99.28%). The intervals were wider than required for 90% empirical coverage in this holdout.

## Limitations

- The input contains two years of one fictional product family. Smooth seasonal demand and a single held-out half-year limit what the metrics establish about real data, other seasons, launches, intermittent demand, or sudden changes.
- Bounds use one validation block with a common width across horizons for each series. The observed holdout coverage is sample-specific.
- The inventory comparison retains the existing production plan. A changed demand forecast can expose shortages in the baseline. For `SKU-10 / MKT-01`, both scenarios deliver about 95.47% service over 26 weeks. The delay brings the first safety-stock breach forward from the week of November 30 to the week of November 9 and leaves about 51 packs of demand unserved in the two weeks starting November 9 and 16, when the baseline serves all demand.
