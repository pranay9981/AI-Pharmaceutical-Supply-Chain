"""Validate and export a fresh Week 3 SQLite and CSV dataset."""

import csv
import hashlib
import json
from contextlib import ExitStack, closing
from pathlib import Path

from .database import DISCLAIMER, connect_database, initialize_database
from .generator import load_config, populate

VERSION = "week_03_v1"
DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "examples" / "week_03_config.json"
DEFAULT_OUTPUT = Path("data/output") / VERSION

# Each query returns the number of violations. Run before exporting any tables.
CHECKS = {
    "material_requirements_have_sufficient_eligible_baseline_procurement": """
        SELECT count(*) FROM material_requirement r
        JOIN bill_of_material bom USING (sku_id, material_id)
        JOIN material m USING (material_id)
        JOIN production_order o USING (production_order_id)
        LEFT JOIN requirement_purchase_order link USING (requirement_id)
        LEFT JOIN purchase_order p ON p.purchase_order_id = link.purchase_order_id
        LEFT JOIN supplier_material sm ON sm.supplier_id = p.supplier_id AND sm.material_id = p.material_id
        WHERE p.purchase_order_id IS NULL OR p.status = 'CANCELLED'
           OR r.need_on != o.planned_start_on
           OR abs(r.required_quantity - round(o.planned_quantity_packs * bom.quantity_per_batch
                               / bom.batch_size_packs * (1 + bom.scrap_factor_pct / 100), 3)) > 0.00001
           OR p.quantity_ordered < max(r.required_quantity, sm.minimum_order_quantity)
           OR (o.status = 'COMPLETED' AND p.quantity_received < r.required_quantity)
           OR julianday(p.planned_delivery_on) - julianday(p.ordered_on) != sm.lead_time_days
           OR date(coalesce(p.actual_receipt_on, p.expected_delivery_on),
                   printf('+%d days', m.inspection_days)) > r.need_on
    """,
    "capacity_reconciles_with_orders": """
        WITH committed AS (
            SELECT line_id, planned_start_on AS week_start, sum(planned_hours) AS hours
            FROM production_order GROUP BY line_id, planned_start_on
        )
        SELECT count(*) FROM committed o LEFT JOIN capacity c USING (line_id, week_start)
        WHERE c.line_id IS NULL OR c.committed_hours != o.hours
           OR c.committed_hours > c.net_available_hours
    """,
    "batches_reconcile_with_production": """
        SELECT count(*) FROM production_order o LEFT JOIN batch b USING (production_order_id)
        JOIN sku s ON s.sku_id = o.sku_id
        WHERE b.batch_id IS NULL OR b.planned_release_on < o.planned_completion_on
           OR b.planned_quantity_packs > o.planned_quantity_packs
           OR julianday(b.expiry_on) - julianday(o.planned_completion_on) != s.shelf_life_days
           OR (o.status = 'COMPLETED' AND
               (b.quality_status != 'RELEASED' OR b.manufactured_on != o.actual_completion_on
                OR b.released_quantity_packs != o.actual_quantity_packs))
    """,
    "shipments_reconcile_with_release_route_and_upstream_receipt": """
        SELECT count(*) FROM shipment s
        JOIN batch b USING (batch_id) JOIN route r USING (route_id)
        JOIN location origin ON origin.location_id = s.origin_id
        JOIN location destination ON destination.location_id = s.destination_id
        LEFT JOIN sku_market sm ON sm.market_id = s.destination_id AND sm.sku_id = b.sku_id
        LEFT JOIN shipment upstream ON upstream.shipment_id = s.prior_shipment_id
        WHERE julianday(s.expected_arrival_on) - julianday(s.planned_dispatch_on) != r.transit_days
           OR (s.actual_arrival_on IS NOT NULL AND
               (julianday(s.actual_arrival_on) - julianday(s.actual_dispatch_on) != r.transit_days
                OR s.received_quantity_packs != s.shipped_quantity_packs
                OR s.shipped_quantity_packs != s.planned_quantity_packs))
           OR (origin.kind = 'PLANT' AND
               (destination.kind != 'DC' OR s.origin_id != b.plant_id OR upstream.shipment_id IS NOT NULL
                OR s.planned_dispatch_on < b.planned_release_on
                OR s.planned_quantity_packs != b.planned_quantity_packs
                OR (s.actual_dispatch_on IS NOT NULL AND (b.actual_release_on IS NULL
                    OR s.actual_dispatch_on < b.actual_release_on
                    OR s.shipped_quantity_packs != b.released_quantity_packs))))
           OR (origin.kind = 'DC' AND
               (destination.kind != 'MARKET' OR upstream.shipment_id IS NULL OR sm.market_id IS NULL
                OR s.planned_dispatch_on < upstream.expected_arrival_on
                OR s.planned_quantity_packs != upstream.planned_quantity_packs
                OR julianday(s.expected_arrival_on) + sm.minimum_remaining_shelf_life_days > julianday(b.expiry_on)
                OR (s.actual_dispatch_on IS NOT NULL AND (upstream.actual_arrival_on IS NULL
                    OR s.actual_dispatch_on < upstream.actual_arrival_on
                    OR s.shipped_quantity_packs != upstream.received_quantity_packs))))
    """,
    "market_stock_reconciles_with_receipts_and_fulfilment": """
        WITH balances AS (
            SELECT l.sku_id, i.location_id AS market_id, i.snapshot_on, sum(i.on_hand) AS closing
            FROM inventory_snapshot i JOIN inventory_lot l USING (lot_id)
            WHERE l.sku_id IS NOT NULL
            GROUP BY l.sku_id, i.location_id, i.snapshot_on
        ), receipts AS (
            SELECT b.sku_id, s.destination_id AS market_id, s.actual_arrival_on, sum(s.received_quantity_packs) AS packs
            FROM shipment s JOIN batch b USING (batch_id) JOIN market m ON m.market_id = s.destination_id
            WHERE s.actual_arrival_on IS NOT NULL GROUP BY b.sku_id, s.destination_id, s.actual_arrival_on
        )
        SELECT count(*) FROM demand_history d
        LEFT JOIN balances cur ON cur.sku_id = d.sku_id AND cur.market_id = d.market_id
            AND cur.snapshot_on = date(d.week_start, '+6 days')
        LEFT JOIN balances prev ON prev.sku_id = d.sku_id AND prev.market_id = d.market_id
            AND prev.snapshot_on = date(d.week_start, '-1 days')
        LEFT JOIN receipts r ON r.sku_id = d.sku_id AND r.market_id = d.market_id
            AND r.actual_arrival_on = date(d.week_start, '+6 days')
        WHERE cur.closing IS NULL OR r.packs IS NULL
           OR cur.closing != coalesce(prev.closing, 0) + r.packs - d.fulfilled_packs
    """,
    "raw_stock_reconciles_with_receipts_and_consumption": """
        SELECT count(*) FROM purchase_order p
        JOIN requirement_purchase_order link USING (purchase_order_id)
        JOIN material_requirement r USING (requirement_id)
        JOIN production_order o USING (production_order_id)
        LEFT JOIN inventory_lot l ON l.purchase_order_id = p.purchase_order_id
        LEFT JOIN inventory_snapshot opening ON opening.lot_id = l.lot_id
            AND opening.location_id = p.plant_id AND opening.snapshot_on = date(r.need_on, '-1 days')
        LEFT JOIN inventory_snapshot closing ON closing.lot_id = l.lot_id
            AND closing.location_id = p.plant_id AND closing.snapshot_on = date(r.need_on, '+6 days')
        WHERE p.status = 'RECEIVED' AND (opening.on_hand IS NULL OR opening.on_hand != p.quantity_received
            OR (o.status = 'COMPLETED' AND (closing.on_hand IS NULL
                OR abs(closing.on_hand - (opening.on_hand - r.required_quantity)) > 0.00001)))
    """,
    "delay_only_changes_the_selected_po": """
        SELECT count(*) FROM scenario_purchase_order v JOIN purchase_order p USING (purchase_order_id)
        JOIN api_receipt_delay d ON d.scenario_id = 'API-DELAY'
        WHERE v.original_expected_delivery_on != p.expected_delivery_on
           OR (v.scenario_id = 'BASELINE' OR v.purchase_order_id != d.purchase_order_id)
              AND (v.delay_days != 0 OR v.scenario_expected_delivery_on != p.expected_delivery_on)
    """,
}


