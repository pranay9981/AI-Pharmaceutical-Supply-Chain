"""Populate the Week 3 network with synthetic demand and supply records."""

import json
import math
import random
from collections import deque
from datetime import date, timedelta


# The two pack SKUs use separate qualified material specifications for the
# same fictional ingredient. Each requirement has one earmarked procurement lot.
MATERIALS = {
    "MAT-01": ("Augmentin ingredient, spec A", "API", "KG", 1, 21, 1, 0.01),
    "MAT-02": ("Augmentin filler A", "EXCIPIENT", "KG", 2, 12, 1, 0.02),
    "MAT-03": ("Augmentin binder A", "EXCIPIENT", "KG", 3, 10, 1, 0.005),
    "MAT-04": ("Ten-pack blister", "PACKAGING", "EACH", 4, 10, 1, 1),
    "MAT-05": ("Ten-pack carton", "PACKAGING", "EACH", 5, 7, 1, 1),
    "MAT-06": ("Augmentin ingredient, spec B", "API", "KG", 1, 21, 1, 0.03),
    "MAT-07": ("Augmentin filler B", "EXCIPIENT", "KG", 2, 12, 1, 0.06),
    "MAT-08": ("Augmentin binder B", "EXCIPIENT", "KG", 3, 10, 1, 0.015),
    "MAT-09": ("Thirty-pack blister", "PACKAGING", "EACH", 4, 10, 1, 1),
    "MAT-10": ("Thirty-pack carton", "PACKAGING", "EACH", 6, 7, 1, 1),
}
INSERT_COLUMNS = {
    "purchase_order": "purchase_order_id supplier_id material_id plant_id ordered_on planned_delivery_on expected_delivery_on actual_receipt_on quantity_ordered quantity_received status quality_status",
    "market": "market_id service_priority",
    "production_line": "line_id plant_id name",
    "inventory_snapshot": "lot_id location_id snapshot_on on_hand reserved blocked in_transit",
    "capacity": "line_id week_start available_hours maintenance_hours downtime_hours committed_hours",
    "demand_history": "sku_id market_id week_start demand_packs fulfilled_packs event_type drivers_json",
    "api_receipt_delay": "scenario_id purchase_order_id material_id delay_days",
}
WEEK = timedelta(days=7)


def insert(db, table, *values):
    columns = INSERT_COLUMNS.get(table)
    column_list = f"({', '.join(columns.split())})" if columns else ""
    parameters = ", ".join("?" for _ in values)
    db.execute(
        f"INSERT INTO {table} {column_list} VALUES ({parameters})",
        tuple(value.isoformat() if isinstance(value, date) else value for value in values),
    )


def load_config(path):
    config = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError("Configuration must be a JSON object")
    start = date.fromisoformat(config["first_planning_week"])
    if start.weekday() != 0:
        raise ValueError("first_planning_week must be a Monday")
    if type(config["history_weeks"]) is not int or config["history_weeks"] < 104 or config["future_weeks"] != 26:
        raise ValueError("Require at least 104 historical weeks and 26 planning weeks")
    if config.get("demand_patterns", "legacy") not in ("legacy", "varied_v1"):
        raise ValueError("Unknown demand pattern configuration")
    for key in ("plants", "distribution_centres"):
        if not 1 <= config[key] <= config["markets"]:
            raise ValueError(f"{key} must be between 1 and the number of markets")
    if config["suppliers"] != 6:
        raise ValueError("The material catalogue requires six suppliers")
    if type(config["seed"]) is not int or not -(2**63) <= config["seed"] < 2**63:
        raise ValueError("seed must be a signed 64-bit integer")
    skus = config["skus"]
    if not skus or len({sku["id"] for sku in skus}) != len(skus):
        raise ValueError("Configure distinct SKU IDs")
    used_materials = set()
    for sku in skus:
        components = sku["materials"]
        if len(components) != 5 or len(set(components)) != 5 or set(components) - MATERIALS.keys():
            raise ValueError(f"{sku['id']} must have five distinct catalogue materials")
        kinds = {MATERIALS[material][1] for material in components}
        if not {"API", "PACKAGING"} <= kinds:
            raise ValueError(f"{sku['id']} needs an API and packaging in its BOM")
        if not 0 < sku["weekly_base"] or sku["shelf_life_days"] < 90:
            raise ValueError(f"{sku['id']} needs positive demand and at least 90 days of shelf life")
        used_materials.update(components)
    if used_materials != MATERIALS.keys():
        raise ValueError("All ten materials must participate in the network")
    days = config["api_delay"]["days"]
    if type(days) is not int or not 0 <= days <= 36500:
        raise ValueError("API delay must be an integer from 0 to 36500 days")
    return config


