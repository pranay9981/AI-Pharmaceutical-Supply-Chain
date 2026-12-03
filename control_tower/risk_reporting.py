"""Static, offline risk review with reproducible JSON and source fingerprints."""

from contextlib import closing
from hashlib import sha256
from html import escape
from pathlib import Path

from .database import connect_database
from .reporting import comparison_json
from .risks import assess_risks


def risk_html(report):
    def pretty(value):
        return escape(comparison_json(value))

    cards = []
    for scenario in ("baseline", "delayed"):
        cards.append(f'<h2>{"Baseline" if scenario == "baseline" else "API-delay scenario"}</h2>')
        for a in report["alerts"]:
            if a["scenario"] != scenario:
                continue
            score = f'{a["risk_score"]:.2f} — {a["severity"]}' if a["risk_score"] is not None else "Not scored: missing evidence"
            label = f'{a["risk_type"]} · {a["sku_id"]} / {a["market_id"]} · {a["impact_on"]}'
            components = ''.join(f'<tr><td>{escape(k.replace("_", " "))}</td><td>{v if v is not None else "Missing"}</td>'
                                 f'<td>{a["weighted_points"][k] if v is not None else "Missing"}</td></tr>'
                                 for k, v in a["components"].items())
            detail = a["detail"]
            summary = ''
            if "unserved_packs" in detail:
                summary = (f'<p>Unserved demand: {detail["unserved_packs"]:.2f} packs. '
                           f'Baseline: {detail["baseline_unserved_packs"]:.2f}. '
                           f'Change: {detail["additional_unserved_vs_baseline"]:+.2f} packs.</p>'
                           f'<p>{escape(detail["cause_statement"])}</p>')
            elif a["risk_type"] == "SUPPLIER_DELAY":
                summary = (f'<p>{escape(detail["purchase_order_id"])}: planned {detail["planned_receipt_on"]}, '
                           f'expected {detail["expected_receipt_on"]}; {detail["late_days"]} days late.</p>')
                if detail['causal_comparison_available']:
                    summary += (f'<p>Changes linked production: {"Yes" if detail["production_changed_vs_baseline"] else "No"}. '
                                f'Adds shortage in at least one week: {"Yes" if detail["causes_additional_shortage_in_any_week"] else "No"}.</p>')
            elif a["risk_type"] == "DEMAND_ANOMALY":
                summary = (f'<p>Actual demand {detail["actual_packs"]} packs versus preceding eight-week median '
                           f'{detail["prior_median_packs"]}. Review signal, not proof of a problem.</p>')
            cards.append(f'<details class="alert"><summary>{escape(label)} — {escape(score)}'
                         f'{" · Next 4 weeks / ongoing" if a["next_four_weeks"] else ""}</summary>'
                         f'{summary}<table><thead><tr><th>Component</th><th>Value / 100</th><th>Weighted points</th></tr></thead>'
                         f'<tbody>{components}</tbody></table><p>Recovery: {escape(a["recovery"]["status"])}</p>'
                         f'<details><summary>Source records, forecast interval and calculation evidence</summary>'
                         f'<pre>{pretty(a)}</pre></details></details>')
    impacts = ''.join(f'<tr><td>{escape(i["sku_id"])}</td><td>{escape(i["market_id"])}</td>'
                      f'<td>{i["net_additional_unserved_packs"]:+.2f}</td></tr>' for i in report["scenario_impacts"])
    status = ('Incomplete assessment. Not assessed does not mean no shortage or no risk.'
              if report["assessment_status"] == "incomplete" else
              'Assessment complete for the stated scope. This does not mean no risk.')
    counts = ''.join(f'<tr><td>{kind}</td><td>{report["counts_by_scenario"]["baseline"].get(kind, 0)}</td>'
                     f'<td>{report["counts_by_scenario"]["delayed"].get(kind, 0)}</td></tr>'
                     for kind in ('SUPPLIER_DELAY', 'SAFETY_STOCK', 'STOCKOUT', 'EXPIRY', 'DEMAND_ANOMALY'))
    near = ''.join(f'<tr><td>{escape(a["scenario"])}</td><td>{escape(a["risk_type"])}</td>'
                   f'<td>{escape(a["sku_id"])} / {escape(a["market_id"])}</td><td>{a["impact_on"]}</td>'
                   f'<td>{format(a["risk_score"], ".2f") if a["risk_score"] is not None else "Not scored"}</td></tr>'
                   for a in report['alerts'] if a['next_four_weeks'])
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Week 6 risk review</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;color:#182b39;background:#f5f7f9;max-width:1120px;margin:auto;padding:24px}}
h1,h2{{color:#164e63}}.notice,.alert{{background:white;border:1px solid #b4c5cf;border-radius:8px;padding:16px;margin:12px 0}}
.notice{{border-left:5px solid #9a5b09}}summary{{cursor:pointer;font-weight:650}}table{{border-collapse:collapse;width:100%;margin:12px 0}}
th,td{{text-align:left;padding:8px;border-bottom:1px solid #ccd6dc}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;font-size:13px}}
@media(max-width:600px){{body{{padding:12px}}th,td{{padding:5px}}}}</style></head><body>
<h1>Week 6 risk review</h1><p>{escape(report['disclaimer'])}</p>
<p>Planning cutoff: {report['as_of']}. Horizon: {report['weeks']} weeks. Forecast: {escape(str(report['forecast']['forecast_version_id']))}.</p>
<div class="notice" role="status"><strong>{status}</strong><p>{report['assessment_coverage']['assessed_pairs']} of
{report['assessment_coverage']['expected_pairs']} pairs projected. {report['unscored_alerts']} alerts not scored.</p>
<pre>{pretty(report['issues'])}</pre></div>
<p>Scores express priority, not probability. Weekly alerts may describe the same underlying disruption; do not sum their scores or overlapping shortage quantities.</p>
<p>Central forecasts determine the main alerts. Published uncertainty bounds appear with each alert. No upper-demand stress test is included.</p>
<h2>Alert counts</h2><p>Inventory conditions are counted by week, SKU and market. Counts are not unique incidents.</p>
<table><thead><tr><th>Type</th><th>Baseline</th><th>API delay</th></tr></thead><tbody>{counts}</tbody></table>
<h2>Next four weeks and ongoing review signals</h2>
<table><thead><tr><th>Scenario</th><th>Type</th><th>SKU / market</th><th>Impact week/date</th><th>Score</th></tr></thead><tbody>{near}</tbody></table>
<h2>Additional shortage caused by the selected delay</h2>
<p>Net change over the horizon. Zero net change can still hide an earlier shortage; expand the weekly evidence below.</p>
<table><thead><tr><th>SKU</th><th>Market</th><th>Net additional unserved packs</th></tr></thead><tbody>{impacts}</tbody></table>
<details><summary>Weekly baseline versus delay changes</summary><pre>{pretty(report['scenario_impacts'])}</pre></details>
{''.join(cards)}
<h2>Scope and limitations</h2><ul>{''.join('<li>'+escape(s)+'</li>' for s in report['limitations'])}</ul>
<details><summary>Approved scoring configuration</summary><pre>{pretty(report['policy'])}</pre></details>
<p><a href="assessment.json">Full assessment JSON</a> · <a href="manifest.json">Source and output fingerprints</a></p>
</body></html>'''


def generate_risk_release(database, output, **options):
    database, output = Path(database), Path(output)
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}; choose a new directory")
    before = sha256(database.read_bytes()).hexdigest()
    with closing(connect_database(database, read_only=True)) as db:
        db.execute("BEGIN")
        report = assess_risks(db, **options)
    after = sha256(database.read_bytes()).hexdigest()
    if before != after:
        raise ValueError("Source database changed while assessing risks; no release written")
    payloads = {"assessment.json": comparison_json(report), "review.html": risk_html(report)}
    output.mkdir(parents=True, exist_ok=False)
    for name, content in payloads.items():
        (output / name).write_bytes(content.encode("utf-8"))
    manifest = {"source_sha256": before, "source_unchanged": True, "policy_version": report["policy"]["version"],
                "outputs": {name: sha256(content.encode("utf-8")).hexdigest() for name, content in payloads.items()}}
    (output / "manifest.json").write_text(comparison_json(manifest), encoding="utf-8")
    return report
