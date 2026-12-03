"""Two-window empirical ARIMA calibration and explicit additive publication."""

import hashlib
import json
import math
import sqlite3
import zipfile
from contextlib import ExitStack, closing

from .database import DISCLAIMER, connect_database
from .forecast_challengers import predict, provenance
from .forecast_release import metrics_table, write_csv
from .forecasting import bounds, calibrated_width, errors, load_history
from .inventory import DAY, WEEK
from .projections import compare_projections
from .reporting import display, service, write_dashboard, write_report
from .supply import monday

HORIZON = 26
CALIBRATION_VERSION = "arima-adaptive52-v2"


def scale_from_scores(score_windows):
    scores = sorted(value for window in score_windows[-2:] for value in window)
    if not scores:
        return 1.0
    rank = min(len(scores), math.ceil(0.90 * (len(scores) + 1))) - 1
    return max(1.0, scores[rank])


def interval_metrics(rows, prefix):
    hits, widths, scores = [], [], []
    for row in rows:
        lower, upper, actual = row[prefix + "lower"], row[prefix + "upper"], row["actual_packs"]
        width = upper - lower
        hits.append(lower <= actual <= upper)
        widths.append(width)
        scores.append(width + 20 * max(0, lower - actual, actual - upper))
    return {"coverage": sum(hits) / len(rows), "mean_width_packs": math.fsum(widths) / len(rows),
            "mean_interval_score": math.fsum(scores) / len(rows), "observations": len(rows)}


def prepare_calibration(history, weeks, progress=None):
    if not history or len(weeks) < 182 or any(len(v) != len(weeks) for v in history.values()):
        raise ValueError("Two-window calibration evaluation requires at least 182 aligned weeks")
    if any(b - a != WEEK for a, b in zip(weeks, weeks[1:])):
        raise ValueError("Calibration requires consecutive weekly history")
    # Early origins supply residuals and an adaptive-scale warmup, never scored
    # as independent test results. Scored origins match the rolling comparison.
    origins = list(reversed(range(len(weeks) - HORIZON, 51, -HORIZON)))
    forecasts = {}
    for start in origins:
        if progress:
            progress(f"ARIMA calibration forecasts from {start} training weeks")
        forecasts[start] = predict("ARIMA", {p: v[:start] for p, v in history.items()}, HORIZON)

    rows, score_windows, adjustments = [], [], []
    for i, start in enumerate(origins[2:], start=2):
        scale = scale_from_scores(score_windows)
        current_scores = []
        adjustments.append({"training_weeks": start, "scale": scale, "prior_score_windows": min(2, len(score_windows))})
        for (sku, market), values in sorted(history.items()):
            pair = sku, market
            earlier = origins[i - 2:i]
            actual = [x for origin in earlier for x in values[origin:origin + HORIZON]]
            predicted = [x for origin in earlier for x in forecasts[origin][pair]]
            width52 = calibrated_width(actual, predicted)
            adjusted_width = max(1.0, width52) * scale
            width26 = calibrated_width(actual[-HORIZON:], predicted[-HORIZON:])
            for step, value in enumerate(forecasts[start][pair]):
                old_lower, _, old_upper = bounds(value, width26)
                new_lower, _, new_upper = bounds(value, adjusted_width)
                current_scores.append(abs(values[start + step] - value) / max(1.0, width52))
                if i == 2:
                    continue  # First window supplies past errors for adaptive calibration.
                rows.append({"origin_on": (weeks[start - 1] + 6 * DAY).isoformat(),
                             "sku_id": sku, "market_id": market,
                             "week_start": weeks[start + step].isoformat(), "horizon_week": step + 1,
                             "actual_packs": values[start + step], "forecast_packs": value,
                             "old_lower": old_lower, "old_upper": old_upper,
                             "new_lower": new_lower, "new_upper": new_upper, "adaptive_scale": scale})
        score_windows.append(current_scores)

    # Publication can use all completed history, including the now-observed evaluation windows.
    last_origins = origins[-2:]
    final_scale = scale_from_scores(score_windows)
    final_widths = {pair: max(1.0, calibrated_width(
        [x for start in last_origins for x in values[start:start + HORIZON]],
        [x for start in last_origins for x in forecasts[start][pair]])) * final_scale for pair, values in history.items()}
    report = {
        "disclaimer": DISCLAIMER, "method": CALIBRATION_VERSION, "nominal_coverage": 0.90,
        "evaluation_status": "Exploratory comparison on previously reviewed history; not an untouched test.",
        "method_description": "Per-pair 90% absolute-error quantile from the two preceding 26-week forecasts (52 residuals, rank 48), multiplied by a pooled 90% quantile of normalized errors from up to two already-completed calibration windows. Scale is at least 1; base half-width has a 1-pack floor. No current-window outcomes enter its bounds.",
        "adaptive_adjustments": adjustments, "publication_scale": final_scale,
        "old": interval_metrics(rows, "old_"), "new": interval_metrics(rows, "new_"),
        "point_metrics": errors([r["actual_packs"] for r in rows], [r["forecast_packs"] for r in rows]),
        "folds": [{"origin_on": origin,
                   "old": interval_metrics([r for r in rows if r["origin_on"] == origin], "old_"),
                   "new": interval_metrics([r for r in rows if r["origin_on"] == origin], "new_")}
                  for origin in sorted({r["origin_on"] for r in rows})],
        "publication_calibration_first_week": weeks[last_origins[0]].isoformat(),
        "publication_calibration_last_week": weeks[-1].isoformat(),
        "challenger_provenance": provenance(),
    }
    return report, rows, final_widths