def create_network(db, config):
    insert(db, "product", "PROD-01", config["product_name"], "General medicine",
           "Tablet", "Mature", 1)
    plants = [f"PLT-{number:02}" for number in range(1, config["plants"] + 1)]
    dcs = [f"DC-{number:02}" for number in range(1, config["distribution_centres"] + 1)]
    markets = [f"MKT-{number:02}" for number in range(1, config["markets"] + 1)]
    for kind, locations in (("PLANT", plants), ("DC", dcs), ("MARKET", markets)):
        for location in locations:
            insert(db, "location", location, f"Velora {location}", kind, "Velora", 25000, 0)
    for plant in plants:
        insert(db, "production_line", f"LINE-{plant}", plant, f"Packing line {plant}")
    for number in range(1, config["suppliers"] + 1):
        insert(db, "supplier", f"SUP-{number:02}", f"Lumera Supply {number:02}",
               "Ingredient" if number <= 3 else "Packaging", 95 + number / 2,
               "MEDIUM" if number == 1 else "LOW")
    for material, (name, kind, unit, supplier, lead, moq, _) in MATERIALS.items():
        insert(db, "material", material, name, kind, unit, 365, 1, int(kind == "API"), 1)
        insert(db, "supplier_material", f"SUP-{supplier:02}", material, lead, moq, 1)
    for sku in config["skus"]:
        insert(db, "sku", sku["id"], "PROD-01", sku["pack_size"],
               sku["shelf_life_days"], "AMBIENT", sku["unit_cost_minor"], config["currency"])
        for material in sku["materials"]:
            unit_quantity = MATERIALS[material][-1]
            insert(db, "bill_of_material", sku["id"], material, 100, unit_quantity * 100, 0)
        for plant in plants:
            insert(db, "sku_line", sku["id"], f"LINE-{plant}")

    lanes = {}
    routes = set()
    for index, market in enumerate(markets):
        plant, dc = plants[index % len(plants)], dcs[index % len(dcs)]
        lanes[market] = plant, dc
        insert(db, "market", market, "HIGH" if index < 2 else "STANDARD")
        for sku in config["skus"]:
            insert(db, "sku_market", sku["id"], market, math.ceil(sku["weekly_base"] / 2), 60)
        for origin, destination, days in ((plant, dc, 2), (dc, market, 1)):
            route = f"{origin}-{destination}"
            if route not in routes:
                insert(db, "route", route, origin, destination, "ROAD", days, 0)
                routes.add(route)
    return lanes


def weekly_demand(rng, base, week_number, market_index):
    drivers = {
        "base": base * (1 + market_index * 0.08),
        "trend": 1 + 0.0015 * week_number,
        "seasonality": 1 + 0.16 * math.sin(2 * math.pi * (week_number % 52) / 52),
        "lifecycle": 1.0,
        "event_multiplier": 1.12 if week_number % 52 in (19, 20) else 1.0,
        "noise_packs": rng.randint(-8, 8),
    }
    demand = max(0, round(math.prod(value for key, value in drivers.items() if key != "noise_packs")
                          + drivers["noise_packs"]))
    event = "SEASONAL_UPLIFT" if drivers["event_multiplier"] > 1 else "NONE"
    return demand, event, json.dumps(drivers, sort_keys=True)


