import csv
import hashlib
import json
import tempfile
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path

from control_tower.database import connect_database, initialize_database
from control_tower.dataset_export import DEFAULT_CONFIG
from control_tower.forecast_release import generate_forecast_release
from control_tower.forecasting import errors, evaluate_forecasts, load_history, seasonal_features, seasonal_trend
from control_tower.generator import load_config, populate
from control_tower.inventory import WEEK
from control_tower.projections import compare_projections


class ForecastTests(unittest.TestCase):
    def test_trend_and_seasonality_extrapolate_known_signal(self):
        values = [sum(a * b for a, b in zip((115, 9, 16, -6), seasonal_features(index)))
                  for index in range(78 + 26)]
        for actual, predicted in zip(values[78:], seasonal_trend(values[:78], 26), strict=True):
            self.assertAlmostEqual(actual, predicted, places=9)
        self.assertEqual(errors([10, 30], [13, 29])["wape"], 0.10)
        self.assertEqual(errors([10, 30], [13, 29])["bias"], 0.05)
        self.assertIsNone(errors([0, 0], [0, 0])["wape"])

    def test_changing_holdout_actuals_cannot_change_selection_or_holdout_predictions(self):
        weeks = [date(2024, 11, 4) + index * WEEK for index in range(104)]
        pair = ("SKU", "MARKET")
        original = [120 + index // 5 + round(10 * seasonal_features(index)[2]) for index in range(104)]
        changed = [*original[:78], *[500 - value for value in original[78:]]]
        base_report, base_rows, base_widths = evaluate_forecasts({pair: original}, weeks)
        new_report, new_rows, new_widths = evaluate_forecasts({pair: changed}, weeks)
        self.assertEqual(base_report["selected_model"], new_report["selected_model"])
        self.assertEqual(base_report["validation"], new_report["validation"])
        self.assertEqual(base_widths, new_widths)
        self.assertNotEqual(base_report["holdout"], new_report["holdout"])
        self.assertEqual(
            [{k: v for k, v in row.items() if k != "actual_packs"} for row in base_rows],
            [{k: v for k, v in row.items() if k != "actual_packs"} for row in new_rows],
        )

    def test_expanded_history_is_used_without_holdout_leakage(self):
        weeks = [date(2022, 11, 7) + index * WEEK for index in range(208)]
        pair = ("SKU", "MARKET")
        history = [100 + index * 0.1 + 10 * seasonal_features(index)[2] for index in range(208)]
        report, rows, widths = evaluate_forecasts({pair: history}, weeks)
        changed = history[:182] + [500] * 26
        other, other_rows, other_widths = evaluate_forecasts({pair: changed}, weeks)
        self.assertEqual(report["splits"]["training"]["last_week"], weeks[155].isoformat())
        self.assertEqual(rows[0]["week_start"], weeks[182].isoformat())
        self.assertEqual(report["selected_model"], other["selected_model"])
        self.assertEqual(widths, other_widths)
        self.assertEqual([{k: v for k, v in row.items() if k != "actual_packs"} for row in rows],
                         [{k: v for k, v in row.items() if k != "actual_packs"} for row in other_rows])

    def test_release_uses_persisted_forecast_and_preserves_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source.sqlite3", root / "release"
            initialize_database(source)
            with closing(connect_database(source)) as db, db:
                populate(db, load_config(DEFAULT_CONFIG))
            before = hashlib.sha256(source.read_bytes()).hexdigest()
            report = generate_forecast_release(source, output)
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), before)
            self.assertEqual(report, json.loads((output / "forecast_evaluation.json").read_text(encoding="utf-8")))
            self.assertEqual(report["forecast_rows"], 416)
            self.assertEqual(report["selected_model"], min(report["validation"], key=lambda k: report["validation"][k]["wape"]))
            self.assertIn(report["forecast_version_id"],
                          (output / "api_delay_comparison.html").read_text(encoding="utf-8"))
            with (output / "holdout_predictions.csv").open(encoding="utf-8", newline="") as stream:
                self.assertEqual(len(list(csv.DictReader(stream))), 416)
            with closing(connect_database(output / "control_tower.sqlite3", read_only=True)) as db:
                published = db.execute("SELECT * FROM demand_forecast ORDER BY sku_id, market_id, week_start").fetchall()
                self.assertEqual(len(published), 416)
                self.assertTrue(all(0 <= row["lower_packs"] <= row["forecast_packs"] <= row["upper_packs"]
                                    for row in published))
                comparison = compare_projections(db, forecast_id=report["forecast_version_id"])
                self.assertEqual(comparison["demand_source"]["forecast_version_id"], report["forecast_version_id"])
                first = comparison["series"][0]
                self.assertEqual(first["baseline"]["weeks"][0]["demand_packs"], published[0]["forecast_packs"])
                for pair in comparison["series"]:
                    self.assertEqual([row["demand_packs"] for row in pair["baseline"]["weeks"]],
                                     [row["demand_packs"] for row in pair["delayed"]["weeks"]])
                with self.assertRaisesRegex(ValueError, "104 consecutive"):
                    load_history(db, date(2026, 10, 31))
            with self.assertRaises(FileExistsError):
                generate_forecast_release(source, output)
