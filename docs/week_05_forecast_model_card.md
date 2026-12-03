# Week 5 demand forecast model card

Current workspace uses one database at `data/control_tower.sqlite3`. The release descriptions below record the original weekly deliveries. Reproduction commands create temporary or separate releases. Existing dashboards remain under their weekly output folders.

**Synthetic data for demonstration only. Not for operational decision making.**


## Prototype forecast selected, December 3, 2026

After completing the SKU-10/MKT-01 comparison and API-delay evidence walkthrough, the user authorized Step 3. Calibrated ARIMA `FCST-CAL-ARIMA-20261101-41bb63be` is now selected for prototype planning. Rationale: lowest pooled development WAPE (8.93% versus regression 9.42%), wins two of three rolling windows, and improved pooled interval coverage (91.03%) and interval score after adaptive calibration. This is a provisional synthetic-prototype decision; it does not establish production readiness or performance on untouched data.

The selection is explicit in the nullable foreign-key column `dataset.default_forecast_version_id`. `select-forecast` validates that the forecast is available at the inventory cutoff and covers all served pairs for at least 26 consecutive weeks starting the following Monday. The command migrates historical metadata only when needed and writes the selection transactionally. `compare` honors the selection; an explicit `--forecast` takes precedence. Historical databases without this field remain readable with their former fallback. A selected version unavailable at a requested historical cutoff produces an error rather than silently switching models.

Regression `FCST-W05-20261101-29603fd0` remains the reference. All operational values and all 832 forecast rows are unchanged. The accepted teaching HTML remains the original snapshot; its exporter is pinned to regression. The accepted ERD remains the earlier schema snapshot; the new metadata field is described here and in the table-dictionary source without redrawing the diagram.

Verification: 37 tests pass, including selection precedence, legacy migration, incomplete-version rejection and cutoff availability. All 33 tables' prior columns/values were compared with the pre-selection snapshot; default projections equal explicit ARIMA and cover all 16 pairs. Integrity/FKs pass. Evidence and recovery snapshot are under `data/output/prototype_selection_v1/`; `api_delay_comparison.html` is the current default dashboard.

Next: Step 4, Week 6 calculated risk detection and linked root-cause evidence. No Week 6 implementation has been started by this selection task.

## Adaptive ARIMA calibration and database comparison, December 3, 2026

The user requested improved calibration and use in the working database for comparison. Implemented `control_tower/forecast_calibration.py` and `calibrate [--publish]`. The existing regression version is retained; the new version is `FCST-CAL-ARIMA-20261101-41bb63be`, model version `arima-adaptive52-v2`. It adds 416 rows for the same 16 pairs and 26 future weeks, with no changes to operational records or existing forecast rows. Regression remained the default at that checkpoint; the subsequent selection recorded above makes calibrated ARIMA the default. Pass `--forecast` explicitly to choose either version.

Calibration uses 52 absolute residuals per pair from the two preceding non-overlapping 26-week fixed-origin ARIMA forecasts. The initial 90% half-width is the 48th ordered residual, with a one-pack floor. A pooled adaptive scale is the finite-sample 90% quantile of normalized absolute errors from up to two already-completed calibration windows, floored at one. At each origin, the scale and all residuals are determined before the scored window. Early fits at 52 and 78 weeks supply residuals; the 104-week-origin forecast supplies scale warmup. The scored origins remain 130, 156 and 182 weeks, matching the earlier rolling comparison. Each origin's point forecast is unchanged.

| Metric, same 1,248 observations | Previous calibration | Adaptive calibration |
|---|---:|---:|
| Coverage, target 90% | 87.66% | 91.03% |
| Mean interval width | 68.21 packs | 62.39 packs |
| Mean 90% interval score, lower is better | 108.99 | 103.25 |

