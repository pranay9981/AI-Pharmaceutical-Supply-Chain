"""Fixed-origin demand models, time-based evaluation, and forecast publication."""

import hashlib
import json
import math
from collections import defaultdict

from .database import DISCLAIMER
from .inventory import DAY, WEEK
from .supply import day, monday

TRAIN_WEEKS = 52
EVALUATION_WEEKS = 26
HISTORY_WEEKS = TRAIN_WEEKS + 2 * EVALUATION_WEEKS
MODEL_VERSION = "1.0.0"
INTERVAL_LEVEL = 0.90


def seasonal_features(index):
    annual_phase = math.tau * (index % 52) / 52
    return (1.0, index / 52, math.sin(annual_phase), math.cos(annual_phase))


def fit_seasonal_trend(history):
    features = [seasonal_features(index) for index in range(len(history))]
    columns = list(zip(*features))
    size = len(columns)
    # Four-parameter least squares with partial pivoting.
    equations = [[math.fsum(a * b for a, b in zip(column, other)) for other in columns]
                 + [math.fsum(a * b for a, b in zip(column, history))] for column in columns]
    for i in range(size):
        pivot = max(range(i, size), key=lambda row: abs(equations[row][i]))
        equations[i], equations[pivot] = equations[pivot], equations[i]
        divisor = equations[i][i]
        if abs(divisor) < 1e-10:
            raise ValueError("Seasonal trend fit requires a full year of weekly history")
        equations[i] = [value / divisor for value in equations[i]]
        for j in range(size):
            if j != i:
                factor = equations[j][i]
                equations[j] = [value - factor * reference
                                for value, reference in zip(equations[j], equations[i])]
    return [row[-1] for row in equations]


def seasonal_trend(history, horizon):
    coefficients = fit_seasonal_trend(history)
    return [max(0, math.fsum(coefficient * feature
                             for coefficient, feature in zip(coefficients, seasonal_features(index))))
            for index in range(len(history), len(history) + horizon)]


def naive(history, horizon):
    return [history[-1]] * horizon


def seasonal_naive(history, horizon):
    year = history[-52:]
    return [year[index % 52] for index in range(horizon)]


MODELS = {
    "SEASONAL_NAIVE": seasonal_naive,
    "NAIVE": naive,
    "SEASONAL_TREND_REGRESSION": seasonal_trend,
}


def load_history(db, as_of=None):
    if as_of is None:
        last = day(db.execute("SELECT max(week_start) FROM demand_history").fetchone()[0])
        if last is None:
            raise ValueError("The database has no demand history")
        as_of = last + 6 * DAY
    last = monday(as_of - 6 * DAY)
    first = last - (HISTORY_WEEKS - 1) * WEEK
    expected = [first + index * WEEK for index in range(HISTORY_WEEKS)]
    pairs = [tuple(row) for row in db.execute("SELECT sku_id, market_id FROM sku_market ORDER BY sku_id, market_id")]
    history = defaultdict(list)
    for row in db.execute("""
        SELECT sku_id, market_id, week_start, demand_packs FROM demand_history
        WHERE week_start BETWEEN ? AND ? ORDER BY sku_id, market_id, week_start
    """, (first.isoformat(), last.isoformat())):
        sku, market, week, packs = row
        history[sku, market].append((day(week), packs))
    if not pairs:
        raise ValueError("The database has no served SKU and market pairs")
    for pair in pairs:
        if [week for week, _ in history[pair]] != expected:
            raise ValueError(f"Need {HISTORY_WEEKS} consecutive completed weeks for {pair[0]} / {pair[1]}")
    return as_of, expected, {pair: [packs for _, packs in history[pair]] for pair in pairs}


def errors(actual, predicted):
    differences = [prediction - observation for observation, prediction in zip(actual, predicted, strict=True)]
    volume = math.fsum(actual)
    absolute_error = math.fsum(abs(value) for value in differences)
    return {
        "observations": len(differences), "demand_packs": volume,
        "wape": absolute_error / volume if volume else None,
        "bias": math.fsum(differences) / volume if volume else None,
        "mae_packs": absolute_error / len(differences),
    }


def measure_window(history, start):
    actual = {pair: series[start:start + EVALUATION_WEEKS] for pair, series in history.items()}
    predictions = {
        model: {pair: predict(series[:start], EVALUATION_WEEKS) for pair, series in history.items()}
        for model, predict in MODELS.items()
    }
    pooled_actual = [value for series in actual.values() for value in series]
    metrics = {
        model: errors(pooled_actual, [value for series in forecasts.values() for value in series])
        for model, forecasts in predictions.items()
    }
    return actual, predictions, metrics


def calibrated_width(actual, predicted):
    residuals = sorted(abs(a - p) for a, p in zip(actual, predicted, strict=True))
    index = min(len(residuals), math.ceil(INTERVAL_LEVEL * (len(residuals) + 1))) - 1
    return residuals[index]


