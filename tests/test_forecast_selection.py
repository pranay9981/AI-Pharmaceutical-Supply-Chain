import sqlite3
import unittest
from contextlib import closing
from datetime import date, timedelta

from control_tower.database import SAMPLE, SCHEMA
from control_tower.forecast_selection import selected_forecast_id, select_forecast
from control_tower.projections import demand_series


class ForecastSelectionTests(unittest.TestCase):
    def database(self, legacy=False):
        db = self.enterContext(closing(sqlite3.connect(":memory:")))
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        schema = SCHEMA.read_text(encoding="utf-8")
        if legacy:
            schema = schema.replace("    default_forecast_version_id TEXT REFERENCES forecast_version(forecast_version_id),\n", "")
        db.executescript(schema)
        db.execute("INSERT INTO dataset (singleton,dataset_version) VALUES (1,'test')")
        db.executescript(SAMPLE.read_text(encoding="utf-8"))
        for version, packs in (("A-ARIMA", 90), ("Z-REGRESSION", 100)):
            db.execute("INSERT INTO forecast_version VALUES (?, '2026-11-01', '2026-11-01', ?, 'test')", (version, version))
            db.executemany("""INSERT INTO demand_forecast
                (forecast_version_id,sku_id,market_id,week_start,forecast_packs,lower_packs,upper_packs)
                VALUES (?,?,?,?,?,0,200)""", [(version, sku, market, (date(2026,11,2) + timedelta(weeks=i)).isoformat(), packs)
                    for sku,market in db.execute("SELECT sku_id,market_id FROM sku_market").fetchall() for i in range(26)])
        db.commit()
        return db

    def test_selection_overrides_sort_order_and_explicit_argument_overrides_selection(self):
        db = self.database()
        cutoff = date(2026, 11, 1)
        self.assertEqual(demand_series(db, cutoff, None, None)[1]["forecast_version_id"], "Z-REGRESSION")
        with db:
            select_forecast(db, "A-ARIMA")
        self.assertEqual(demand_series(db, cutoff, None, None)[1]["forecast_version_id"], "A-ARIMA")
        self.assertEqual(demand_series(db, cutoff, "Z-REGRESSION", None)[1]["forecast_version_id"], "Z-REGRESSION")
        with self.assertRaisesRegex(ValueError, "unavailable"):
            demand_series(db, date(2026,10,31), None, None)

    def test_legacy_selection_migrates_metadata_without_changing_forecast_rows(self):
        db = self.database(legacy=True)
        self.assertIsNone(selected_forecast_id(db))
        before = [tuple(r) for r in db.execute("SELECT * FROM demand_forecast")]
        with db:
            select_forecast(db, "A-ARIMA")
        self.assertEqual(selected_forecast_id(db), "A-ARIMA")
        self.assertEqual(before, [tuple(r) for r in db.execute("SELECT * FROM demand_forecast")])
        self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def test_incomplete_or_missing_forecast_cannot_replace_selection(self):
        db = self.database()
        with db:
            select_forecast(db, "Z-REGRESSION")
            db.execute("DELETE FROM demand_forecast WHERE forecast_version_id='A-ARIMA' AND sku_id='DEMO-SKU-30'")
        with self.assertRaisesRegex(ValueError, "every served pair"), db:
            select_forecast(db, "A-ARIMA")
        with self.assertRaisesRegex(ValueError, "unavailable"), db:
            select_forecast(db, "MISSING")
        self.assertEqual(selected_forecast_id(db), "Z-REGRESSION")