Coverage by window changes from 85.58% / 85.10% / 92.31% to 86.78% / 89.66% / 96.63%. The last window becomes conservative and its interval score worsens (87.49 to 96.26), although pooled coverage, width and score improve. The method was developed after inspecting this history; these are exploratory development results, not independent confirmation or a coverage guarantee. Temporal dependence and structural changes remain limitations. A simple global widening and a two-window method without adaptation were investigated but not published.

For future publication, all 208 observed weeks are available. Point forecasts refit ARIMA on all history; the most recent two complete forecast-error blocks determine base widths and the final adaptive scale (1.0716681121). Evaluation intervals never use their own outcomes. Publication is allowed only when pooled coverage is closer to 90% and pooled interval score does not worsen relative to the previous method. These are engineering gates on exploratory evidence, not external approval.

The report at `data/output/calibrated_arima_v1/review.html` compares original regression and calibrated ARIMA using the same fixed supply plan and links to both detailed inventory dashboards. Adjusting interval bounds does not change inventory projections: the existing engine consumes point forecasts. Service differences between the versions come from the different demand models, not calibration. Lower model-implied shortages are not evidence of superior forecast accuracy.

The publication path prepares results on an in-memory copy, then appends one forecast version and its rows in a short transaction. It checks for source changes, foreign keys and database integrity, rejects duplicate versions, and preserves a compressed recovery copy at `data/output/calibrated_arima_v1/before_publication.zip`. `calibrate` without `--publish` is read-only. Provenance, residual windows, scale factors, evaluated predictions and published rows are exported alongside the report. The learning guide is intentionally unchanged and still shows the original scenario.

