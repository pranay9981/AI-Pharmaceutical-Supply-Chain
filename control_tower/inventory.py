"""Lot eligibility, FEFO allocation, and weekly inventory KPIs."""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, timedelta

DAY = timedelta(days=1)
WEEK = 7 * DAY
TOLERANCE = 1e-8


@dataclass
class Lot:
    lot_id: str
    quantity: float
    available_on: date
    expiry_on: date
    purchase_order_id: str | None = None

    def eligible(self, on, minimum_days=0):
        return (
            self.quantity > TOLERANCE
            and self.available_on <= on < self.expiry_on
            and (self.expiry_on - on).days >= minimum_days
        )


def allocate_fefo(lots, quantity, on, minimum_days=0, *, consume=False):
    """Return the unfilled quantity and the IDs of lots selected in FEFO order."""
    selected = []
    for lot in sorted(lots, key=lambda item: (item.expiry_on, item.lot_id)):
        if quantity <= TOLERANCE:
            break
        if not lot.eligible(on, minimum_days):
            continue
        take = min(quantity, lot.quantity)
        quantity -= take
        selected.append(lot.lot_id)
        if consume:
            lot.quantity -= take
    return round(quantity, 9), selected


def opening_inventory(db, as_of):
    rows = db.execute("""
        WITH ranked AS (
            SELECT i.*, row_number() OVER (
                PARTITION BY i.lot_id, i.location_id ORDER BY i.snapshot_on DESC
            ) AS recency
            FROM inventory_snapshot i WHERE i.snapshot_on <= ?
        )
        SELECT i.lot_id, i.location_id, i.available, l.material_id, l.sku_id,
               l.purchase_order_id, l.expiry_on,
               date(p.actual_receipt_on, printf('+%d days', m.inspection_days)) AS inspected_on
        FROM ranked i JOIN inventory_lot l USING (lot_id)
        LEFT JOIN batch b USING (batch_id)
        LEFT JOIN purchase_order p ON p.purchase_order_id = l.purchase_order_id
        LEFT JOIN material m ON m.material_id = p.material_id
        WHERE i.recency = 1 AND i.available > 0 AND l.manufactured_on <= ?
          AND (l.batch_id IS NULL OR b.actual_release_on <= ?)
          AND (p.purchase_order_id IS NULL OR
               (p.actual_receipt_on <= ? AND p.quality_status = 'RELEASED'))
        ORDER BY i.lot_id, i.location_id
    """, (as_of.isoformat(),) * 4)
    raw, finished = defaultdict(list), defaultdict(list)
    for row in rows:
        inspected = date.fromisoformat(row["inspected_on"]) if row["inspected_on"] else as_of
        lot = Lot(row["lot_id"], row["available"], max(as_of, inspected), date.fromisoformat(row["expiry_on"]),
                  row["purchase_order_id"])
        if row["material_id"]:
            raw[row["location_id"], row["material_id"]].append(lot)
        else:
            finished[row["sku_id"], row["location_id"]].append(lot)
    return raw, finished


def project_pair(demand, opening, receipts, safety_stock, minimum_days, *, include_evidence=False):
    stock = [replace(lot) for lot in opening]
    rows = []
    first_breach = recovery = first_stockout = None
    pending = iter(sorted(receipts, key=lambda lot: (lot.available_on, lot.lot_id)))
    receipt = next(pending, None)
    for week, packs in demand:
        end = week + 6 * DAY
        exposures = []
        def exposure(lot, rejected=False):
            unusable_on = min(lot.expiry_on, lot.expiry_on - minimum_days * DAY + DAY)
            exposures.append({
                "source_id": lot.lot_id, "quantity_packs": lot.quantity,
                "expiry_on": lot.expiry_on, "unusable_on": unusable_on,
                "reason": "EXPIRED" if lot.expiry_on <= (lot.available_on if rejected else end)
                else "SHELF_LIFE_INELIGIBLE", "rejected_receipt": rejected,
            })
        opening_packs = sum(lot.quantity for lot in stock)
        opening_sources = [lot.lot_id for lot in stock]
        receipt_sources = []
        received = 0
        while receipt is not None and receipt.available_on <= end:
            if receipt.eligible(receipt.available_on, minimum_days):
                stock.append(replace(receipt))
                received += receipt.quantity
                receipt_sources.append(receipt.lot_id)
            elif receipt.quantity > TOLERANCE:
                exposure(receipt, True)
            receipt = next(pending, None)

        usable = [lot for lot in stock if lot.eligible(end, minimum_days)]
        for lot in stock:
            if not lot.eligible(end, minimum_days) and lot.quantity > TOLERANCE:
                exposure(lot)
        ineligible = opening_packs + received - sum(lot.quantity for lot in usable)
        unserved, _ = allocate_fefo(usable, packs, end, minimum_days, consume=True)
        stock = [lot for lot in usable if lot.quantity > TOLERANCE]
        ending = round(sum(lot.quantity for lot in stock), 9)
        breach = ending < safety_stock
        if breach and first_breach is None:
            first_breach = week
        if unserved > 0 and first_stockout is None:
            first_stockout = week
        if first_breach is not None and recovery is None and not breach and unserved == 0:
            recovery = week
        rows.append({
            "week_start": week, "opening_packs": opening_packs, "receipt_packs": received,
            "ineligible_packs": round(ineligible, 9), "demand_packs": packs,
            "fulfilled_packs": round(packs - unserved, 9), "unserved_packs": unserved,
            "ending_packs": ending, "safety_stock_packs": safety_stock,
            "safety_stock_breach": breach, "days_of_supply": ending * 7 / packs if packs else None,
        })
        if include_evidence:
            rows[-1].update(opening_source_ids=opening_sources, receipt_source_ids=receipt_sources,
                            expiry_exposures=exposures)
    total_demand = sum(row["demand_packs"] for row in rows)
    fulfilled = sum(row["fulfilled_packs"] for row in rows)
    return {
        "weeks": rows, "total_demand_packs": total_demand, "fulfilled_packs": fulfilled,
        "unserved_packs": round(total_demand - fulfilled, 9),
        "service_fraction": fulfilled / total_demand if total_demand else None,
        "first_safety_stock_breach_week": first_breach, "first_stockout_week": first_stockout,
        "recovery_week": recovery,
    }
