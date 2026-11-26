"""Propagate usable material receipts through production, release, and logistics."""

from collections import defaultdict
from dataclasses import replace
from datetime import date
from heapq import heapify, heappop, heappush

from .inventory import DAY, TOLERANCE, Lot, allocate_fefo


def day(value):
    return date.fromisoformat(value) if value else None


def monday(on):
    return on - on.weekday() * DAY


def observed(value, as_of):
    on = day(value)
    return on if on and on <= as_of else None


def get_delay(db, as_of, scenario_id, po_id, delay_days):
    if scenario_id is None:
        scenarios = db.execute("SELECT scenario_id FROM scenario WHERE kind='API_DELAY'").fetchall()
        if len(scenarios) != 1:
            raise ValueError("Choose an API delay scenario with --scenario")
        scenario_id = scenarios[0][0]
    saved = db.execute("""
        SELECT purchase_order_id, delay_days FROM api_receipt_delay WHERE scenario_id = ?
    """, (scenario_id,)).fetchone()
    if saved is None:
        raise ValueError(f"Scenario has no API receipt delay: {scenario_id}")
    selected_po = po_id or saved["purchase_order_id"]
    days = saved["delay_days"] if delay_days is None else delay_days
    if type(days) is not int or not 0 <= days <= 36500:
        raise ValueError("Delay must be an integer between 0 and 36500 days")
    po = db.execute("""
        SELECT p.*, m.inspection_days FROM purchase_order p JOIN material m USING (material_id)
        WHERE p.purchase_order_id = ? AND m.kind = 'API'
    """, (selected_po,)).fetchone()
    if po is None or po["status"] == "CANCELLED" or observed(po["actual_receipt_on"], as_of):
        raise ValueError(f"Delay target must be an open API receipt at the cutoff: {selected_po}")
    return {
        "scenario_id": scenario_id, "purchase_order_id": selected_po,
        "delay_days": days, "expected_material_receipt": day(po["expected_delivery_on"]) + days * DAY,
        "baseline_expected_material_receipt": day(po["expected_delivery_on"]),
        "inspection_days": po["inspection_days"],
    }


def material_supply(db, as_of, opening, delay):
    lots = {key: [replace(lot) for lot in values] for key, values in opening.items()}
    otif = defaultdict(lambda: [0, 0])
    for po in db.execute("""
        SELECT p.*, m.inspection_days, m.shelf_life_days
        FROM purchase_order p JOIN material m USING (material_id) ORDER BY p.purchase_order_id
    """):
        po_id = po["purchase_order_id"]
        actual = observed(po["actual_receipt_on"], as_of)
        if actual:
            on_time = actual <= day(po["planned_delivery_on"])
            in_full = po["quantity_received"] >= po["quantity_ordered"]
            counts = otif[po["supplier_id"]]
            counts[0] += int(on_time and in_full)
            counts[1] += 1
            # The opening snapshot already represents receipts on or before the cutoff.
            continue
        receipt = day(po["expected_delivery_on"])
        if delay and po_id == delay["purchase_order_id"]:
            receipt = delay["expected_material_receipt"]
        if po["status"] == "CANCELLED" or receipt <= as_of:
            continue
        available = receipt + po["inspection_days"] * DAY
        lots.setdefault((po["plant_id"], po["material_id"]), []).append(
            Lot(po_id, po["quantity_ordered"], available, receipt + po["shelf_life_days"] * DAY, po_id)
        )
    return lots, {
        supplier: {"on_time_in_full": hits, "received_orders": total, "otif_fraction": hits / total}
        for supplier, (hits, total) in sorted(otif.items())
    }


def read_requirements(db):
    requirements = defaultdict(list)
    links = defaultdict(set)
    for row in db.execute("SELECT requirement_id, purchase_order_id FROM requirement_purchase_order"):
        links[row["requirement_id"]].add(row["purchase_order_id"])
    for row in db.execute("""
        SELECT r.*, m.unit FROM material_requirement r JOIN material m USING (material_id)
        ORDER BY r.requirement_id
    """):
        requirements[row["production_order_id"]].append((row, links[row["requirement_id"]]))
    return requirements


def read_capacity(db, pending, as_of):
    original = defaultdict(float)
    for order in pending:
        original[order["line_id"], monday(day(order["planned_start_on"]))] += order["planned_hours"]
    buckets = defaultdict(dict)
    for row in db.execute("SELECT * FROM capacity WHERE week_start >= ? ORDER BY week_start",
                          (monday(as_of + DAY).isoformat(),)):
        week, line = day(row["week_start"]), row["line_id"]
        buckets[line][week] = {
            "net_available_hours": row["net_available_hours"],
            "committed_hours": max(0, row["committed_hours"] - original[line, week]),
        }
    return buckets