def validate(db, config, truth):
    checks = {name: db.execute(sql).fetchone()[0] for name, sql in CHECKS.items()}
    checks["sqlite_integrity"] = sum(row[0] != "ok" for row in db.execute("PRAGMA integrity_check"))
    checks["foreign_keys"] = sum(1 for _ in db.execute("PRAGMA foreign_key_check"))
    for table, count in (
        ("product", 1), ("sku", len(config["skus"])), ("material", 10),
        ("supplier", config["suppliers"]), ("market", config["markets"]),
        ("sku_market", config["markets"] * len(config["skus"])),
        ("scenario", 2), ("api_receipt_delay", 1),
    ):
        checks[f"{table}_count"] = abs(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] - count)

    for kind, count in (("PLANT", config["plants"]), ("DC", config["distribution_centres"]),
                        ("MARKET", config["markets"])):
        actual = db.execute("SELECT count(*) FROM location WHERE kind = ?", (kind,)).fetchone()[0]
        checks[f"{kind.lower()}_count"] = abs(actual - count)
    for name, query, expected in (
        ("plants", "SELECT count(DISTINCT plant_id) FROM market_supply_trace", config["plants"]),
        ("dcs", "SELECT count(DISTINCT origin_id) FROM shipment WHERE prior_shipment_id IS NOT NULL",
         config["distribution_centres"]),
        ("markets", "SELECT count(DISTINCT market_id) FROM market_supply_trace", config["markets"]),
        ("materials", "SELECT count(DISTINCT material_id) FROM market_supply_trace", 10),
        ("suppliers", "SELECT count(DISTINCT supplier_id) FROM market_supply_trace", config["suppliers"]),
    ):
        checks[f"trace_coverage_{name}"] = abs(db.execute(query).fetchone()[0] - expected)

    checks["weekly_history_per_served_pair"] = db.execute("""
        SELECT count(*) FROM (
            SELECT sm.sku_id, sm.market_id FROM sku_market sm
            LEFT JOIN demand_history d USING (sku_id, market_id)
            GROUP BY sm.sku_id, sm.market_id
            HAVING count(d.week_start) != ?
                OR min(d.week_start) != date(?, printf('-%d days', ? * 7))
                OR max(d.week_start) != date(?, '-7 days')
        )
    """, (config["history_weeks"], config["first_planning_week"],
          config["history_weeks"], config["first_planning_week"])).fetchone()[0]
    checks["planned_supply_per_served_pair"] = db.execute("""
        SELECT count(*) FROM (
            SELECT sm.sku_id, sm.market_id FROM sku_market sm
            LEFT JOIN (
                SELECT DISTINCT sku_id, market_id, shipment_id FROM market_supply_trace
            ) t USING (sku_id, market_id)
            LEFT JOIN shipment s ON s.shipment_id = t.shipment_id AND s.actual_arrival_on IS NULL
            GROUP BY sm.sku_id, sm.market_id
            HAVING count(s.shipment_id) != ? OR min(s.expected_arrival_on) != date(?, '+6 days')
                OR max(s.expected_arrival_on) != date(?, printf('+%d days', ? * 7 - 1))
        )
    """, (config["future_weeks"], config["first_planning_week"],
          config["first_planning_week"], config["future_weeks"])).fetchone()[0]
    actual = db.execute("""
        SELECT scenario_expected_delivery_on FROM scenario_purchase_order
        WHERE purchase_order_id = ? ORDER BY scenario_id
    """, (truth["purchase_order_id"],)).fetchall()
    checks["delay_matches_ground_truth"] = int(
        [row[0] for row in actual] != [truth["scenario_expected_receipt"], truth["baseline_expected_receipt"]]
    )
    failures = [f"{name} ({count})" for name, count in checks.items() if count]
    if failures:
        raise ValueError("Dataset validation failed: " + ", ".join(failures))
    return checks


