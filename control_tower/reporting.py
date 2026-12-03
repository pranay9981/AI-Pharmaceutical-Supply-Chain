"""Serialize a projection comparison for the CLI or offline dashboard."""

import json
from datetime import date
from html import escape
from pathlib import Path

DASHBOARD = Path(__file__).with_name("comparison.html")


def encode_date(value):
    if not isinstance(value, date):
        raise TypeError(f"Cannot serialize {type(value).__name__}")
    return value.isoformat()


def comparison_json(report):
    return json.dumps(report, default=encode_date, indent=2)


def display(value):
    if value is None:
        return "—"
    if isinstance(value, (int, float)):
        return f"{value:,.2f}".rstrip("0").rstrip(".")
    return escape(str(value))


def service(value):
    return "—" if value is None else f"{display(100 * value)}%"


def stock_chart(baseline, delayed):
    lines = [
        (baseline, "safety_stock_packs", "#56667b", "5 4", "Safety stock"),
        (baseline, "ending_packs", "#167777", "", "Baseline"),
        (delayed, "ending_packs", "#ac4b16", "8 3", "API delay"),
    ]
    maximum = max(1, *(row[key] for rows, key, _, _, _ in lines for row in rows))
    left, right, top, bottom = 67, 955, 18, 213

    def x(index):
        return left + (right - left) * index / (len(baseline) - 1) if len(baseline) > 1 else (left + right) / 2

    def y(value):
        return bottom - (bottom - top) * value / maximum

    legend = "".join(f'<span class="key" style="--swatch:{color}">{label}</span>'
                     for _, _, color, _, label in lines[1:] + lines[:1])
    svg = ['<svg viewBox="0 0 980 240" role="img" aria-label="Weekly ending stock in packs. Values follow in the table.">']
    for tick in range(5):
        value = maximum * tick / 4
        axis_y = y(value)
        svg.append(f'<path d="M {left} {axis_y:.2f} H {right}" stroke="#dce5ed"/>')
        svg.append(f'<text x="{left - 7}" y="{axis_y + 4:.2f}" text-anchor="end">{display(value)}</text>')
    interval = max(1, (len(baseline) + 9) // 10)
    for index in range(0, len(baseline), interval):
        label = baseline[index]["week_start"].strftime("%m-%d")
        svg.append(f'<text x="{x(index):.2f}" y="{bottom + 20}" text-anchor="middle">{label}</text>')
    for rows, key, color, dash, _ in lines:
        points = " ".join(f"{x(i):.2f},{y(row[key]):.2f}" for i, row in enumerate(rows))
        if len(rows) == 1:
            svg.append(f'<circle cx="{x(0):.2f}" cy="{y(rows[0][key]):.2f}" r="4" fill="{color}"/>')
        else:
            dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
            svg.append(f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="2.5"{dash_attr}/>')
    svg.append("</svg>")
    return f'<div class="legend">{legend}</div><div class="scroll">{"".join(svg)}</div>'


def weekly_table(baseline, delayed):
    headers = ("Week starting", "Demand", "Baseline receipts", "Delay receipts", "Baseline ending",
               "Delay ending", "Baseline unserved", "Delay unserved", "Safety stock")
    rows = []
    for base, delay in zip(baseline, delayed, strict=True):
        values = [base["demand_packs"], base["receipt_packs"], delay["receipt_packs"], base["ending_packs"],
                  delay["ending_packs"], base["unserved_packs"], delay["unserved_packs"], base["safety_stock_packs"]]
        cells = [f'<th scope="row">{display(base["week_start"])}</th>']
        for index, value in enumerate(values):
            shortage = ' class="shortage"' if index in (5, 6) and value > 0 else ""
            cells.append(f"<td{shortage}>{display(value)}</td>")
        rows.append(f'<tr>{"".join(cells)}</tr>')
    columns = "".join(f'<th scope="col">{heading}</th>' for heading in headers)
    return (f'<div class="scroll" tabindex="0" aria-label="Scrollable weekly inventory table">'
            f'<table><thead><tr>{columns}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>')


def pair_panel(item, report, *, open_panel):
    baseline, delayed = item["baseline"], item["delayed"]
    metrics = (
        ("Service · baseline / delay", f'{service(baseline["service_fraction"])} / {service(delayed["service_fraction"])}'),
        ("Unserved packs · baseline / delay", f'{display(baseline["unserved_packs"])} / {display(delayed["unserved_packs"])}'),
        ("First delay safety-stock breach", display(delayed["first_safety_stock_breach_week"])),
        ("Delay recovery week", display(delayed["recovery_week"])),
    )
    cards = "".join(f'<dl class="metric"><dt>{title}</dt><dd>{value}</dd></dl>' for title, value in metrics)
    sku, market = item["sku_id"], item["market_id"]
    changes = []
    for change in report["changed_shipments"]:
        base, delay = change["baseline"], change["delayed"]
        if (delay["sku_id"], delay["market_id"]) == (sku, market):
            changes.append(f'<li>{display(base["shipment_id"])} · Batch {display(base["batch_id"])} · '
                           f'Market arrival {display(base["finished_arrival_on"])} → '
                           f'{display(delay["finished_arrival_on"])}</li>')
    shipment_evidence = f'<h2>Changed shipments</h2><ul>{"".join(changes)}</ul>' if changes else ""
    state = " open" if open_panel else ""
    linked = " · Linked to the selected PO" if item["directly_linked"] else ""
    return f"""
<details{state}>
  <summary>{display(sku)} / {display(market)}{linked}</summary>
  <div class="metrics">{cards}</div>
  <h2>Weekly ending stock</h2>
  {stock_chart(baseline["weeks"], delayed["weeks"])}
  <h2>Weekly inventory and shortage</h2>
  {weekly_table(baseline["weeks"], delayed["weeks"])}
  {shipment_evidence}
</details>"""


def purchase_order_evidence(report):
    selected = report["scenario"]
    evidence = [f'{display(selected["purchase_order_id"])} · Receipt '
                f'{display(selected["baseline_expected_material_receipt"])} → '
                f'{display(selected["expected_material_receipt"])} · Inspection '
                f'{display(selected["inspection_days"])} day(s)']
    for item in report["material_evidence"]:
        baseline, delayed = (item[key] or {} for key in ("baseline", "delayed"))
        req_id = item["requirement_id"]
        base_req, delay_req = (
            next((req for req in order.get("requirements", []) if req["requirement_id"] == req_id), {})
            for order in (baseline, delayed)
        )
        evidence.append(
            f'{display(req_id)} · Planned-start material shortfall '
            f'{display(base_req.get("shortfall_on_planned_start"))} → '
            f'{display(delay_req.get("shortfall_on_planned_start"))} '
            f'{display(delay_req.get("unit") or base_req.get("unit") or "")} · '
            f'{display(item["production_order_id"])} start {display(baseline.get("production_start"))} → '
            f'{display(delayed.get("production_start"))}'
        )
    return "".join(f"<li>{entry}</li>" for entry in evidence)


def assessment_notice(report):
    missing = report.get("unprojected_pairs", [])
    assessed = len(report["series"])
    total = assessed + len(missing)
    if not missing:
        return (f'<section aria-label="Assessment coverage"><h2>Assessment coverage</h2>'
                f'<p>All {total} SKU-market pairs were assessed. See each result for shortages and safety-stock breaches.</p></section>')
    items = "".join(f'<li><strong>{display(pair["sku_id"])} / {display(pair["market_id"])}</strong>'
                    ' — Not assessed: no demand forecast is available for this pair in the selected projection horizon.</li>'
                    for pair in missing)
    return (f'<section class="assessment-warning" role="alert" aria-labelledby="assessment-warning-title">'
            f'<h2 id="assessment-warning-title">Incomplete assessment: missing forecast data</h2>'
            f'<p>{assessed} of {total} SKU-market pairs were assessed; {len(missing)} could not be assessed.</p>'
            f'<ul>{items}</ul><p>Not assessed does not mean no shortage or no risk. '
            'The results below cover only the assessed pairs. Supply the missing forecast data and rerun the comparison.</p></section>')


def write_dashboard(report, path):
    demand = report["demand_source"]
    source = demand["model_name"].replace("_", " ")
    if demand["forecast_version_id"]:
        source += f' · {demand["forecast_version_id"]}'
    ordered = sorted(report["series"], key=lambda item: not item["directly_linked"])
    pairs = "".join(pair_panel(item, report, open_panel=index == 0) for index, item in enumerate(ordered))
    content = f"""
{assessment_notice(report)}
<section aria-label="Comparison settings">
  <h2>SKU and market</h2>
  <p class="metadata">Cutoff {display(report["as_of"])} · {display(report["weeks"])} weeks ·
    {display(source)} · +{display(report["scenario"]["delay_days"])} days</p>
  <p class="metadata">Expand a SKU and market below to see its weekly results.</p>
</section>
{pairs}
<section><h2>Selected purchase order and supply evidence</h2><ul>{purchase_order_evidence(report)}</ul></section>"""
    write_report(path, "API receipt delay comparison", content)


def write_report(path, title, content):
    html = (DASHBOARD.read_text(encoding="utf-8")
            .replace("{{title}}", escape(title)).replace("{{comparison}}", content, 1))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(html)