def schedule_production(db, as_of, lots, horizon_end):
    orders = db.execute("""
        SELECT * FROM production_order WHERE status != 'CANCELLED'
        ORDER BY planned_start_on, production_order_id
    """).fetchall()
    pending = [row for row in orders if not observed(row["actual_start_on"], as_of)]
    requirements = read_requirements(db)
    bom = defaultdict(set)
    for sku, material in db.execute("SELECT sku_id, material_id FROM bill_of_material"):
        bom[sku].add(material)
    capacity = read_capacity(db, pending, as_of)
    scheduled = {}
    for order in orders:
        start = observed(order["actual_start_on"], as_of)
        if start:
            completion = observed(order["actual_completion_on"], as_of)
            if not completion:
                duration = day(order["planned_completion_on"]) - day(order["planned_start_on"])
                completion = max(as_of + DAY, start + duration)
            scheduled[order["production_order_id"]] = {
                "production_start": start, "production_completion": completion, "requirements": [],
            }

    queue = [(max(as_of + DAY, day(row["planned_start_on"])),
              day(row["planned_start_on"]), row["production_order_id"], row) for row in pending]
    heapify(queue)
    assessed = {}
    while queue:
        candidate, planned, order_id, order = heappop(queue)
        components = []
        for req, allowed in requirements[order_id]:
            supply = [
                lot for lot in lots.get((req["plant_id"], req["material_id"]), [])
                if lot.purchase_order_id is None or lot.purchase_order_id in allowed
            ]
            components.append((req, allowed, supply))
        if order_id not in assessed:
            assessed[order_id] = [{
                "requirement_id": req["requirement_id"], "material_id": req["material_id"],
                "required_quantity": req["required_quantity"], "unit": req["unit"],
                "need_on": day(req["need_on"]),
                "purchase_order_ids": sorted(allowed),
                "shortfall_on_planned_start": allocate_fefo(
                    supply, req["required_quantity"], day(req["need_on"])
                )[0],
            } for req, allowed, supply in components]

        line_capacity = capacity[order["line_id"]]
        complete_bom = bool(components) and (
            {req["material_id"] for req, _, _ in components} == bom[order["sku_id"]]
        )
        # Feasibility can improve at a material eligibility date or a new capacity bucket.
        search_dates = {candidate}
        search_dates.update(lot.available_on for _, _, supply in components for lot in supply
                            if candidate < lot.available_on <= horizon_end and lot.quantity > TOLERANCE)
        search_dates.update(week for week in line_capacity if candidate < week <= horizon_end)
        start = None
        for on in sorted(search_dates):
            if on > horizon_end:
                break
            bucket = line_capacity.get(monday(on))
            if (bucket is None or bucket["committed_hours"] + order["planned_hours"]
                    > bucket["net_available_hours"] + TOLERANCE):
                continue
            if complete_bom and all(
                allocate_fefo(supply, req["required_quantity"], on)[0] <= TOLERANCE
                for req, _, supply in components
            ):
                start = on
                break
        if start is None:
            scheduled[order_id] = {
                "production_start": None, "production_completion": None, "requirements": assessed[order_id],
            }
            continue
        if start > candidate:
            heappush(queue, (start, planned, order_id, order))
            continue
        line_capacity[monday(start)]["committed_hours"] += order["planned_hours"]
        for assessment, (req, _, supply) in zip(assessed[order_id], components, strict=True):
            _, assessment["allocated_lot_ids"] = allocate_fefo(
                supply, req["required_quantity"], start, consume=True,
            )
        duration = day(order["planned_completion_on"]) - planned
        scheduled[order_id] = {
            "production_start": start, "production_completion": start + duration,
            "requirements": assessed[order_id],
        }
    return scheduled, [
        {"line_id": line, "week_start": week, **bucket,
         "utilisation_fraction": (bucket["committed_hours"] / bucket["net_available_hours"]
                                  if bucket["net_available_hours"] else None)}
        for line, buckets in sorted(capacity.items()) for week, bucket in sorted(buckets.items())
        if week <= horizon_end
    ]


