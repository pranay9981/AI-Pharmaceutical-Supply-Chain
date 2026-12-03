"""Publish a forecast and linked comparison in a new local release directory."""

import csv
from contextlib import ExitStack, closing
from pathlib import Path

from .database import connect_database
from .dataset_export import DEFAULT_OUTPUT, write_json
from .forecasting import publish_forecasts
from .projections import compare_projections
from .reporting import display, service, write_dashboard, write_report
from .supply import day

DEFAULT_SOURCE = DEFAULT_OUTPUT / "control_tower.sqlite3"
DEFAULT_FORECAST_OUTPUT = Path("data/output/week_05_v1")


def write_csv(path, rows):
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def metrics_table(headers, rows):
    heading = "".join(f'<th scope="col">{label}</th>' for label in headers)
    content = "".join(f'<tr><th scope="row">{row[0]}</th>'
                      + "".join(f"<td>{value}</td>" for value in row[1:]) + "</tr>" for row in rows)
    return (f'<div class="scroll" tabindex="0" aria-label="Scrollable forecast metrics">'
            f'<table><thead><tr>{heading}</tr></thead><tbody>{content}</tbody></table></div>')


def write_forecast_review(path, report):
    selected = report["selected_model"]
    heldout = report["holdout"][selected]
    models = []
    for model, metrics in report["holdout"].items():
        models.append((display(model.replace("_", " ")) + (" · selected" if model == selected else ""),
                       service(report["validation"][model]["wape"]), service(metrics["wape"]),
                       service(metrics["bias"]), display(metrics["mae_packs"])))
    ranked = sorted(report["holdout_by_pair"],
                    key=lambda row: (row["wape"] is None, -(row["wape"] or 0)))
    series = [(f'{display(row["sku_id"])} / {display(row["market_id"])}',
               service(row["wape"]), service(row["baseline_wape"]), service(row["bias"]),
               service(row["interval_coverage"])) for row in ranked]
    content = f"""
<section>
  <h2>{display(selected.replace("_", " "))}</h2>
  <p class="metadata">{display(report["forecast_version_id"])} · First forecast week
    {display(report["forecast_first_week"])} · Last forecast week {display(report["forecast_last_week"])}</p>
  <p><a href="api_delay_comparison.html">Open the inventory and delay comparison</a></p>
</section>
<div class="metrics">
  <dl class="metric"><dt>Holdout WAPE</dt><dd>{service(heldout["wape"])}</dd></dl>
  <dl class="metric"><dt>Holdout bias</dt><dd>{service(heldout["bias"])}</dd></dl>
  <dl class="metric"><dt>Observed interval coverage</dt><dd>{service(report["holdout_interval_coverage"])}</dd></dl>
</div>
<section>
  <h2>Model evaluation</h2>
  <p>{display(report.get("evaluation_status", "Fixed-origin validation selection and holdout evaluation."))}</p>
  {metrics_table(("Model", "Validation WAPE", "Holdout WAPE", "Holdout bias", "Holdout MAE (packs)"), models)}
</section>
<section>
  <h2>Holdout error by SKU and market</h2>
  {metrics_table(("SKU and market", "Selected WAPE", "Seasonal-naïve WAPE", "Bias", "Interval coverage"), series)}
</section>"""
    write_report(path, "Demand forecast review", content)


def generate_forecast_release(source, output, as_of=None, challengers=False):
    output.mkdir(parents=True, exist_ok=False)
    with ExitStack() as rollback:
        rollback.callback(output.rmdir)
        paths = {name: output / name for name in (
            "control_tower.sqlite3", "forecast_evaluation.json", "holdout_predictions.csv",
            "demand_forecast.csv", "forecast_review.html", "api_delay_comparison.html",
        )}
        for path in paths.values():
            rollback.callback(path.unlink, missing_ok=True)

        database = paths["control_tower.sqlite3"]
        with closing(connect_database(source, read_only=True)) as original:
            database.touch(exist_ok=False)
            with closing(connect_database(database)) as db:
                original.backup(db)
                with db:
                    report, holdout, published = publish_forecasts(db, as_of, challengers=challengers)
                    report["source_dataset_version"] = db.execute(
                        "SELECT dataset_version FROM dataset"
                    ).fetchone()[0]
                    if db.execute("PRAGMA foreign_key_check").fetchone():
                        raise ValueError("Forecast release contains broken foreign keys")
                comparison = compare_projections(db, as_of=day(report["issued_on"]),
                                                 forecast_id=report["forecast_version_id"])
                report["comparison"] = {
                    "forecast_version_id": comparison["demand_source"]["forecast_version_id"],
                    "sku_market_pairs": len(comparison["series"]), "weeks": comparison["weeks"],
                    "changed_shipments": len(comparison["changed_shipments"]),
                }
        write_csv(paths["demand_forecast.csv"], published)
        write_csv(paths["holdout_predictions.csv"], holdout)
        write_forecast_review(paths["forecast_review.html"], report)
        write_dashboard(comparison, paths["api_delay_comparison.html"])
        write_json(paths["forecast_evaluation.json"], report)
        rollback.pop_all()
    return report
