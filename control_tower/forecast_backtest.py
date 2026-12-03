"""Read-only rolling-origin comparison and current-plan inventory sensitivity."""

import hashlib
import json
import math
import sqlite3
from contextlib import ExitStack, closing

from .database import DISCLAIMER, connect_database
from .forecast_challengers import CHALLENGERS, provenance
from .forecast_release import metrics_table, write_csv
from .forecasting import MODELS, bounds, calibrated_width, errors, load_history, predict_models
from .inventory import DAY, WEEK
from .projections import compare_projections
from .reporting import display, service, write_report
from .supply import monday

HORIZON = 26
MIN_TRAINING = 104
STATUS = "Exploratory development comparison: existing history has been reviewed. No fresh untouched test set is claimed."


def score_rows(rows):
    return {
        **errors([r["actual_packs"] for r in rows], [r["forecast_packs"] for r in rows]),
        "interval_coverage": sum(r["lower_packs"] <= r["actual_packs"] <= r["upper_packs"] for r in rows) / len(rows),
        "mean_interval_width_packs": math.fsum(r["upper_packs"] - r["lower_packs"] for r in rows) / len(rows),
    }


def rolling_evaluation(history, weeks, models=None, progress=None):
    models = tuple(MODELS) + CHALLENGERS if models is None else tuple(models)
    if not history or len(weeks) < MIN_TRAINING + 2 * HORIZON:
        raise ValueError("Rolling evaluation needs at least 156 weeks including interval calibration")
    if any(len(values) != len(weeks) for values in history.values()) or any(
            b - a != WEEK for a, b in zip(weeks, weeks[1:])):
        raise ValueError("Rolling evaluation needs aligned consecutive weekly history")
    if not models or len(set(models)) != len(models):
        raise ValueError("Choose a non-empty set of distinct models")
    # Anchor at the most recent completed horizon; all scored blocks are disjoint.
    starts = list(reversed(range(len(weeks) - HORIZON, MIN_TRAINING + HORIZON - 1, -HORIZON)))
    predictions = {}
    for start in sorted(set(starts + [s - HORIZON for s in starts])):
        if progress:
            progress(f"Fitting {len(models)} models using {start} training weeks")
        predictions[start] = predict_models({p: v[:start] for p, v in history.items()}, HORIZON, models)
    rows, folds = [], []
    for start in starts:
        calibration = start - HORIZON
        fold_rows = []
        for model in models:
            for (sku, market), values in sorted(history.items()):
                pair = sku, market
                width = calibrated_width(values[calibration:start], predictions[calibration][model][pair])
                for step, value in enumerate(predictions[start][model][pair]):
                    lower, point, upper = bounds(value, width)
                    fold_rows.append({
                        "model": model, "origin_on": (weeks[start - 1] + 6 * DAY).isoformat(),
                        "training_weeks": start, "sku_id": sku, "market_id": market,
                        "week_start": weeks[start + step].isoformat(), "horizon_week": step + 1,
                        "actual_packs": values[start + step], "forecast_packs": point,
                        "lower_packs": lower, "upper_packs": upper,
                    })
        folds.append({
            "origin_on": (weeks[start - 1] + 6 * DAY).isoformat(), "training_weeks": start,
            "calibration_first_week": weeks[calibration].isoformat(),
            "calibration_last_week": weeks[start - 1].isoformat(),
            "first_week": weeks[start].isoformat(), "last_week": weeks[start + HORIZON - 1].isoformat(),
            "metrics": {model: score_rows([r for r in fold_rows if r["model"] == model]) for model in models},
        })
        rows.extend(fold_rows)
    aggregate = {model: score_rows([r for r in rows if r["model"] == model]) for model in models}
    ranked = sorted(models, key=lambda m: aggregate[m]["wape"] if aggregate[m]["wape"] is not None else aggregate[m]["mae_packs"])
    return {"disclaimer": DISCLAIMER, "evaluation_status": STATUS,
            "horizon_weeks": HORIZON, "folds": folds, "aggregate": aggregate,
            "development_ranking": ranked, "nominal_interval_coverage": 0.90}, rows


