"""Read-only Week 6 risk assessment. Scores are policy, not probabilities."""

from collections import Counter, defaultdict
from datetime import timedelta
from hashlib import sha256
from statistics import median

from .inventory import TOLERANCE
from .projections import compare_projections
from .supply import day, monday, observed

WEIGHTS = dict(shortage_severity=30, timing_severity=20, medicine_criticality=15,
               source_dependency=15, forecast_uncertainty=10, recovery_difficulty=10)
POLICY = {
    "version": "week6-approved-v1", "weights": WEIGHTS,
    "severity_lower_bounds": {"LOW": 0, "MEDIUM": 25, "HIGH": 50, "CRITICAL": 75},
    "urgency_days_max_and_value": [[7, 100], [14, 80], [28, 60], [56, 40]],
    "later_urgency": 20, "anomaly_prior_weeks": 8, "anomaly_threshold_fraction": 0.30,
    "recovery_days_max_and_value": [[7, 25], [14, 50], [28, 75]],
    "recovery_healthy_weeks": 2, "forecast_basis": "central forecast",
    "recovery_basis": "projected recovery time proxy; action feasibility not assessed",
    "alert_grain": "weekly inventory conditions; purchase-order/pair delays; latest completed demand week",
}


def band(score):
    return "CRITICAL" if score >= 75 else "HIGH" if score >= 50 else "MEDIUM" if score >= 25 else "LOW"


def urgency(days):
    return next((value for limit, value in POLICY["urgency_days_max_and_value"] if days <= limit), 20)


def uncertainty(forecast):
    if forecast is None or forecast.get("override_packs") is not None:
        return None  # Published intervals do not establish uncertainty for an override.
    center, lower, upper = (forecast[k] for k in ("forecast_packs", "lower_packs", "upper_packs"))
    if center == 0:
        return 0 if lower == upper == 0 else 100
    return min(100, 100 * (upper - lower) / center)


def recovery(rows, start):
    """First two healthy weeks after a stock/service disruption; no horizon extrapolation."""
    disrupted = next((i for i in range(start, len(rows))
                      if rows[i]["safety_stock_breach"] or rows[i]["unserved_packs"] > TOLERANCE), None)
    if disrupted is None:
        return {"component": 0, "days": 0, "recovered_week": None, "status": "no_stock_service_disruption"}
    for i in range(disrupted + 1, len(rows) - 1):
        if all(not r["safety_stock_breach"] and r["unserved_packs"] <= TOLERANCE for r in rows[i:i + 2]):
            days = (rows[i]["week_start"] - rows[disrupted]["week_start"]).days
            value = next((v for limit, v in POLICY["recovery_days_max_and_value"] if days <= limit), 100)
            return {"component": value, "days": days, "recovered_week": rows[i]["week_start"],
                    "confirmed_week": rows[i + 1]["week_start"], "status": "recovery_observed"}
    return {"component": 100, "days": None, "recovered_week": None, "status": "not_observed_in_horizon"}


def demand_anomaly(history, as_of):
    """Use exactly nine consecutive completed weeks; never bridge missing observations."""
    latest = monday(as_of + timedelta(days=1)) - timedelta(days=7)
    expected = [latest - timedelta(days=7 * i) for i in range(8, -1, -1)]
    values = {day(r["week_start"]): r for r in history}
    missing = [w for w in expected if w not in values]
    if missing:
        return {"status": "not_assessed", "missing_weeks": missing, "week_start": latest}
    prior = [values[w]["demand_packs"] for w in expected[:-1]]
    reference, actual = median(prior), values[latest]["demand_packs"]
    change = (actual - reference) / reference if reference else None
    flagged = abs(actual - reference) > reference * POLICY["anomaly_threshold_fraction"] if reference else actual > 0
    return {"status": "assessed", "flagged": flagged, "week_start": latest,
            "actual_packs": actual, "prior_median_packs": reference, "change_fraction": change,
            "history_weeks": expected, "prior_values": prior}