def varied_demand(rng, base, week_number, market_index, pack_size):
    """Generate reproducible contrasting patterns with recorded causal drivers."""
    profile = market_index % 8
    phase = (week_number + market_index * 3 + pack_size) % 52
    seasonal = 1 + (0.08 + profile * 0.025) * math.sin(math.tau * phase / 52)
    trend = 1 + 0.001 * week_number
    event, multiplier = "NONE", 1.0
    names = ("stable_seasonal", "growth", "decline", "level_shift",
             "temporary_spikes", "quiet_periods", "changing_seasonality", "volatile")
    if profile == 1:
        trend = 1 + 0.003 * week_number
    elif profile == 2:
        trend = max(0.45, 1.3 - 0.003 * week_number)
    elif profile == 3:
        multiplier = 1.45 if week_number >= 140 else 1.0
        event = "LEVEL_SHIFT" if week_number >= 140 else "NONE"
    elif profile == 4 and week_number % 37 in (12, 13):
        multiplier, event = 1.8, "TEMPORARY_SPIKE"
    elif profile == 5 and week_number % 23 in (4, 5, 6):
        multiplier, event = 0.25, "QUIET_PERIOD"
    elif profile == 6:
        seasonal = 1 + (0.10 + 0.001 * week_number) * math.sin(math.tau * phase / 52)
    noise = rng.gauss(0, base * (0.20 if profile == 7 else 0.06))
    drivers = {"profile": names[profile], "base": base * (1 + market_index * 0.08),
               "trend": trend, "seasonality": seasonal, "lifecycle": 1.0,
               "event_multiplier": multiplier, "noise_packs": noise}
    demand = max(0, round(drivers["base"] * trend * seasonal * multiplier + noise))
    return demand, event, json.dumps(drivers, sort_keys=True)


def procure(db, sku, cycle, plant, start, gross_packs, historical):
    for material in sku["materials"]:
        _, kind, _, supplier, lead, moq, per_pack = MATERIALS[material]
        required = round(per_pack * gross_packs, 3)
        quantity = max(moq, required)
        po = f"PO-{cycle}-{material}"
        need = f"REQ-{cycle}-{material}"
        # The first market's second planned run has a week of API receipt slack.
        slack = 7 if cycle.startswith("P02-") and cycle.endswith("-MKT-01") and kind == "API" else 2
        receipt = start - timedelta(days=slack)
        # Open POs due on the planning boundary or later. Earlier receipts form opening stock.
        received = historical or cycle.startswith("P01-")
        insert(db, "purchase_order", po, f"SUP-{supplier:02}", material, plant,
               receipt - timedelta(days=lead), receipt, receipt, receipt if received else None,
               quantity, quantity if received else 0, "RECEIVED" if received else "OPEN",
               "RELEASED" if received else "PENDING")
        insert(db, "material_requirement", need, f"PROD-{cycle}", sku["id"], plant,
               material, start, required)
        insert(db, "requirement_purchase_order", need, po, material, plant)
        if received:
            lot = f"LOT-{po}"
            expiry = receipt + timedelta(days=365)
            insert(db, "inventory_lot", lot, material, po, None, None, receipt, expiry)
            opening_snapshot = start - timedelta(days=1)
            insert(db, "inventory_snapshot", lot, plant, opening_snapshot, quantity, 0, 0, 0)
            if historical:
                insert(db, "inventory_snapshot", lot, plant, start + timedelta(days=6),
                       round(quantity - required, 3), 0, 0, 0)


def supply_cycle(db, sku, cycle, lane, market, week, good_packs, historical):
    plant, dc = lane
    gross_packs = math.ceil(good_packs / 0.98)
    completion, release, arrival_dc, arrival_market = (
        week + timedelta(days=days) for days in (2, 3, 5, 6)
    )
    hours = 2 + math.ceil(gross_packs / 50)
    order, batch = f"PROD-{cycle}", f"BATCH-{cycle}"
    insert(db, "production_order", order, sku["id"], f"LINE-{plant}", plant, week, completion,
           week if historical else None, completion if historical else None, gross_packs,
           good_packs if historical else None, 98, 100 * good_packs / gross_packs if historical else None,
           hours, "COMPLETED" if historical else "PLANNED", None)
    procure(db, sku, cycle, plant, week, gross_packs, historical)
    expiry = completion + timedelta(days=sku["shelf_life_days"])
    insert(db, "batch", batch, order, sku["id"], plant, completion if historical else None,
           release, release if historical else None, expiry, good_packs, good_packs if historical else 0,
           "RELEASED" if historical else "PENDING")
    upstream = None
    for leg, origin, destination, dispatch, arrival in (
        ("DC", plant, dc, release, arrival_dc),
        ("MKT", dc, market, arrival_dc, arrival_market),
    ):
        shipment = f"SHIP-{cycle}-{leg}"
        insert(db, "shipment", shipment, f"{origin}-{destination}", origin, destination, batch, upstream,
               dispatch, arrival, dispatch if historical else None, arrival if historical else None,
               good_packs, good_packs if historical else None, good_packs if historical else None, 0, 0)
        upstream = shipment
    lot = f"LOT-{batch}"
    if historical:
        insert(db, "inventory_lot", lot, None, None, batch, sku["id"], completion, expiry)
    return lot, hours


