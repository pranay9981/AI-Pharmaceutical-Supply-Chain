"""Compare baseline and API-delay projections with a shared demand series."""

from collections import defaultdict
from datetime import date

from .database import DISCLAIMER
from .forecast_selection import selected_forecast_id
from .inventory import DAY, WEEK, opening_inventory, project_pair
from .supply import day, get_delay, material_supply, monday, released_batches, schedule_production, ship_batches


def demand_series(db, as_of, forecast_id, weeks, allow_incomplete=False):
    first = monday(as_of) + WEEK
    forecast_id = forecast_id or selected_forecast_id(db)
    if forecast_id:
        version = db.execute("""
            SELECT * FROM forecast_version WHERE forecast_version_id = ? AND issued_on <= ?
        """, (forecast_id, as_of.isoformat())).fetchone()
        if version is None:
            raise ValueError(f"Forecast is unavailable at the cutoff: {forecast_id}")
    else:
        version = db.execute("""
            SELECT * FROM forecast_version WHERE issued_on <= ?
            ORDER BY issued_on DESC, forecast_version_id DESC LIMIT 1
        """, (as_of.isoformat(),)).fetchone()

    demand = defaultdict(list)
    if version:
        rows = db.execute("""
            SELECT sku_id, market_id, week_start, coalesce(override_packs, forecast_packs) AS packs
            FROM demand_forecast WHERE forecast_version_id = ? AND week_start >= ?
            ORDER BY sku_id, market_id, week_start
        """, (version["forecast_version_id"], first.isoformat())).fetchall()
        if not rows and not allow_incomplete:
            raise ValueError("Forecast has no demand after the selected cutoff")
        if not allow_incomplete:
            first = min(day(row["week_start"]) for row in rows)
        horizon = weeks or ((max(day(row["week_start"]) for row in rows) - first).days // 7 + 1 if rows else 26)
        for row in rows:
            on = day(row["week_start"])
            if on < first + horizon * WEEK:
                demand[row["sku_id"], row["market_id"]].append((on, row["packs"]))
        source = dict(version)
    else:
        if allow_incomplete:
            # Risk assessment must not silently replace missing published demand with a fallback model.
            return {}, {"forecast_version_id": None, "model_name": None,
                        "training_cutoff_on": as_of.isoformat()}, first, weeks or 26
        horizon = weeks or 26
        if horizon > 52:
            raise ValueError("Seasonal-naive demand supports up to 52 weeks")
        rows = db.execute("""
            SELECT sku_id, market_id, week_start, demand_packs FROM demand_history
            WHERE week_start >= ? AND week_start < ? ORDER BY sku_id, market_id, week_start
        """, ((first - 52 * WEEK).isoformat(), (first + (horizon - 52) * WEEK).isoformat()))
        for row in rows:
            demand[row["sku_id"], row["market_id"]].append((day(row["week_start"]) + 52 * WEEK,
                                                           row["demand_packs"]))
        source = {
            "forecast_version_id": None, "model_name": "SEASONAL_NAIVE_WEEK_4",
            "training_cutoff_on": as_of.isoformat(), "lag_weeks": 52,
        }

    expected = [first + index * WEEK for index in range(horizon)]
    if not demand and not allow_incomplete:
        raise ValueError("No demand series is available at the selected cutoff")
    for pair, series in list(demand.items()):
        if [on for on, _ in series] != expected:
            if allow_incomplete:
                del demand[pair]
                continue
            raise ValueError(f"Missing demand in the projection horizon for {pair[0]} / {pair[1]}")
    return demand, source, first, horizon


def calculate_scenario(db, as_of, horizon_end, raw, finished, policies, demand, delay, include_evidence=False):
    lots, otif = material_supply(db, as_of, raw, delay)
    scheduled, capacity = schedule_production(db, as_of, lots, horizon_end)
    batches = released_batches(db, as_of, scheduled)
    receipts, shipments = ship_batches(db, as_of, batches)
    projections = {}
    for pair, series in demand.items():
        policy = policies[pair]
        projections[pair] = project_pair(
            series, finished.get(pair, []), receipts.get(pair, []),
            policy["safety_stock_packs"], policy["minimum_remaining_shelf_life_days"],
            include_evidence=include_evidence,
        )
    return projections, scheduled, shipments, capacity, otif


def compare_projections(db, *, as_of=None, forecast_id=None, weeks=None, scenario_id=None,
                        po_id=None, delay_days=None, include_evidence=False, allow_incomplete=False):
    if weeks is not None and (type(weeks) is not int or weeks < 1):
        raise ValueError("Projection weeks must be a positive integer")
    cutoff = db.execute("SELECT max(snapshot_on) FROM inventory_snapshot").fetchone()[0]
    as_of = as_of or day(cutoff)
    if as_of is None:
        raise ValueError("The database has no opening inventory cutoff")
    if not isinstance(as_of, date):
        raise TypeError("The cutoff must be a calendar date")
    delay = get_delay(db, as_of, scenario_id, po_id, delay_days)
    demand, source, first, horizon = demand_series(db, as_of, forecast_id, weeks, allow_incomplete)
    policies = {(row["sku_id"], row["market_id"]): row for row in db.execute("SELECT * FROM sku_market")}
    raw, finished = opening_inventory(db, as_of)
    args = (db, as_of, first + horizon * WEEK - DAY, raw, finished, policies, demand)
    baseline, base_orders, base_shipments, base_capacity, otif = calculate_scenario(*args, None, include_evidence)
    delayed, delay_orders, delay_shipments, delay_capacity, _ = calculate_scenario(*args, delay, include_evidence)

    links = db.execute("""
        SELECT r.production_order_id, r.requirement_id, r.material_id
        FROM requirement_purchase_order l JOIN material_requirement r USING (requirement_id)
        WHERE l.purchase_order_id = ? ORDER BY r.production_order_id, r.requirement_id
    """, (delay["purchase_order_id"],))
    evidence = [{
        **dict(link), "baseline": base_orders.get(link["production_order_id"]),
        "delayed": delay_orders.get(link["production_order_id"]),
    } for link in links]
    if not evidence:
        raise ValueError(f"Delay target has no linked production requirement: {delay['purchase_order_id']}")
    directly_affected = {(row["sku_id"], row["market_id"]) for row in db.execute("""
        SELECT DISTINCT sku_id, market_id FROM market_supply_trace WHERE purchase_order_id = ?
    """, (delay["purchase_order_id"],))}
    delayed_by_id = {row["shipment_id"]: row for row in delay_shipments}
    missing_pairs = [{"sku_id": sku, "market_id": market} for sku, market in sorted(policies.keys() - demand.keys())]
    return {
        **({"supply_evidence": {
            "baseline": {"production": base_orders, "shipments": base_shipments},
            "delayed": {"production": delay_orders, "shipments": delay_shipments},
        }} if include_evidence else {}),
        "disclaimer": DISCLAIMER, "as_of": as_of, "first_week": first, "weeks": horizon,
        "demand_source": source, "scenario": delay, "supplier_otif": otif,
        "unprojected_pairs": missing_pairs,
        "assessment_coverage": {
            "status": "incomplete" if missing_pairs else "complete",
            "expected_pairs": len(policies), "assessed_pairs": len(demand),
            "unassessed_pairs": len(missing_pairs),
        },
        "capacity": {"baseline": base_capacity, "delayed": delay_capacity},
        "material_evidence": evidence,
        "changed_shipments": [{
            "baseline": row, "delayed": delayed_by_id[row["shipment_id"]],
        } for row in base_shipments if row != delayed_by_id[row["shipment_id"]]],
        "series": [{
            "sku_id": pair[0], "market_id": pair[1], "directly_linked": pair in directly_affected,
            "baseline": baseline[pair], "delayed": delayed[pair],
        } for pair in sorted(demand)],
    }