def bounds(value, width):
    return max(0, value - width), value, value + width


def evaluate_forecasts(history, weeks):
    validation_actual, validation, validation_metrics = measure_window(history, TRAIN_WEEKS)

    def selection_error(model):
        result = validation_metrics[model]
        return result["wape"] if result["wape"] is not None else result["mae_packs"]

    # Equal errors retain the first baseline in MODELS order.
    selected = min(MODELS, key=selection_error)
    widths = {pair: calibrated_width(actual, validation[selected][pair])
              for pair, actual in validation_actual.items()}
    test_start = TRAIN_WEEKS + EVALUATION_WEEKS
    actual, test, test_metrics = measure_window(history, test_start)
    pair_metrics, holdout = [], []
    for (sku, market), observed in actual.items():
        pair = sku, market
        selected_forecast = test[selected][pair]
        intervals = [bounds(value, widths[pair]) for value in selected_forecast]
        covered = sum(lower <= value <= upper for value, (lower, _, upper) in zip(observed, intervals, strict=True))
        pair_metrics.append({
            "sku_id": sku, "market_id": market, **errors(observed, selected_forecast),
            "interval_width_packs": widths[pair], "interval_hits": covered,
            "interval_coverage": covered / EVALUATION_WEEKS,
            "baseline_wape": errors(observed, test["SEASONAL_NAIVE"][pair])["wape"],
        })
        for index, (lower, _, upper) in enumerate(intervals):
            holdout.append({
                "sku_id": sku, "market_id": market, "week_start": weeks[test_start + index].isoformat(),
                "horizon_week": index + 1, "actual_packs": observed[index],
                **{model: test[model][pair][index] for model in MODELS},
                "selected_lower_packs": lower, "selected_upper_packs": upper,
            })
    coverage = sum(row["interval_hits"] for row in pair_metrics) / len(holdout)
    report = {
        "disclaimer": DISCLAIMER, "selected_model": selected, "model_version": MODEL_VERSION,
        "selection_metric": ("validation_wape" if validation_metrics[selected]["wape"] is not None
                             else "validation_mae"),
        "nominal_interval_coverage": INTERVAL_LEVEL, "holdout_interval_coverage": coverage,
        "splits": {
            "training": {"first_week": weeks[0].isoformat(), "last_week": weeks[TRAIN_WEEKS - 1].isoformat()},
            "validation": {"origin_on": (weeks[TRAIN_WEEKS - 1] + 6 * DAY).isoformat(),
                           "first_week": weeks[TRAIN_WEEKS].isoformat(), "last_week": weeks[test_start - 1].isoformat()},
            "holdout": {"origin_on": (weeks[test_start - 1] + 6 * DAY).isoformat(),
                        "first_week": weeks[test_start].isoformat(), "last_week": weeks[-1].isoformat()},
        },
        "validation": validation_metrics, "holdout": test_metrics, "holdout_by_pair": pair_metrics,
    }
    return report, holdout, widths


def publish_forecasts(db, as_of=None):
    as_of, weeks, history = load_history(db, as_of)
    report, holdout, widths = evaluate_forecasts(history, weeks)
    model = report["selected_model"]
    signature = json.dumps([model, MODEL_VERSION, weeks[0].isoformat(), sorted(history.items())], separators=(",", ":"))
    version = f"FCST-W05-{as_of:%Y%m%d}-{hashlib.sha256(signature.encode()).hexdigest()[:8]}"
    first = monday(as_of) + WEEK
    gap = (first - weeks[-1]).days // 7 - 1
    report.update({
        "forecast_version_id": version, "issued_on": as_of.isoformat(),
        "training_cutoff_on": (weeks[-1] + 6 * DAY).isoformat(),
        "forecast_first_week": first.isoformat(),
        "forecast_last_week": (first + (EVALUATION_WEEKS - 1) * WEEK).isoformat(),
        "forecast_rows": len(history) * EVALUATION_WEEKS,
    })
    db.execute("INSERT INTO forecast_version VALUES (?, ?, ?, ?, ?)",
               (version, report["issued_on"], report["training_cutoff_on"], model, MODEL_VERSION))
    published = []
    for (sku, market), series in history.items():
        values = MODELS[model](series, EVALUATION_WEEKS + gap)[gap:]
        for index, value in enumerate(values):
            lower, point, upper = bounds(value, widths[sku, market])
            published.append({
                "forecast_version_id": version, "sku_id": sku, "market_id": market,
                "week_start": (first + index * WEEK).isoformat(),
                "forecast_packs": point, "lower_packs": lower, "upper_packs": upper,
            })
    db.executemany("""
        INSERT INTO demand_forecast (forecast_version_id, sku_id, market_id, week_start, forecast_packs,
                                     lower_packs, upper_packs)
        VALUES (:forecast_version_id, :sku_id, :market_id, :week_start, :forecast_packs, :lower_packs, :upper_packs)
    """, published)
    return report, holdout, published
