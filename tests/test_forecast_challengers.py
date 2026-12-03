import importlib.util
import math
import unittest
from contextlib import closing
from datetime import date
from unittest.mock import patch

from control_tower.forecast_challengers import CHALLENGERS, lag_features, predict
from control_tower.forecasting import evaluate_forecasts, publish_forecasts
from control_tower.inventory import DAY, WEEK


AVAILABLE = all(importlib.util.find_spec(name) for name in ("statsmodels", "lightgbm"))


@unittest.skipUnless(AVAILABLE, "Install requirements-forecast.txt to test optional challengers")
class ChallengerTests(unittest.TestCase):
    def history(self):
        # Reversed key insertion tests alignment between pooled predictions and actuals.
        return {(sku, "M"): [base + .15 * i + 8 * math.sin(math.tau * i / 52) + (i * 7 % 11)
                             for i in range(156)] for sku, base in (("Z", 150), ("A", 80))}

    def test_fixed_origin_leakage_and_repeatability(self):
        history = self.history()
        weeks = [date(2023, 11, 6) + i * WEEK for i in range(156)]
        report, rows, widths = evaluate_forecasts(history, weeks, challengers=True)
        changed = {pair: values[:-26] + [9000] * 26 for pair, values in history.items()}
        other, other_rows, other_widths = evaluate_forecasts(changed, weeks, challengers=True)
        self.assertEqual(report["validation"], other["validation"])
        self.assertEqual(report["selected_model"], other["selected_model"])
        self.assertEqual(widths, other_widths)
        self.assertEqual([{k: v for k, v in row.items() if k != "actual_packs"} for row in rows],
                         [{k: v for k, v in row.items() if k != "actual_packs"} for row in other_rows])
        for model in CHALLENGERS:
            independent_wape = sum(abs(row[model] - row["actual_packs"]) for row in rows) / sum(row["actual_packs"] for row in rows)
            self.assertAlmostEqual(report["holdout"][model]["wape"], independent_wape)
            self.assertTrue(all(math.isfinite(row[model]) and row[model] >= 0 for row in rows))

    def test_features_only_use_past_and_forecasts_ignore_mapping_order(self):
        history = self.history()
        values = next(iter(history.values()))
        self.assertEqual(lag_features(values, 60, 0, 0),
                         lag_features(values[:60] + [99999] * 96, 60, 0, 0))
        base = predict("LIGHTGBM", history, 26)
        reverse = predict("LIGHTGBM", dict(reversed(list(history.items()))), 26)
        self.assertEqual(base, reverse)

    def test_zero_constant_and_invalid_history(self):
        for model in CHALLENGERS:
            for value in (0, 42):
                result = predict(model, {("S", "M"): [value] * 104}, 26)
                for predicted in result["S", "M"]:
                    self.assertAlmostEqual(predicted, value)
            with self.assertRaisesRegex(ValueError, "finite"):
                predict(model, {("S", "M"): [float("nan")] * 104}, 26)

    def test_each_challenger_can_publish_through_database_contract(self):
        import sqlite3
        from pathlib import Path
        # Minimal in-memory publication schema; existing integration suite tests full release FK constraints.
        history = self.history()
        weeks = [date(2023, 11, 6) + i * WEEK for i in range(156)]
        base, rows, widths = evaluate_forecasts(history, weeks)
        for model in CHALLENGERS:
            with self.subTest(model=model), closing(sqlite3.connect(":memory:")) as db:
                db.executescript(Path("control_tower/schema.sql").read_text(encoding="utf-8"))
                report = dict(base, selected_model=model, challenger_provenance={"test": True})
                with patch("control_tower.forecasting.load_history", return_value=(weeks[-1] + 6 * DAY, weeks, history)), \
                     patch("control_tower.forecasting.evaluate_forecasts", return_value=(report, rows, widths)):
                    published_report, _, published = publish_forecasts(db, challengers=True)
                self.assertEqual(len(published), 52)
                self.assertEqual(db.execute("SELECT model_name FROM forecast_version").fetchone()[0], model)
                self.assertTrue(all(0 <= row["lower_packs"] <= row["forecast_packs"] <= row["upper_packs"] for row in published))

    def test_seasonal_smoothing_learns_annual_pattern(self):
        values = [100 + 20 * math.sin(math.tau * i / 52) for i in range(156)]
        result = predict("HOLT_WINTERS_DAMPED", {("S", "M"): values[:130]}, 26)["S", "M"]
        self.assertLess(sum(abs(a - b) for a, b in zip(values[130:], result)) / 26, 1.0)
        with self.assertRaisesRegex(ValueError, "104 training weeks"):
            predict("HOLT_WINTERS_DAMPED", {("S", "M"): values[:52]}, 26)
        with self.assertRaisesRegex(ValueError, "156 weeks"):
            evaluate_forecasts({("S", "M"): values[:104]},
                               [date(2024, 1, 1) + i * WEEK for i in range(104)], challengers=True)