def write_json(path, payload):
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def export_tables(db, output, rollback):
    csv_dir = output / "csv"
    csv_dir.mkdir()
    rollback.callback(csv_dir.rmdir)
    tables = db.execute("SELECT name FROM sqlite_schema WHERE type = 'table' ORDER BY name")
    counts = {}
    for (table,) in tables:
        primary_key = sorted((col["pk"], col["name"]) for col in db.execute(f"PRAGMA table_info({table})")
                             if col["pk"])
        order = ", ".join(column for _, column in primary_key)
        rows = db.execute(f"SELECT * FROM {table} ORDER BY {order}")
        path = csv_dir / f"{table}.csv"
        rollback.callback(path.unlink, missing_ok=True)
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(column[0] for column in rows.description)
            counts[table] = 0
            for row in rows:
                writer.writerow(row)
                counts[table] += 1
    return counts


def generate_dataset(config_path, output):
    config = load_config(config_path)
    # Claim a new directory atomically. Existing datasets are never opened for writing.
    output.mkdir(parents=True, exist_ok=False)
    database = output / "control_tower.sqlite3"
    with ExitStack() as rollback:
        rollback.callback(output.rmdir)
        rollback.callback(database.unlink, missing_ok=True)
        initialize_database(database)
        with closing(connect_database(database)) as db:
            with db:
                db.execute("UPDATE dataset SET dataset_version = ?, seed = ?", (VERSION, config["seed"]))
                truth = populate(db, config)
                checks = validate(db, config, truth)
            counts = export_tables(db, output, rollback)
            schema_version = db.execute("PRAGMA user_version").fetchone()[0]
            date_ranges = {}
            for table, column in (("demand_history", "week_start"), ("capacity", "week_start"),
                                  ("inventory_snapshot", "snapshot_on"), ("purchase_order", "expected_delivery_on"),
                                  ("shipment", "expected_arrival_on")):
                date_ranges[table] = list(db.execute(f"SELECT min({column}), max({column}) FROM {table}").fetchone())
        for name in ("scenario_ground_truth.json", "quality_report.json", "manifest.json"):
            rollback.callback((output / name).unlink, missing_ok=True)
        write_json(output / "scenario_ground_truth.json", {"disclaimer": DISCLAIMER, **truth})
        write_json(output / "quality_report.json", {
            "disclaimer": DISCLAIMER, "status": "passed", "violation_counts": checks,
        })
        write_json(output / "manifest.json", {
            "disclaimer": DISCLAIMER, "synthetic": True, "dataset_version": VERSION,
            "schema_version": schema_version, "seed": config["seed"], "configuration": config,
            "date_ranges": date_ranges, "row_counts": counts,
            "sha256": {file.relative_to(output).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
                       for file in sorted(output.rglob("*")) if file.is_file()},
        })
        rollback.pop_all()
    return database
