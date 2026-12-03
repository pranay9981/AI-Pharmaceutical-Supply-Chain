import sqlite3
import unittest
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from control_tower.database import SAMPLE, SCHEMA
from control_tower.inventory import Lot, project_pair
from control_tower.risk_reporting import generate_risk_release, risk_html
from control_tower.risks import assess_risks, band, demand_anomaly, recovery, uncertainty, urgency


def fixture():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA.read_text(encoding="utf-8"))
    db.execute("INSERT INTO dataset(singleton,dataset_version) VALUES(1,'risk-test')")
    db.executescript(SAMPLE.read_text(encoding="utf-8"))
    # The legacy benchmark begins Nov 9. Fill Nov 2 explicitly for strict horizon checks.
    db.execute("INSERT INTO demand_forecast VALUES('DEMO-FCST-01','DEMO-SKU-10','DEMO-MKT-01','2026-11-02',0,0,0,NULL,NULL)")
    for i in range(2, 9):
        week = date(2026, 10, 26) - timedelta(weeks=i)
        db.execute("INSERT INTO demand_history(sku_id,market_id,week_start,demand_packs,fulfilled_packs,event_type) VALUES('DEMO-SKU-10','DEMO-MKT-01',?,100,100,'NONE')", (week.isoformat(),))
    return db


class RiskPolicyTests(unittest.TestCase):
    def test_thresholds_and_zero_demand_uncertainty(self):
        self.assertEqual([urgency(d) for d in (0, 7, 8, 14, 15, 28, 29, 56, 57)],
                         [100, 100, 80, 80, 60, 60, 40, 40, 20])
        self.assertEqual([band(s) for s in (0, 24.99, 25, 49.99, 50, 74.99, 75, 100)],
                         ['LOW', 'LOW', 'MEDIUM', 'MEDIUM', 'HIGH', 'HIGH', 'CRITICAL', 'CRITICAL'])
        self.assertEqual(uncertainty(dict(forecast_packs=100, lower_packs=80, upper_packs=120)), 40)
        self.assertEqual(uncertainty(dict(forecast_packs=0, lower_packs=0, upper_packs=0)), 0)
        self.assertEqual(uncertainty(dict(forecast_packs=0, lower_packs=0, upper_packs=5)), 100)
        self.assertIsNone(uncertainty(dict(override_packs=100)))
        self.assertIsNone(uncertainty(None))

    def test_recovery_requires_two_healthy_weeks_and_does_not_invent_future(self):
        rows = [dict(week_start=date(2026, 11, 2) + timedelta(weeks=i),
                     safety_stock_breach=bad, unserved_packs=0)
                for i, bad in enumerate((True, False, True, False, False))]
        result = recovery(rows, 0)
        self.assertEqual(result['days'], 21)
        self.assertEqual(result['component'], 75)
        self.assertEqual(result['recovered_week'], date(2026, 11, 23))
        self.assertEqual(recovery(rows[:-1], 0)['status'], 'not_observed_in_horizon')
        self.assertEqual(recovery(rows[-2:], 0)['component'], 0)

    def test_anomaly_strict_threshold_zero_median_missing_and_future(self):
        weeks = [date(2026, 10, 26) - timedelta(weeks=i) for i in range(8, -1, -1)]
        rows = [dict(week_start=w.isoformat(), demand_packs=100) for w in weeks]
        rows[-1]['demand_packs'] = 130
        self.assertFalse(demand_anomaly(rows, date(2026, 11, 1))['flagged'])
        rows[-1]['demand_packs'] = 131
        self.assertTrue(demand_anomaly(rows, date(2026, 11, 1))['flagged'])
        rows[-1]['demand_packs'] = 70
        self.assertFalse(demand_anomaly(rows, date(2026, 11, 1))['flagged'])
        rows[-1]['demand_packs'] = 69
        self.assertTrue(demand_anomaly(rows, date(2026, 11, 1))['flagged'])
        self.assertEqual(demand_anomaly(rows[1:], date(2026, 11, 1))['status'], 'not_assessed')
        for r in rows:
            r['demand_packs'] = 0
        self.assertFalse(demand_anomaly(rows, date(2026, 11, 1))['flagged'])
        rows[-1]['demand_packs'] = 1
        expected = demand_anomaly(rows, date(2026, 11, 1))
        rows.append(dict(week_start='2026-11-02', demand_packs=999999))
        self.assertEqual(demand_anomaly(rows, date(2026, 11, 1)), expected)

    def test_lot_expiry_shelf_life_rejected_receipt_and_consumed_stock(self):
        start = date(2026, 11, 2)
        demand = [(start, 0), (start + timedelta(weeks=1), 0)]
        stock = [Lot('expired', 10, start, date(2026, 11, 5)),
                 Lot('short', 20, start, date(2026, 11, 20))]
        rows = project_pair(demand, stock, [], 0, 14, include_evidence=True)['weeks']
        self.assertEqual([(e['source_id'], e['reason']) for e in rows[0]['expiry_exposures']],
                         [('expired', 'EXPIRED'), ('short', 'SHELF_LIFE_INELIGIBLE')])
        self.assertEqual(rows[0]['ineligible_packs'], 30)
        self.assertEqual(rows[1]['expiry_exposures'], [])
        receipt = Lot('receipt', 25, start, date(2026, 11, 10))
        row = project_pair(demand, [], [receipt], 0, 14, include_evidence=True)['weeks'][0]
        self.assertTrue(row['expiry_exposures'][0]['rejected_receipt'])
        self.assertEqual(row['receipt_packs'], 0)
        stock = [Lot('consumed', 10, start, date(2026, 11, 12))]
        rows = project_pair([(start, 10), (start + timedelta(weeks=1), 0)], stock, [], 0, 0,
                            include_evidence=True)['weeks']
        self.assertFalse(any(r['expiry_exposures'] for r in rows))