def assess_risks(db, **options):
    options.setdefault("weeks", 26)
    comparison = compare_projections(db, include_evidence=True, allow_incomplete=True, **options)
    as_of = comparison["as_of"]
    version = comparison["demand_source"]["forecast_version_id"]
    first = comparison["first_week"]
    end = first + timedelta(weeks=comparison["weeks"])
    forecasts = {(r["sku_id"], r["market_id"], day(r["week_start"])): dict(r)
                 for r in db.execute("SELECT * FROM demand_forecast WHERE forecast_version_id=?", (version,))}
    products = {r["sku_id"]: dict(r) for r in db.execute(
        "SELECT s.sku_id, p.product_id, p.critical FROM sku s JOIN product p USING(product_id)")}
    materials = defaultdict(list)
    for r in db.execute("""SELECT b.sku_id, m.material_id, m.single_source,
                          (SELECT count(*) FROM supplier_material s WHERE s.material_id=m.material_id) AS supplier_count
                          FROM bill_of_material b JOIN material m USING(material_id)"""):
        materials[r["sku_id"]].append(dict(r))
    sources = {r["lot_id"]: {"table": "inventory_lot", "id": r["lot_id"], "batch_id": r["batch_id"]}
               for r in db.execute("SELECT lot_id,batch_id FROM inventory_lot")}
    sources.update({r["shipment_id"]: {"table": "shipment", "id": r["shipment_id"], "batch_id": r["batch_id"]}
                    for r in db.execute("SELECT shipment_id,batch_id FROM shipment")})
    traces = defaultdict(list)
    po_traces = defaultdict(list)
    for r in db.execute("SELECT * FROM market_supply_trace"):
        item = dict(r)
        traces[r["sku_id"], r["market_id"]].append(item)
        po_traces[r["purchase_order_id"]].append(item)
    histories = defaultdict(list)
    for r in db.execute("SELECT sku_id,market_id,week_start,demand_packs FROM demand_history WHERE week_start <= ?",
                        (as_of.isoformat(),)):
        histories[r["sku_id"], r["market_id"]].append(dict(r))
    series = {(r["sku_id"], r["market_id"]): r for r in comparison["series"]}
    issues = [{"sku_id": p["sku_id"], "market_id": p["market_id"], "reason": "missing_forecast",
               "status": "not_assessed"} for p in comparison["unprojected_pairs"]]
    alerts = []

    def create(kind, scenario, pair, on, rows, index, detail, evidence, relevant_materials=None):
        sku, market = pair
        # Inventory alerts are weekly. PO alerts assess downstream weeks from the delay onward.
        selected = rows[index:] if kind == "SUPPLIER_DELAY" else rows[index:index + 1]
        worst = max(selected, key=lambda r: r["unserved_packs"] / r["demand_packs"]
                    if r["demand_packs"] else 0) if selected else None
        forecast_week = worst["week_start"] if worst and worst["unserved_packs"] > TOLERANCE else monday(on)
        if kind == "DEMAND_ANOMALY":
            forecast_week = first  # Current forward uncertainty context, not a historical forecast claim.
        forecast = forecasts.get((sku, market, forecast_week))
        mats = materials[sku] if relevant_materials is None else relevant_materials
        dependency = (100 * int(any(m["single_source"] for m in mats))) if mats else None
        if dependency != 100 and any(m["supplier_count"] < 2 for m in mats):
            dependency = None
        if kind != "SUPPLIER_DELAY" and rows and not rows[index]["safety_stock_breach"] and rows[index]["unserved_packs"] <= TOLERANCE:
            rec = {"component": 0, "days": 0, "recovered_week": None, "status": "no_stock_service_disruption"}
        else:
            rec = recovery(rows, index) if rows else {"component": None, "status": "not_assessed"}
        days = max(0, (on - as_of).days)
        components = {
            "shortage_severity": (100 * worst["unserved_packs"] / worst["demand_packs"]
                                   if worst and worst["demand_packs"] else 0) if rows else None,
            "timing_severity": urgency(days), "medicine_criticality": 100 * products[sku]["critical"],
            "source_dependency": dependency, "forecast_uncertainty": uncertainty(forecast),
            "recovery_difficulty": rec["component"],
        }
        missing = [key for key, value in components.items() if value is None]
        weighted = {key: value * WEIGHTS[key] / 100 if value is not None else None
                    for key, value in components.items()}
        score = sum(weighted.values()) if not missing else None
        identity = f"{scenario}|{kind}|{sku}|{market}|{on}|{detail.get('purchase_order_id', '')}"
        alerts.append({
            "alert_id": "RISK-" + sha256(identity.encode()).hexdigest()[:16], "risk_type": kind,
            "scenario": scenario, "sku_id": sku, "market_id": market, "impact_on": on,
            "days_to_impact": days, "next_four_weeks": days <= 28,
            "score_status": "not_scored" if missing else "scored", "missing_components": missing,
            "components": components, "weighted_points": weighted, "risk_score": score,
            "severity": band(score) if score is not None else None, "recovery": rec,
            "forecast_context": forecast, "forecast_context_week": forecast_week,
            "product_evidence": products[sku], "material_evidence": mats,
            "detail": detail, "evidence": evidence,
        })

    for pair, item in series.items():
        anomaly = demand_anomaly(histories[pair], as_of)
        if anomaly["status"] == "not_assessed":
            issues.append({"sku_id": pair[0], "market_id": pair[1], "reason": "missing_demand_history", **anomaly})
        for scenario in ("baseline", "delayed"):
            rows = item[scenario]["weeks"]
            for index, row in enumerate(rows):
                evidence = {"projection": row, "forecast_version_id": version,
                            "stock_sources": [sources[s] for s in row["opening_source_ids"] + row["receipt_source_ids"]],
                            "policy_key": {"sku_id": pair[0], "market_id": pair[1]}}
                evidence["supply_links"] = [t for t in traces[pair]
                                             if t.get("shipment_id") in row["receipt_source_ids"]]
                base = item["baseline"]["weeks"][index]
                detail = {"unserved_packs": row["unserved_packs"], "baseline_unserved_packs": base["unserved_packs"],
                          "additional_unserved_vs_baseline": row["unserved_packs"] - base["unserved_packs"],
                          "ending_packs": row["ending_packs"], "safety_stock_packs": row["safety_stock_packs"],
                          "cause_statement": "Projected demand, usable stock and scheduled receipts; supply links are context, not proof of a supplier cause."}
                if scenario == "delayed" and (abs(row["unserved_packs"] - base["unserved_packs"]) > TOLERANCE
                                               or abs(row["ending_packs"] - base["ending_packs"]) > TOLERANCE):
                    detail["cause_statement"] = "The isolated API receipt delay changes this pair's projection relative to baseline; see linked production and shipment comparisons."
                    evidence["scenario_purchase_order"] = comparison["scenario"]
                    evidence["production_comparison"] = comparison["material_evidence"]
                    evidence["shipment_comparison"] = [r for r in comparison["changed_shipments"]
                                                        if (r["baseline"]["sku_id"], r["baseline"]["market_id"]) == pair]
                for kind, detected in (("STOCKOUT", row["unserved_packs"] > TOLERANCE),
                                       ("SAFETY_STOCK", row["safety_stock_breach"]),
                                       ("EXPIRY", bool(row["expiry_exposures"]))):
                    if detected:
                        extra = {"exposures": row["expiry_exposures"],
                                 "exposure_sources": [sources[e["source_id"]] for e in row["expiry_exposures"]]} if kind == "EXPIRY" else {}
                        create(kind, scenario, pair, row["week_start"], rows, index, {**detail, **extra}, evidence)
            if anomaly.get("flagged"):
                create("DEMAND_ANOMALY", scenario, pair, anomaly["week_start"], rows, 0,
                       {**anomaly, "interpretation": "Review signal, not proof of a problem; forward stock risk is context."},
                       {"table": "demand_history", "sku_id": pair[0], "market_id": pair[1],
                        "week_starts": anomaly["history_weeks"]})

    target = comparison["scenario"]["purchase_order_id"]
    for po in db.execute("SELECT * FROM purchase_order WHERE status != 'CANCELLED'"):
        if observed(po["actual_receipt_on"], as_of):
            continue  # Closed historical delays are not open planning alerts.
        planned = day(po["planned_delivery_on"])
        for scenario in ("baseline", "delayed"):
            expected = (comparison["scenario"]["expected_material_receipt"]
                        if scenario == "delayed" and po["purchase_order_id"] == target
                        else day(po["expected_delivery_on"]))
            if expected <= planned or planned >= end:
                continue
            links = po_traces[po["purchase_order_id"]]
            pairs = sorted({(t["sku_id"], t["market_id"]) for t in links})
            if not pairs:
                issues.append({"purchase_order_id": po["purchase_order_id"], "reason": "late_po_has_no_market_trace",
                               "status": "not_assessed", "planned_on": planned, "expected_on": expected})
            for pair in pairs:
                rows = series[pair][scenario]["weeks"] if pair in series else []
                index = next((i for i, r in enumerate(rows) if r["week_start"] + timedelta(days=6) >= planned), len(rows))
                pair_links = [t for t in links if (t["sku_id"], t["market_id"]) == pair]
                production_ids = sorted({t["production_order_id"] for t in pair_links})
                production = {s: {pid: comparison["supply_evidence"][s]["production"].get(pid)
                                  for pid in production_ids} for s in ("baseline", "delayed")}
                changed = [r for r in comparison["changed_shipments"]
                           if (r["baseline"]["sku_id"], r["baseline"]["market_id"]) == pair]
                isolated = scenario == "delayed" and po["purchase_order_id"] == target
                stock_impact = None
                if isolated and pair in series:
                    stock_impact = [{"week_start": a["week_start"],
                                     "additional_unserved_packs": b["unserved_packs"] - a["unserved_packs"]}
                                    for a, b in zip(series[pair]["baseline"]["weeks"], rows, strict=True)]
                create("SUPPLIER_DELAY", scenario, pair, planned, rows, index,
                       {"purchase_order_id": po["purchase_order_id"], "supplier_id": po["supplier_id"],
                        "planned_receipt_on": planned, "expected_receipt_on": expected,
                        "late_days": (expected - planned).days,
                        "causal_comparison_available": isolated,
                        "production_changed_vs_baseline": (any(
                            (production["baseline"][pid] or {}).get(field) != (production["delayed"][pid] or {}).get(field)
                            for pid in production_ids for field in ("production_start", "production_completion")) if isolated else None),
                        "weekly_incremental_shortage": stock_impact,
                        "causes_additional_shortage_in_any_week": (any(w["additional_unserved_packs"] > TOLERANCE
                                                                       for w in stock_impact) if stock_impact is not None else None),
                        "impact_note": "Score includes downstream pair risk; only the selected PO has an isolated baseline/delay comparison."},
                       {"purchase_order": dict(po), "supply_links": pair_links, "production_comparison": production,
                        "changed_shipments_for_pair": changed if isolated else []},
                       [m for m in materials[pair[0]] if m["material_id"] == po["material_id"]])

    # Keep both signs: a delay can move shortage timing without increasing total horizon loss.
    impacts = []
    for pair, item in series.items():
        deltas = [{"week_start": a["week_start"], "baseline_unserved_packs": a["unserved_packs"],
                   "delayed_unserved_packs": b["unserved_packs"],
                   "additional_unserved_packs": b["unserved_packs"] - a["unserved_packs"],
                   "ending_stock_change_packs": b["ending_packs"] - a["ending_packs"]}
                  for a, b in zip(item["baseline"]["weeks"], item["delayed"]["weeks"], strict=True)]
        impacts.append({"sku_id": pair[0], "market_id": pair[1], "directly_linked": item["directly_linked"],
                        "net_additional_unserved_packs": sum(r["additional_unserved_packs"] for r in deltas), "weeks": deltas})
    alerts.sort(key=lambda a: (a["risk_score"] is None, -(a["risk_score"] or 0), a["impact_on"], a["alert_id"]))
    unscored = sum(a["score_status"] == "not_scored" for a in alerts)
    return {"disclaimer": comparison["disclaimer"], "as_of": as_of, "first_week": first,
            "weeks": comparison["weeks"], "policy": POLICY, "forecast": comparison["demand_source"],
            "scenario": comparison["scenario"], "assessment_coverage": comparison["assessment_coverage"],
            "assessment_status": "incomplete" if issues or unscored else "complete",
            "issues": issues, "unscored_alerts": unscored, "alerts": alerts,
            "counts_by_scenario": {s: dict(Counter(a["risk_type"] for a in alerts if a["scenario"] == s))
                                   for s in ("baseline", "delayed")},
            "scenario_impacts": impacts, "material_delay_evidence": comparison["material_evidence"],
            "changed_shipments": comparison["changed_shipments"],
            "limitations": ["Weekly buckets do not establish exact within-week stockout timing.",
                            "Expiry covers projected market stock and rejected market receipts; raw-material/DC exposure is not assessed.",
                            "Demand anomalies assess the latest completed week against eight preceding weeks.",
                            "Source dependency uses recorded supply metadata; alternative feasibility is not established.",
                            "Recovery time is a proxy; mitigation feasibility belongs to Week 7.",
                            "No upper-demand stress simulation is included; forecast intervals are shown as context.",
                            "Alerts are exported, not inserted into the working database."]}