def released_batches(db, as_of, scheduled):
    batches = {}
    for row in db.execute("""
        SELECT b.*, o.planned_completion_on, s.storage_condition
        FROM batch b JOIN production_order o USING (production_order_id) JOIN sku s ON s.sku_id = b.sku_id
    """):
        order = scheduled.get(row["production_order_id"])
        if not order or order["production_completion"] is None or row["quality_status"] in ("HELD", "REJECTED"):
            continue
        completion = order["production_completion"]
        actual_release = observed(row["actual_release_on"], as_of)
        lead = day(row["planned_release_on"]) - day(row["planned_completion_on"])
        release = actual_release or max(as_of + DAY, completion + lead)
        # A delayed unmanufactured batch ages from its recalculated completion.
        expiry = (day(row["expiry_on"]) if observed(row["manufactured_on"], as_of) else
                  day(row["expiry_on"]) + (completion - day(row["planned_completion_on"])))
        quantity = row["released_quantity_packs"] if actual_release else row["planned_quantity_packs"]
        batches[row["batch_id"]] = (release, expiry, quantity, row)
    return batches


def ship_batches(db, as_of, batches):
    shipments = {}
    for row in db.execute("""
        SELECT s.*, r.transit_days, r.cold_chain_capable AS route_cold,
               o.cold_chain_capable AS origin_cold, d.cold_chain_capable AS destination_cold,
               d.kind, b.sku_id
        FROM shipment s JOIN route r USING (route_id)
        JOIN batch b USING (batch_id)
        JOIN location o ON o.location_id = s.origin_id JOIN location d ON d.location_id = s.destination_id
        ORDER BY s.planned_dispatch_on, s.shipment_id
    """):
        shipments[row["shipment_id"]] = row
    arrivals = {}
    remaining = {}
    resolving = set()

    def resolve(shipment_id):
        if shipment_id in arrivals:
            return arrivals[shipment_id]
        if shipment_id in resolving:
            raise ValueError(f"Shipment chain contains a cycle: {shipment_id}")
        resolving.add(shipment_id)
        row = shipments[shipment_id]
        batch = batches.get(row["batch_id"])
        result = None
        if batch and not row["temperature_excursion"]:
            release, expiry, packs, detail = batch
            upstream_id = row["prior_shipment_id"]
            compatible = detail["storage_condition"] == "AMBIENT" or (
                row["route_cold"] and row["origin_cold"] and row["destination_cold"]
            )
            upstream = resolve(upstream_id) if upstream_id else None
            if compatible and (upstream or (not upstream_id and row["origin_id"] == detail["plant_id"])):
                ready = upstream.available_on if upstream else release
                source = upstream_id or row["batch_id"]
                available = remaining.setdefault(source, upstream.quantity if upstream else packs)
                observed_dispatch = observed(row["actual_dispatch_on"], as_of)
                observed_arrival = observed(row["actual_arrival_on"], as_of)
                planned_dispatch = day(row["planned_dispatch_on"])
                dispatch = observed_dispatch or max(ready, planned_dispatch, as_of + DAY)
                duration = day(row["expected_arrival_on"]) - planned_dispatch
                duration = max(duration, (row["transit_days"] + row["customs_delay_days"]) * DAY)
                arrival = observed_arrival or max(as_of + DAY, dispatch + duration)
                dispatched = row["shipped_quantity_packs"] if observed_dispatch else row["planned_quantity_packs"]
                received = row["received_quantity_packs"] if observed_arrival else dispatched
                if ready <= dispatch < expiry:
                    remaining[source] -= min(available, dispatched)
                    if arrival < expiry:
                        result = Lot(shipment_id, min(available, received), arrival, expiry)
        resolving.remove(shipment_id)
        arrivals[shipment_id] = result
        return result

    receipts = defaultdict(list)
    evidence = []
    for shipment_id, row in shipments.items():
        lot = resolve(shipment_id)
        if row["kind"] != "MARKET" or observed(row["actual_arrival_on"], as_of):
            continue
        batch = batches.get(row["batch_id"])
        if lot and lot.quantity > TOLERANCE:
            receipts[batch[3]["sku_id"], row["destination_id"]].append(lot)
        evidence.append({
            "shipment_id": shipment_id, "upstream_shipment_id": row["prior_shipment_id"],
            "batch_id": row["batch_id"], "market_id": row["destination_id"], "sku_id": row["sku_id"],
            "baseline_planned_arrival_on": day(row["expected_arrival_on"]),
            "batch_release_on": batch[0] if batch else None,
            "finished_arrival_on": lot.available_on if lot and lot.quantity > TOLERANCE else None,
            "receipt_packs": lot.quantity if lot else 0,
        })
    return receipts, evidence