def make_publication(as_of, weeks, history, widths, report):
    signature = json.dumps([CALIBRATION_VERSION, as_of.isoformat(), sorted(history.items()),
                            sorted(widths.items()), report["challenger_provenance"]], sort_keys=True)
    version = f"FCST-CAL-ARIMA-{as_of:%Y%m%d}-{hashlib.sha256(signature.encode()).hexdigest()[:8]}"
    first = monday(as_of) + WEEK
    gap = (first - weeks[-1]).days // 7 - 1
    predictions = predict("ARIMA", history, HORIZON + gap)
    records = []
    for (sku, market), values in sorted(predictions.items()):
        for i, value in enumerate(values[gap:]):
            lower, point, upper = bounds(value, widths[sku, market])
            records.append((version, sku, market, (first + i * WEEK).isoformat(), point, lower, upper))
    metadata = (version, as_of.isoformat(), (weeks[-1] + 6 * DAY).isoformat(), "ARIMA", CALIBRATION_VERSION)
    return metadata, records


def insert_forecast(db, metadata, records):
    """Caller owns the transaction. Existing versions cannot be replaced."""
    db.execute("INSERT INTO forecast_version VALUES (?, ?, ?, ?, ?)", metadata)
    db.executemany("""INSERT INTO demand_forecast
        (forecast_version_id, sku_id, market_id, week_start, forecast_packs, lower_packs, upper_packs)
        VALUES (?, ?, ?, ?, ?, ?, ?)""", records)
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("Publication would violate database foreign keys")


