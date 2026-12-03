import json
import sqlite3
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from control_tower.database import SAMPLE, SCHEMA
from control_tower.dataset_export import DEFAULT_CONFIG
from control_tower.generator import load_config, populate
from control_tower.inventory import DAY, Lot, opening_inventory, project_pair
from control_tower.projections import compare_projections
from control_tower.reporting import assessment_notice, comparison_json, write_dashboard


def database():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA.read_text(encoding="utf-8"))
    db.execute("INSERT INTO dataset (singleton, dataset_version) VALUES (1, 'test')")
    return db


class FixtureProjectionTests(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(closing(database()))
        self.db.executescript(SAMPLE.read_text(encoding="utf-8"))

    def test_database_comparison_matches_independent_benchmark(self):
        expected = json.loads(SAMPLE.with_name("api_delay_benchmark.json").read_text())["expected"]
        report = json.loads(comparison_json(compare_projections(self.db)))
        self.assertEqual(report["demand_source"]["forecast_version_id"], "DEMO-FCST-01")
        self.assertEqual(report["unprojected_pairs"], [{"sku_id": "DEMO-SKU-30", "market_id": "DEMO-MKT-01"}])
        series = report["series"][0]
        shipment = report["changed_shipments"][0]
        order = report["material_evidence"][0]
        for scenario, receipt in (
            ("baseline", report["scenario"]["baseline_expected_material_receipt"]),
            ("delayed", report["scenario"]["expected_material_receipt"]),
        ):
            summary = series[scenario]
            actual = {
                "expected_material_receipt": receipt,
                "material_shortfall_on_planned_start_kg": order[scenario]["requirements"][0]["shortfall_on_planned_start"],
                "production_start": order[scenario]["production_start"],
                "finished_stock_arrival": shipment[scenario]["finished_arrival_on"],
                "ending_stock_units": [row["ending_packs"] for row in summary["weeks"]],
                "unserved_demand_units": [row["unserved_packs"] for row in summary["weeks"]],
                "first_safety_stock_breach_week": summary["first_safety_stock_breach_week"],
                "horizon_service_fraction": summary["service_fraction"],
                "recovery_week": summary["recovery_week"],
            }
            self.assertEqual(actual, expected[scenario])

    def test_capacity_can_prevent_an_otherwise_ready_delayed_run(self):
        self.db.execute("UPDATE capacity SET committed_hours=40 WHERE week_start='2026-11-16'")
        report = compare_projections(self.db)
        self.assertIsNone(report["material_evidence"][0]["delayed"]["production_start"])
        self.assertIsNone(report["changed_shipments"][0]["delayed"]["finished_arrival_on"])
        self.assertEqual(report["series"][0]["delayed"]["unserved_packs"], 140)

    def test_rejects_forecast_published_after_cutoff(self):
        with self.assertRaisesRegex(ValueError, "Forecast is unavailable"):
            compare_projections(self.db, as_of=date(2026, 10, 31), forecast_id="DEMO-FCST-01")

    def test_dashboard_embeds_rendered_results_without_script(self):
        report = compare_projections(self.db)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "comparison.html"
            write_dashboard(report, path)
            html = path.read_text(encoding="utf-8")
        self.assertNotIn("<script", html)
        self.assertIn("<details open>", html)
        self.assertIn("DEMO-SKU-10 / DEMO-MKT-01", html)
        self.assertIn("100% / 86.67%", html)
        self.assertIn('<td class="shortage">40</td>', html)
        self.assertIn("<polyline", html)
        self.assertIn('role="alert"', html)
        self.assertIn("Incomplete assessment: missing forecast data", html)
        self.assertIn("1 of 2 SKU-market pairs were assessed", html)
        self.assertIn("DEMO-SKU-30 / DEMO-MKT-01", html)
        self.assertIn("Not assessed does not mean no shortage or no risk", html)
        self.assertLess(html.index('id="assessment-warning-title"'), html.index('<details'))
        self.assertEqual(report["assessment_coverage"], {
            "status": "incomplete", "expected_pairs": 2, "assessed_pairs": 1, "unassessed_pairs": 1})

    def test_partly_missing_forecast_week_fails_instead_of_claiming_complete(self):
        self.db.execute("DELETE FROM demand_forecast WHERE week_start='2026-11-16'")
        with self.assertRaisesRegex(ValueError, "Missing demand"):
            compare_projections(self.db)

    def test_no_forecast_rows_fails_instead_of_showing_no_risk(self):
        self.db.execute("DELETE FROM demand_forecast")
        with self.assertRaisesRegex(ValueError, "no demand"):
            compare_projections(self.db)


class ExpandedProjectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = database()
        cls.addClassCleanup(cls.db.close)
        populate(cls.db, load_config(DEFAULT_CONFIG))

    def test_default_delay_boundary_and_isolation(self):
        for days, start in (
            (0, date(2026, 11, 9)), (6, date(2026, 11, 9)), (7, date(2026, 11, 10)),
            (10, date(2026, 11, 13)), (14, date(2026, 11, 17)),
        ):
            with self.subTest(days=days):
                result = compare_projections(self.db, delay_days=days)
                self.assertEqual(len(result["series"]), 16)
                self.assertEqual(result["assessment_coverage"], {
                    "status": "complete", "expected_pairs": 16, "assessed_pairs": 16, "unassessed_pairs": 0})
                self.assertIn("All 16 SKU-market pairs were assessed", assessment_notice(result))
                self.assertNotIn('role="alert"', assessment_notice(result))
                self.assertEqual(result["demand_source"]["model_name"], "SEASONAL_NAIVE_WEEK_4")
                self.assertEqual(result["material_evidence"][0]["delayed"]["production_start"], start)
                self.assertEqual(len(result["changed_shipments"]), int(days >= 7))
                for item in result["series"]:
                    if days <= 6 or not item["directly_linked"]:
                        self.assertEqual(item["baseline"], item["delayed"])
                    for scenario in ("baseline", "delayed"):
                        for row in item[scenario]["weeks"]:
                            self.assertAlmostEqual(
                                row["opening_packs"] + row["receipt_packs"] - row["ineligible_packs"]
                                - row["fulfilled_packs"], row["ending_packs"],
                            )
        self.assertEqual(result["series"][0]["delayed"]["unserved_packs"], 11)
        self.assertEqual(result["changed_shipments"][0]["delayed"]["receipt_packs"], 111)

    def test_alternate_po_traces_to_different_sku_and_market(self):
        result = compare_projections(self.db, po_id="PO-P03-SKU-30-MKT-08-MAT-06", delay_days=10)
        linked = [(row["sku_id"], row["market_id"]) for row in result["series"] if row["directly_linked"]]
        self.assertEqual(linked, [("SKU-30", "MKT-08")])
        self.assertEqual(result["changed_shipments"][0]["delayed"]["market_id"], "MKT-08")

    def test_opening_uses_latest_per_lot_instead_of_exact_cutoff_only(self):
        cutoff = date(2026, 11, 1)
        raw, _ = opening_inventory(self.db, cutoff)
        lots = [lot for (_, material), values in raw.items() if material == "MAT-03"
                for lot in values if lot.eligible(cutoff)]
        self.assertAlmostEqual(sum(lot.quantity for lot in lots), 116.585)


class InventoryTests(unittest.TestCase):
    def test_fefo_expiry_and_minimum_shelf_life(self):
        first = date(2026, 11, 2)
        stock = [Lot("long", 12, first, first + 60 * DAY), Lot("short", 8, first, first + 12 * DAY)]
        incoming = [Lot("shelf-ineligible", 7, first + DAY, first + 2 * DAY),
                    Lot("expires-in-week", 4, first + 7 * DAY, first + 11 * DAY)]
        result = project_pair([(first, 6), (first + 7 * DAY, 13)], stock, incoming, 5, 3)
        week_one, week_two = result["weeks"]
        self.assertEqual((week_one["ending_packs"], week_two["opening_packs"]), (14, 14))
        self.assertEqual((week_two["receipt_packs"], week_two["ineligible_packs"]), (4, 6))
        self.assertEqual((week_two["fulfilled_packs"], week_two["unserved_packs"]), (12, 1))
        self.assertEqual(result["first_stockout_week"], first + 7 * DAY)
        self.assertEqual([lot.quantity for lot in stock], [12, 8])
