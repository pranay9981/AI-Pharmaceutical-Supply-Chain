import sqlite3
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest.mock import patch

from control_tower.forecast_calibration import insert_forecast, interval_metrics, prepare_calibration
from control_tower.inventory import WEEK


class CalibrationTests(unittest.TestCase):
    def test_two_completed_windows_and_no_evaluation_leakage(self):
        history = {("S", "M"): list(range(1, 209))}
        weeks = [date(2022, 11, 7) + i * WEEK for i in range(208)]
        def naive(model, values, horizon):
            return {p: [v[-1]] * horizon for p, v in values.items()}
        with patch("control_tower.forecast_calibration.predict", side_effect=naive), \
             patch("control_tower.forecast_calibration.provenance", return_value={}):
            report, rows, widths = prepare_calibration(history, weeks)
            changed = {p: v[:182] + [9999] * 26 for p, v in history.items()}
            _, altered, _ = prepare_calibration(changed, weeks)
        self.assertEqual(len(rows), 78)
        self.assertEqual(len(report["folds"]), 3)
        # Errors 1..26 repeated twice: 48th order statistic is 24.
        self.assertEqual(widths["S", "M"], 24)
        self.assertGreaterEqual(report["new"]["coverage"], 24 / 26)
        self.assertEqual([{k: v for k, v in r.items() if k != "actual_packs"} for r in rows],
                         [{k: v for k, v in r.items() if k != "actual_packs"} for r in altered])

    def test_interval_score_penalizes_misses_and_width(self):
        metrics = interval_metrics([{"actual_packs": 13, "x_lower": 0, "x_upper": 10}], "x_")
        self.assertEqual(metrics["coverage"], 0)
        self.assertEqual(metrics["mean_interval_score"], 70)

    def test_publication_is_additive_and_failure_rolls_back(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript(Path("control_tower/schema.sql").read_text(encoding="utf-8"))
            db.executescript(Path("examples/week_02_sample.sql").read_text(encoding="utf-8"))
            db.execute("PRAGMA foreign_keys=ON")
            old = ("ORIGINAL", "2026-11-01", "2026-11-01", "REGRESSION", "1")
            new = ("CANDIDATE", "2026-11-01", "2026-11-01", "ARIMA", "cal-1")
            def row(version, value):
                return (version, "DEMO-SKU-10", "DEMO-MKT-01", "2026-11-02", value, 0, 200)
            with db:
                insert_forecast(db, old, [row("ORIGINAL", 100)])
            before = db.execute("SELECT * FROM demand_forecast").fetchall()
            with db:
                insert_forecast(db, new, [row("CANDIDATE", 110)])
            self.assertEqual(before, db.execute("SELECT * FROM demand_forecast WHERE forecast_version_id!='CANDIDATE'").fetchall())
            with self.assertRaises(sqlite3.IntegrityError), db:
                insert_forecast(db, ("BROKEN", *new[1:]), [row("BROKEN", -1)])
            self.assertIsNone(db.execute("SELECT * FROM forecast_version WHERE forecast_version_id='BROKEN'").fetchone())
            with self.assertRaises(sqlite3.IntegrityError), db:
                insert_forecast(db, new, [row("CANDIDATE", 120)])
            self.assertEqual(db.execute("SELECT count(*) FROM forecast_version").fetchone()[0], 3)