def generate_calibrated_release(database, output, publish=False, progress=None):
    output.mkdir(parents=True, exist_ok=False)
    with ExitStack() as rollback:
        rollback.callback(output.rmdir)
        names = ("evaluation.json", "calibration_predictions.csv", "demand_forecast.csv", "review.html",
                 "original_inventory.html", "arima_inventory.html", "before_publication.zip")
        paths = {name: output / name for name in names}
        for path in paths.values():
            rollback.callback(path.unlink, missing_ok=True)
        source_hash = hashlib.sha256(database.read_bytes()).hexdigest()
        with closing(connect_database(database, read_only=True)) as source:
            as_of, weeks, history = load_history(source)
            report, rows, widths = prepare_calibration(history, weeks, progress)
            metadata, records = make_publication(as_of, weeks, history, widths, report)
            # Keep the regression reference independent of the selected default.
            reference = source.execute("""SELECT forecast_version_id FROM forecast_version
                WHERE model_name='SEASONAL_TREND_REGRESSION' AND issued_on<=?
                ORDER BY issued_on DESC, forecast_version_id DESC LIMIT 1""", (as_of.isoformat(),)).fetchone()
            if reference is None:
                raise ValueError("Calibration comparison requires an existing regression reference forecast")
            original = compare_projections(source, as_of=as_of, forecast_id=reference[0])
            with closing(sqlite3.connect(":memory:")) as candidate:
                source.backup(candidate)
                candidate.row_factory = sqlite3.Row
                candidate.execute("PRAGMA foreign_keys=ON")
                insert_forecast(candidate, metadata, records)
                comparison = compare_projections(candidate, as_of=as_of, forecast_id=metadata[0])
                if comparison["unprojected_pairs"]:
                    raise ValueError("Calibrated forecast omitted served pairs")
        report.update({"forecast_version_id": metadata[0], "original_forecast_version_id": original["demand_source"]["forecast_version_id"],
                       "source_sha256_before": source_hash, "published_to_source": publish,
                       "forecast_rows": len(records), "issued_on": as_of.isoformat()})
        report["forecast_comparison"] = []
        for label, result in (("Original regression", original), ("Calibrated ARIMA", comparison)):
            for case in ("baseline", "delayed"):
                demand = math.fsum(pair[case]["total_demand_packs"] for pair in result["series"])
                unserved = math.fsum(pair[case]["unserved_packs"] for pair in result["series"])
                report["forecast_comparison"].append({"forecast": label, "scenario": case,
                    "demand_packs": demand, "unserved_packs": unserved,
                    "service_fraction": 1 - unserved / demand if demand else None})
        comparison_table = metrics_table(("Forecast", "Scenario", "Demand packs", "Unserved packs", "Projected service"),
            [(r["forecast"], r["scenario"], display(r["demand_packs"]), display(r["unserved_packs"]),
              service(r["service_fraction"])) for r in report["forecast_comparison"]])
        write_csv(paths["calibration_predictions.csv"], rows)
        fields = ("forecast_version_id", "sku_id", "market_id", "week_start", "forecast_packs", "lower_packs", "upper_packs")
        write_csv(paths["demand_forecast.csv"], [dict(zip(fields, row)) for row in records])
        write_dashboard(original, paths["original_inventory.html"])
        write_dashboard(comparison, paths["arima_inventory.html"])
        summary = [(name, service(report[key]["coverage"]), display(report[key]["mean_width_packs"]),
                    display(report[key]["mean_interval_score"])) for name, key in (("Previous: 26 residuals", "old"), ("New: 52 residuals", "new"))]
        write_report(paths["review.html"], "ARIMA calibration and original forecast comparison", f"""
            <section><h2>90% interval calibration</h2><p>{display(report['evaluation_status'])}</p>
            <p>{display(report['method_description'])}</p>
            {metrics_table(('Method', 'Coverage', 'Mean width (packs)', 'Interval score (lower is better)'), summary)}
            <p>Both methods use identical ARIMA point forecasts and the same evaluation windows.
            Wider coverage alone is not proof of better calibration. These dependent time-series errors do not provide a guaranteed 90% future coverage.</p>
            <p>Candidate version: {display(metadata[0])}. Original version: {display(report['original_forecast_version_id'])}.</p>
            <p><a href="original_inventory.html">Original regression inventory comparison</a> |
            <a href="arima_inventory.html">Calibrated ARIMA inventory comparison</a></p>
            <p>Inventory projections use point forecasts. Changing interval bounds does not itself change projected stock or service.</p>
            {comparison_table}
            <p>Both forecasts use the same fixed supply plan. Model-specific predicted service is not realized service and is not a forecast-accuracy ranking.</p>
            <p><a href="evaluation.json">Evaluation details</a> | <a href="calibration_predictions.csv">Evaluation rows</a> |
            <a href="demand_forecast.csv">New forecast rows</a></p></section>""")
        paths["evaluation.json"].write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        if publish:
            if (abs(report["new"]["coverage"] - 0.90) > abs(report["old"]["coverage"] - 0.90)
                    or report["new"]["mean_interval_score"] > report["old"]["mean_interval_score"]):
                raise ValueError("Calibration failed aggregate coverage/interval-score checks; no database publication")
            # All fits and reports are complete before this short, atomic database write.
            with closing(connect_database(database)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                if hashlib.sha256(database.read_bytes()).hexdigest() != source_hash:
                    raise ValueError("Database changed during calibration; refusing stale publication")
                with zipfile.ZipFile(paths["before_publication.zip"], "x", zipfile.ZIP_DEFLATED) as archive:
                    archive.write(database, arcname="control_tower.sqlite3")
                insert_forecast(db, metadata, records)
                if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("Database integrity check failed")
        rollback.pop_all()
    return report
