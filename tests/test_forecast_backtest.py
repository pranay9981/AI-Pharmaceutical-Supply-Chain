import unittest
from datetime import date

from control_tower.forecast_backtest import rolling_evaluation
from control_tower.inventory import WEEK


class RollingEvaluationTests(unittest.TestCase):
    def fixture(self):
        weeks = [date(2022, 11, 7) + i * WEEK for i in range(208)]
        return {("S", "M"): list(range(1, 209))}, weeks

    def test_disjoint_folds_and_independent_metric_reconciliation(self):
        history, weeks = self.fixture()
        report, rows = rolling_evaluation(history, weeks, models=("NAIVE",))
        self.assertEqual([f["training_weeks"] for f in report["folds"]], [130, 156, 182])
        self.assertEqual(len(rows), 78)
        self.assertEqual(len({r["week_start"] for r in rows}), 78)
        # Linear demand: naive errors are 1..26 in every fold. Calibration width is 25.
        self.assertAlmostEqual(report["aggregate"]["NAIVE"]["mae_packs"], 13.5)
        self.assertAlmostEqual(report["aggregate"]["NAIVE"]["interval_coverage"], 25 / 26)
        self.assertAlmostEqual(report["aggregate"]["NAIVE"]["wape"], 3 * sum(range(1, 27)) / sum(range(131, 209)))
        self.assertTrue(all(r["upper_packs"] - r["forecast_packs"] == 25 for r in rows))

    def test_last_fold_actuals_cannot_change_forecasts_or_intervals(self):
        history, weeks = self.fixture()
        _, original = rolling_evaluation(history, weeks, models=("NAIVE", "SEASONAL_TREND_REGRESSION"))
        changed = {pair: values[:182] + [9000] * 26 for pair, values in history.items()}
        _, other = rolling_evaluation(changed, weeks, models=("NAIVE", "SEASONAL_TREND_REGRESSION"))
        self.assertEqual([{k: v for k, v in row.items() if k != "actual_packs"} for row in original],
                         [{k: v for k, v in row.items() if k != "actual_packs"} for row in other])

    def test_insufficient_or_misaligned_history_is_rejected(self):
        history, weeks = self.fixture()
        with self.assertRaisesRegex(ValueError, "156 weeks"):
            rolling_evaluation({p: v[:130] for p, v in history.items()}, weeks[:130], models=("NAIVE",))
        weeks[-1] += WEEK
        with self.assertRaisesRegex(ValueError, "consecutive"):
            rolling_evaluation(history, weeks, models=("NAIVE",))