def consume_market_stock(db, stock, lot, market, closing_on, supply, demand):
    # Every new batch uses the same SKU shelf life; arrival order is FEFO order.
    stock.append((lot, supply))
    outstanding = demand
    for _ in range(len(stock)):
        lot, balance = stock.popleft()
        consumed = min(balance, outstanding)
        outstanding -= consumed
        balance -= consumed
        insert(db, "inventory_snapshot", lot, market, closing_on, balance, 0, 0, 0)
        if balance:
            stock.append((lot, balance))
    return demand - outstanding


def populate(db, config):
    lanes = create_network(db, config)
    rng = random.Random(config["seed"])
    start = date.fromisoformat(config["first_planning_week"])
    history = config["history_weeks"]
    first = start - history * WEEK
    demand_by_pair = {}
    stocks = {}
    for index in range(history + config["future_weeks"]):
        week = first + index * WEEK
        historical = index < history
        period = f"H{index + 1:03}" if historical else f"P{index - history + 1:02}"
        hours_by_plant = dict.fromkeys((plant for plant, _ in lanes.values()), 0)
        for market_index, (market, lane) in enumerate(lanes.items()):
            for sku in config["skus"]:
                pair = sku["id"], market
                if historical:
                    observed = (varied_demand(rng, sku["weekly_base"], index, market_index, sku["pack_size"])
                                if config.get("demand_patterns") == "varied_v1" else
                                weekly_demand(rng, sku["weekly_base"], index, market_index))
                    demand_by_pair.setdefault(pair, []).append(observed[0])
                    demand, event, drivers = observed
                    supply = max(1, demand)
                    if index == 0:
                        supply += sku["weekly_base"]
                else:
                    # Seasonal-naive supply sizing from the observed year-ago week.
                    supply = max(1, demand_by_pair[pair][index - 52])
                lot, hours = supply_cycle(db, sku, f"{period}-{sku['id']}-{market}",
                                          lane, market, week, supply, historical)
                hours_by_plant[lane[0]] += hours
                if historical:
                    fulfilled = consume_market_stock(db, stocks.setdefault(pair, deque()), lot, market,
                                                     week + timedelta(days=6), supply, demand)
                    insert(db, "demand_history", *pair, week, demand, fulfilled, event, drivers)
        for plant, hours in hours_by_plant.items():
            insert(db, "capacity", f"LINE-{plant}", week, 120, 8, 0, hours)

    delayed_po = config["api_delay"]["purchase_order_id"]
    target = db.execute(
        """SELECT p.material_id, p.expected_delivery_on, m.inspection_days, r.need_on
           FROM purchase_order p JOIN material m USING (material_id)
           JOIN requirement_purchase_order link USING (purchase_order_id)
           JOIN material_requirement r USING (requirement_id)
           WHERE p.purchase_order_id = ? AND p.status = 'OPEN' AND m.kind = 'API'""",
        (delayed_po,),
    ).fetchone()
    if target is None:
        raise ValueError(f"Delay target must be an open API order in this dataset: {delayed_po}")
    material, receipt, inspection, need = target
    days = config["api_delay"]["days"]
    effective = date.fromisoformat(receipt) + timedelta(days=days)
    insert(db, "scenario", "BASELINE", "Baseline", "BASELINE", "{}")
    insert(db, "scenario", "API-DELAY", "API receipt delay", "API_DELAY", "{}")
    insert(db, "api_receipt_delay", "API-DELAY", delayed_po, material, days)
    return {
        "scenario_id": "API-DELAY",
        "purchase_order_id": delayed_po,
        "material_id": material,
        "baseline_expected_receipt": receipt,
        "delay_days": days,
        "scenario_expected_receipt": effective.isoformat(),
        "requirement_need_on": need,
        "scenario_receipt_eligible_by_need": (
            effective + timedelta(days=inspection) <= date.fromisoformat(need)
        ),
        "expected_alert_if_receipt_moves_past_plan": "SUPPLIER_DELAY",
        "week_1_hand_calculated_fixture": "examples/api_delay_benchmark.json",
    }