class RiskAssessmentTests(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(closing(fixture()))

    def assess(self, **options):
        return assess_risks(self.db, weeks=4, **options)

    def test_benchmark_score_evidence_and_read_only_behavior(self):
        before = '\n'.join(self.db.iterdump())
        report = self.assess()
        alert = next(a for a in report['alerts'] if a['scenario'] == 'delayed' and a['risk_type'] == 'STOCKOUT')
        self.assertEqual(alert['detail']['unserved_packs'], 40)
        self.assertEqual(alert['detail']['additional_unserved_vs_baseline'], 40)
        self.assertEqual(alert['components']['shortage_severity'], 40)
        self.assertEqual(alert['components']['timing_severity'], 60)
        self.assertEqual(alert['components']['forecast_uncertainty'], 20)
        self.assertEqual(alert['components']['recovery_difficulty'], 100)  # Only one healthy week before horizon ends.
        self.assertEqual(alert['risk_score'], 66)  # 12+12+15+15+2+10
        self.assertEqual(alert['severity'], 'HIGH')
        self.assertEqual(alert['evidence']['scenario_purchase_order']['purchase_order_id'], 'DEMO-PO-01')
        shipment = alert['evidence']['shipment_comparison'][0]
        self.assertEqual(shipment['delayed']['finished_arrival_on'], date(2026, 11, 25))
        self.assertEqual(report['scenario_impacts'][0]['net_additional_unserved_packs'], 40)
        self.assertEqual(before, '\n'.join(self.db.iterdump()))
        self.assertFalse(self.db.execute('PRAGMA foreign_key_check').fetchall())

    def test_zero_delay_has_equal_alerts_and_no_incremental_shortage(self):
        report = self.assess(delay_days=0)
        self.assertEqual(report['counts_by_scenario']['baseline'], report['counts_by_scenario']['delayed'])
        self.assertFalse(any(a['risk_type'] == 'SUPPLIER_DELAY' for a in report['alerts']))
        self.assertTrue(all(i['net_additional_unserved_packs'] == 0 for i in report['scenario_impacts']))

    def test_expiry_and_anomaly_alerts_retain_exact_source_records(self):
        self.db.execute("UPDATE inventory_lot SET expiry_on='2026-11-05' WHERE lot_id='DEMO-LOT-FG'")
        self.db.execute("UPDATE demand_history SET demand_packs=140 WHERE week_start='2026-10-26'")
        report = self.assess()
        expiry = next(a for a in report['alerts'] if a['risk_type'] == 'EXPIRY')
        self.assertEqual(expiry['detail']['exposures'][0]['quantity_packs'], 160)
        self.assertEqual(expiry['detail']['exposures'][0]['reason'], 'EXPIRED')
        self.assertEqual(expiry['detail']['exposure_sources'][0]['id'], 'DEMO-LOT-FG')
        anomaly = next(a for a in report['alerts'] if a['risk_type'] == 'DEMAND_ANOMALY')
        self.assertEqual(anomaly['detail']['prior_median_packs'], 100)
        self.assertEqual(len(anomaly['evidence']['week_starts']), 9)
        self.assertEqual(anomaly['detail']['change_fraction'], 0.4)

    def test_short_delay_is_visible_without_claiming_production_or_shortage_effect(self):
        report = self.assess(delay_days=1)
        alert = next(a for a in report['alerts'] if a['risk_type'] == 'SUPPLIER_DELAY')
        self.assertFalse(alert['detail']['production_changed_vs_baseline'])
        self.assertFalse(alert['detail']['causes_additional_shortage_in_any_week'])

    def test_exact_safety_stock_is_not_a_breach(self):
        week = date(2026, 11, 2)
        stock = [Lot('lot', 100, week, date(2027, 1, 1))]
        result = project_pair([(week, 50)], stock, [], 50, 0)
        self.assertFalse(result['weeks'][0]['safety_stock_breach'])
        self.assertEqual(result['weeks'][0]['unserved_packs'], 0)

    def test_missing_interior_first_or_all_forecasts_are_not_assessed(self):
        for where in ("week_start='2026-11-16'", "week_start='2026-11-02'", '1=1'):
            with self.subTest(where=where):
                self.db.execute('SAVEPOINT omission')
                self.db.execute('DELETE FROM demand_forecast WHERE ' + where)
                report = self.assess()
                self.assertEqual(report['assessment_status'], 'incomplete')
                self.assertEqual(report['assessment_coverage']['assessed_pairs'], 0)
                self.assertTrue(any(i.get('sku_id') == 'DEMO-SKU-10' for i in report['issues']))
                self.assertFalse(any(a['risk_type'] == 'STOCKOUT' for a in report['alerts']))
                self.assertTrue(all(a['score_status'] == 'not_scored' for a in report['alerts']))
                self.db.execute('ROLLBACK TO omission')
                self.db.execute('RELEASE omission')

    def test_override_keeps_detection_but_does_not_invent_uncertainty(self):
        self.db.execute("UPDATE demand_forecast SET override_packs=forecast_packs, override_reason='test' WHERE week_start='2026-11-16'")
        report = self.assess()
        alert = next(a for a in report['alerts'] if a['risk_type'] == 'STOCKOUT')
        self.assertEqual(alert['score_status'], 'not_scored')
        self.assertIn('forecast_uncertainty', alert['missing_components'])
        self.assertEqual(report['assessment_status'], 'incomplete')

    def test_missing_forecast_version_never_silently_uses_seasonal_fallback(self):
        self.db.execute('DELETE FROM demand_forecast')
        self.db.execute('DELETE FROM forecast_version')
        report = self.assess()
        self.assertEqual(report['assessment_status'], 'incomplete')
        self.assertEqual(report['assessment_coverage']['assessed_pairs'], 0)
        self.assertIsNone(report['forecast']['forecast_version_id'])

    def test_html_exposes_missing_pair_scores_and_escaped_evidence_without_js(self):
        report = self.assess()
        report['alerts'][0]['detail']['test'] = '<script>alert(1)</script>'
        html = risk_html(report)
        self.assertIn('Incomplete assessment', html)
        self.assertIn('DEMO-SKU-30', html)
        self.assertIn('66.00', html)
        self.assertIn('Not assessed does not mean no shortage or no risk', html)
        self.assertIn('&lt;script&gt;', html)
        self.assertNotIn('<script', html)
        self.assertLess(html.index('Incomplete assessment'), html.index('class="alert"'))

    def test_release_is_reproducible_preserves_source_and_refuses_overwrite(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source.sqlite3'
            self.db.commit()
            with closing(sqlite3.connect(source)) as disk:
                self.db.backup(disk)
            before = source.read_bytes()
            for name in ('one', 'two'):
                generate_risk_release(source, root / name, weeks=4)
            for name in ('assessment.json', 'review.html', 'manifest.json'):
                self.assertEqual((root / 'one' / name).read_bytes(), (root / 'two' / name).read_bytes())
            self.assertEqual(source.read_bytes(), before)
            with self.assertRaises(FileExistsError):
                generate_risk_release(source, root / 'one', weeks=4)


if __name__ == '__main__':
    unittest.main()