Validation includes interval-score arithmetic, calibration timing/leakage, additive publication, duplicate protection and transactional rollback. See [forecast interval evaluation](https://otexts.com/fpp3/toolbox.html) for the interval-score definition; the implemented adaptive rule is a project-specific empirical procedure.

## Damped smoothing and rolling evaluation, December 3, 2026

Added `ETS_DAMPED` (additive damped trend without seasonality) and `HOLT_WINTERS_DAMPED` (additive damped trend and additive 52-week seasonality). Both fit each series separately, estimate initial states and smoothing parameters from training data only, scale by the training mean, and clip negative forecasts to zero. Fitting uses L-BFGS-B with a 1000-iteration limit; non-convergence stops the run. Constant histories have an exact constant solution. Seasonal fitting requires 104 training observations; therefore the full `forecast --challengers` comparison now needs at least 156 total weeks. The standard-library three-model default still accepts 104 weeks.

The new `backtest` command in `control_tower/forecast_backtest.py` evaluates all seven models at expanding training origins. On this dataset the origins are May 4, 2025 (130 training weeks), November 2, 2025 (156) and May 3, 2026 (182). Each predicts the following 26 weeks in one fixed-origin forecast; the scored windows do not overlap. Each fold's per-model, per-pair empirical interval width is calibrated from the immediately preceding 26-week block, forecast from an earlier origin. No scored observations enter their own predictions or interval widths. Aggregate WAPE pools absolute errors and demand, rather than averaging fold percentages. There are 1,248 scored observations per model.

| Model | Pooled WAPE | Bias | Interval coverage (90% target) |
|---|---:|---:|---:|
| ARIMA | **8.93%** | +0.05% | 87.66% |
| Seasonal trend regression | 9.42% | -2.87% | 88.70% |
| Seasonal damped Holt-Winters | 11.72% | -1.27% | 88.62% |
| LightGBM | 14.38% | -3.33% | 81.65% |
| Seasonal naive | 14.84% | -6.77% | 87.74% |
| Naive | 18.76% | -1.26% | 85.82% |
| Damped trend smoothing | 18.82% | -0.30% | 84.13% |

ARIMA wins two of three windows and remains the provisional prototype candidate. Regression wins the last window and remains a useful reference. All methods' pooled interval coverage is below the nominal target. These are development comparisons on previously inspected synthetic history; the combined ranking is not an independent test result and has not changed the working database forecast.

The report also refits all seven models on all 208 weeks and uses each forecast in the existing baseline/API-delay projection engine, holding opening inventory and supply plans fixed. For example, baseline projected service is 95.75% for ARIMA, 96.19% for regression and 95.57% for seasonal Holt-Winters. These are future model-dependent projections, not measured service or evidence that one inventory policy is better. Seasonal naive gives 100% baseline service because future supply was generated from prior-year demand; selecting on that result would reward the generator's construction. Historical supply also used realized demand, so we do not claim a historical inventory-policy backtest. Temporary forecast rows use point values only; intervals are evaluated separately in the historical comparison.

Artifacts: `data/output/rolling_forecast_v1/review.html`, `evaluation.json`, `rolling_predictions.csv` (8,736 rows) and `inventory_sensitivity.csv` (5,824 weekly rows). All inventory calculations ran on an in-memory copy. No new SQLite file, dataset regeneration, active forecast replacement or teaching-guide update was performed. Source SHA-256 remains unchanged.

Validation: all 31 tests pass. New checks cover disjoint folds, independent WAPE and coverage arithmetic, future-observation leakage, seasonal signal learning and invalid histories; existing challenger checks now include both smoothing models and publication paths. Independently reconciled every exported inventory row and all seven pooled WAPEs. The report HTML was checked for all model labels and resolved template placeholders; no browser rendering test was performed.

Next evaluation protocol: freeze the candidate configurations and scoring rules before acquiring a new untouched 26-week demand block for the same series, or before generating a separately specified synthetic evaluation dataset. Do not tune on those outcomes or call the current folds untouched. Compare WAPE, bias, coverage and interval widths, then inspect operational projections separately. No new evaluation data has been generated or reserved in this task.

References: [statsmodels exponential smoothing](https://www.statsmodels.org/stable/generated/statsmodels.tsa.holtwinters.ExponentialSmoothing.html) and [time-series evaluation](https://otexts.com/fpp3/toolbox.html).

## ARIMA and LightGBM comparison, December 3, 2026

This five-model result is retained as a historical snapshot. The subsequent seven-model rolling comparison below is the latest development assessment.

Implemented in `control_tower/forecast_challengers.py`, integrated with the existing evaluator, publication pipeline and `forecast --challengers` command. Optional dependencies are pinned in `requirements-forecast.txt`. Existing three-model runs remain unchanged when the option is omitted.

ARIMA fits each series separately using order (1,1,1), a drift term and one annual sine/cosine pair as known external regressors. This is ARIMA with Fourier seasonality, not a seasonal AR/MA grid search. Demand is scaled by its training mean for numerical conditioning. The optimizer tries L-BFGS (300 iterations), then Powell (1000) only on non-convergence, with the same model specification. A second convergence failure stops the run with the series identifier rather than silently substituting another model. Constant series use their exact constant solution.

LightGBM fits one pooled model across the SKU-market series. Inputs are categorical SKU and market, elapsed years, annual sine/cosine, demand lags 1/2/4/8/13/26/52 and trailing means/standard deviations over 4/13 weeks. Training rows begin after 13 observations; unavailable longer lags are missing values handled by LightGBM. Each target row uses only earlier demand. During the full 26-week prediction, the model appends its own predictions to the lag history; actual observations inside the evaluation window are never supplied. Settings are 120 rounds, 15 leaves, learning rate 0.05, minimum 20 rows per leaf, L2 penalty 1, seed 42 and deterministic single-thread CPU training. Neither candidate uses generator driver labels, supply outcomes or scenario ground truth.

Hyperparameters were fixed before this comparison; no tuning on the holdout was performed. The same 156/26/26 time split applies to all five candidates. Model-family selection uses pooled validation WAPE; holdout models refit on 182 weeks. Publication refits the selected family on all 208 weeks. Intervals still use per-pair absolute validation residuals with a nominal 90% coverage target. Package versions, configuration and evaluation status are saved in the evaluation JSON and included in the challenger release version signature.

| Model | Validation WAPE | Holdout WAPE |
|---|---:|---:|
| ARIMA with annual Fourier terms | **8.63%** | 8.28% |
| Pooled LightGBM | 13.56% | 14.59% |
| Seasonal trend regression | 10.17% | **8.15%** |
| Seasonal naive | 16.49% | 13.14% |
| Naive | 19.07% | 18.46% |

ARIMA is selected by validation, although regression has slightly lower holdout error. ARIMA holdout bias is +0.66%; observed interval coverage is 92.31%. These fixed configurations do not establish that one model family is generally superior. The holdout has already informed earlier project discussions, so this comparison is explicitly exploratory. A new reserved future block, or a separately agreed untouched evaluation dataset, is needed before making final generalization claims; no new data was generated for this task.

Release: `data/output/challenger_forecast_v1/`, forecast version `FCST-W05-20261101-5ef0a216`, 416 new forecasts. It includes evaluation JSON, holdout predictions for all five candidates, selected-model forecast CSV, a forecast review and the linked API-delay inventory comparison. The release SQLite file is a separate experimental snapshot; `data/control_tower.sqlite3` remains the sole active working database with its previous forecast. Its SHA-256 is unchanged. The teaching guide retains the original scenario snapshot.

Validation: all 27 tests passed, including four new tests covering holdout leakage, deterministic forecasts and series alignment, causal lag features, zero/constant inputs, invalid inputs and publication of either challenger through the database contract. The full current-dataset release completed successfully with all 16 pairs. Existing database, generation, forecast and inventory tests remain passing.

Implementation references: [statsmodels ARIMA API](https://www.statsmodels.org/stable/generated/statsmodels.tsa.arima.model.ARIMA.html) and [LightGBM parameters](https://lightgbm.readthedocs.io/en/stable/Parameters.html).

## Expanded history evaluation

The results in this section describe the existing working database forecast. The optional December 3 comparison below adds two models without replacing that database.

The current release uses examples/expanded_config.json and data/control_tower.sqlite3.
There are 3,328 observations across 16 series, covering 208 weeks from November 7, 2022 to October 26, 2026. Eight market profiles cover modest seasonal growth, stronger growth, decline, a sustained level shift, temporary spikes, quiet periods, increasing seasonal amplitude and higher noise. Each row retains its profile, multipliers and noise in drivers_json. These labels are excluded from model inputs.

Training uses the first 156 weeks, validation the next 26, and holdout the final 26. Each series is fitted separately. One model family is chosen using pooled validation WAPE. Seasonal trend regression wins at 10.17% validation WAPE and 8.15% holdout WAPE, compared with 13.14% seasonal-naive and 18.46% naive holdout WAPE. Empirical bounds cover 93.75% of holdout observations.

Publication version is FCST-W05-20261101-29603fd0, with 416 forecasts over the existing 26-week future horizon. Current reports are in data/output/expanded_forecast_v1/. All 23 tests pass, including an expanded-history leakage check.

This remains a synthetic benchmark with one validation block and one holdout block. The supply generator sizes future production using prior-year demand, so baseline shortages can occur. Historical supply is generated from realized demand and does not model an independent historical planning process. The original evaluation below documents the earlier two-year release.

## Published forecast

This section and the remaining original evaluation describe the historical two-year release.

Version `FCST-W05-20261101-3e542ba4` contains 416 weekly forecasts for 16 SKU–market pairs. It was issued as of November 1, 2026 and covers 26 Mondays from November 2, 2026 through April 26, 2027. Each prediction has lower and upper bounds in packs. The API-delay comparison reads one version for both runs.

```powershell
python -m control_tower forecast --database <fresh-source-database> --output <fresh-release-directory>
python -m control_tower compare --database data/control_tower.sqlite3 --forecast FCST-W05-20261101-3e542ba4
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