def inventory_sensitivity(source, as_of, weeks, history, models, progress=None):
    """Use the real projection engine on an in-memory copy; no source writes."""
    if progress:
        progress("Refitting on all history for current-plan inventory sensitivity")
    first = monday(as_of) + WEEK
    gap = (first - weeks[-1]).days // 7 - 1
    forecasts = predict_models(history, HORIZON + gap, models)
    summaries, weekly = {}, []
    with closing(sqlite3.connect(":memory:")) as db:
        source.backup(db)
        db.row_factory = sqlite3.Row
        for model in models:
            if progress:
                progress(f"Projecting unchanged supply plan with {model}")
            version = f"BACKTEST-SENSITIVITY-{model}"
            db.execute("INSERT INTO forecast_version VALUES (?, ?, ?, ?, ?)",
                       (version, as_of.isoformat(), (weeks[-1] + 6 * DAY).isoformat(), model, "sensitivity-1"))
            db.executemany("""INSERT INTO demand_forecast
                (forecast_version_id, sku_id, market_id, week_start, forecast_packs, lower_packs, upper_packs)
                VALUES (?, ?, ?, ?, ?, ?, ?)""", [
                    (version, sku, market, (first + i * WEEK).isoformat(), value, value, value)
                    for (sku, market), values in forecasts[model].items() for i, value in enumerate(values[gap:])
                ])
            comparison = compare_projections(db, as_of=as_of, forecast_id=version, weeks=HORIZON)
            if comparison["unprojected_pairs"]:
                raise ValueError("Inventory sensitivity omitted served pairs")
            summaries[model] = {}
            for case in ("baseline", "delayed"):
                projected = [row[case] for row in comparison["series"]]
                demand = math.fsum(p["total_demand_packs"] for p in projected)
                unserved = math.fsum(p["unserved_packs"] for p in projected)
                summaries[model][case] = {
                    "demand_packs": demand, "unserved_packs": unserved,
                    "service_fraction": 1 - unserved / demand if demand else None,
                    "pair_weeks_below_safety_stock": sum(w["safety_stock_breach"] for p in projected for w in p["weeks"]),
                    "ending_packs": math.fsum(p["weeks"][-1]["ending_packs"] for p in projected),
                }
                for pair in comparison["series"]:
                    for row in pair[case]["weeks"]:
                        weekly.append({"model": model, "scenario": case, "sku_id": pair["sku_id"],
                                       "market_id": pair["market_id"], **row})
    return summaries, weekly


def write_review(path, report):
    ranking = report["development_ranking"]
    summary = [(m, service(report["aggregate"][m]["wape"]), service(report["aggregate"][m]["bias"]),
                service(report["aggregate"][m]["interval_coverage"]),
                display(report["aggregate"][m]["mean_interval_width_packs"])) for m in ranking]
    fold_rows = [(f["origin_on"], f["training_weeks"], m, service(f["metrics"][m]["wape"]))
                 for f in report["folds"] for m in ranking]
    inventory = [(m, case, display(v["unserved_packs"]), service(v["service_fraction"]),
                  display(v["pair_weeks_below_safety_stock"]), display(v["ending_packs"]))
                 for m in ranking for case, v in report["inventory_sensitivity"][m].items()]
    content = f"""<section><h2>Rolling 26-week model comparison</h2>
    <p>{display(STATUS)}</p><p>Lowest pooled development WAPE: {display(ranking[0])}.
    This ranking has not replaced the active database forecast.</p>
    <p>Three or more years of aligned history are required. Scored windows do not overlap.
    Each interval is calibrated on the preceding 26-week block using forecasts made before that block.</p>
    {metrics_table(("Model", "WAPE", "Bias", "Coverage (90% target)", "Mean interval width (packs)"), summary)}</section>
    <section><h2>Results by forecast origin</h2>
    {metrics_table(("Origin", "Training weeks", "Model", "WAPE"), fold_rows)}</section>
    <section><h2>Current-plan inventory sensitivity</h2><p>All models use the same opening inventory,
    supply plan and API delay. These are future projections under each model's predicted demand,
    not realized service results or a historical inventory backtest. Lower predicted demand can reduce
    projected shortages without improving accuracy. No model-specific replenishment optimization is performed.</p>
    {metrics_table(("Model", "Scenario", "Unserved packs", "Service", "Pair-weeks below safety stock", "Ending packs"), inventory)}
    <p>Detailed evidence: <a href="rolling_predictions.csv">rolling predictions</a>,
    <a href="inventory_sensitivity.csv">weekly inventory calculations</a>,
    <a href="evaluation.json">evaluation and provenance</a>.</p></section>"""
    write_report(path, "Rolling forecast comparison", content)


def generate_backtest(source_path, output, progress=None):
    output.mkdir(parents=True, exist_ok=False)
    with ExitStack() as rollback:
        rollback.callback(output.rmdir)
        paths = {name: output / name for name in ("evaluation.json", "rolling_predictions.csv", "inventory_sensitivity.csv", "review.html")}
        for path in paths.values():
            rollback.callback(path.unlink, missing_ok=True)
        before = hashlib.sha256(source_path.read_bytes()).hexdigest()
        with closing(connect_database(source_path, read_only=True)) as source:
            as_of, weeks, history = load_history(source)
            report, rows = rolling_evaluation(history, weeks, progress=progress)
            inventory, weekly = inventory_sensitivity(source, as_of, weeks, history, tuple(report["aggregate"]), progress)
        if hashlib.sha256(source_path.read_bytes()).hexdigest() != before:
            raise ValueError("Source database changed during evaluation")
        report.update({"source_sha256": before, "challenger_provenance": provenance(),
                       "inventory_as_of": as_of.isoformat(), "inventory_sensitivity": inventory,
                       "inventory_limitations": "Future fixed-supply sensitivity; not realized service or model optimization. Historical supply was generated from actual demand, so no historical policy-performance claim is made."})
        write_csv(paths["rolling_predictions.csv"], rows)
        write_csv(paths["inventory_sensitivity.csv"], weekly)
        paths["evaluation.json"].write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        write_review(paths["review.html"], report)
        rollback.pop_all()
    return report
