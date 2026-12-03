"""Command-line entry point for the synthetic control tower."""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .database import DEFAULT_DATABASE, DISCLAIMER, connect_database, initialize_database, market_supply_trace
from .dataset_export import DEFAULT_CONFIG, DEFAULT_OUTPUT, generate_dataset
from .forecast_release import generate_forecast_release
from .projections import compare_projections
from .reporting import comparison_json, write_dashboard
from .supply import day


def main() -> int:
    parser = argparse.ArgumentParser(description=DISCLAIMER)
    commands = parser.add_subparsers(dest="command")
    initialize = commands.add_parser("init-db", help="Create a new SQLite database")
    initialize.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    initialize.add_argument("--sample", action="store_true", help="Load the Week 2 sample records")
    generate = commands.add_parser("generate", help="Create a fresh Week 3 synthetic dataset")
    generate.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    generate.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    trace = commands.add_parser("trace", help="Trace a market shipment to its procurement records")
    trace.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    trace.add_argument("--shipment", required=True)
    compare = commands.add_parser("compare", help="Compare weekly baseline and API-delay inventory")
    compare.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    compare.add_argument("--as-of", type=day, help="Inventory cutoff (YYYY-MM-DD)")
    compare.add_argument("--weeks", type=int)
    compare.add_argument("--forecast", help="Select a forecast version available at the cutoff")
    compare.add_argument("--scenario", help="Select a stored API delay")
    compare.add_argument("--purchase-order", help="Override the API purchase order")
    compare.add_argument("--delay-days", type=int)
    compare.add_argument("--html", type=Path, help="Write a new offline comparison dashboard")
    risks = commands.add_parser("risks", help="Calculate Week 6 risks and evidence without changing the database")
    risks.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    risks.add_argument("--output", type=Path, required=True, help="New directory for JSON and offline review")
    risks.add_argument("--as-of", type=day)
    risks.add_argument("--weeks", type=int, default=26)
    risks.add_argument("--forecast")
    risks.add_argument("--scenario")
    risks.add_argument("--purchase-order")
    risks.add_argument("--delay-days", type=int)
    forecast = commands.add_parser("forecast", help="Evaluate and publish a Week 5 demand forecast")
    forecast.add_argument("--database", type=Path, required=True, help="Source database for an explicit forecast release replay")
    forecast.add_argument("--output", type=Path, required=True)
    forecast.add_argument("--as-of", type=day, help="Forecast publication cutoff (YYYY-MM-DD)")
    forecast.add_argument("--challengers", action="store_true", help="Also compare ARIMA, pooled LightGBM and damped smoothing (optional dependencies)")
    backtest = commands.add_parser("backtest", help="Rolling 26-week model comparison and inventory sensitivity")
    backtest.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    backtest.add_argument("--output", type=Path, required=True)
    calibrate = commands.add_parser("calibrate", help="Evaluate 52-residual ARIMA intervals and optionally add a forecast version")
    calibrate.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    calibrate.add_argument("--output", type=Path, required=True)
    calibrate.add_argument("--publish", action="store_true", help="Add the calibrated version to the source database; preserve existing versions")
    select = commands.add_parser("select-forecast", help="Choose the database's default prototype forecast")
    select.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    select.add_argument("--forecast", required=True)
    args = parser.parse_args()

    try:
        if args.command == "risks":
            from .risk_reporting import generate_risk_release
            report = generate_risk_release(args.database, args.output, as_of=args.as_of,
                                           forecast_id=args.forecast, weeks=args.weeks,
                                           scenario_id=args.scenario, po_id=args.purchase_order,
                                           delay_days=args.delay_days)
            print(f'Assessment: {report["assessment_status"]}; alerts: {len(report["alerts"])}')
            print(f'Review: {args.output / "review.html"}')
            print(DISCLAIMER)
            return 0
        if args.command == "select-forecast":
            from .forecast_selection import select_forecast
            with closing(connect_database(args.database)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                selected = select_forecast(db, args.forecast)
            print(f'Default prototype forecast: {selected["forecast_version_id"]} ({selected["model_name"]})')
            return 0
        if args.command == "calibrate":
            from .forecast_calibration import generate_calibrated_release
            report = generate_calibrated_release(args.database, args.output, args.publish,
                                                progress=lambda text: print(text, flush=True))
            print(f'Calibrated forecast: {report["forecast_version_id"]}; published: {report["published_to_source"]}')
            print(f'Review: {args.output / "review.html"}')
            return 0
        if args.command == "backtest":
            from .forecast_backtest import generate_backtest
            report = generate_backtest(args.database, args.output, progress=lambda text: print(text, flush=True))
            print(f'Development ranking: {report["development_ranking"]}')
            print(f'Review: {args.output / "review.html"}')
            print(DISCLAIMER)
            return 0
        if args.command == "init-db":
            initialize_database(args.database, sample=args.sample)
            print(f"Created {args.database}")
            return 0
        if args.command == "generate":
            database = generate_dataset(args.config, args.output)
            print(f"Created and validated {database}")
            print(DISCLAIMER)
            return 0
        if args.command == "forecast":
            report = generate_forecast_release(args.database, args.output, args.as_of, challengers=args.challengers)
            print(f'Published {report["forecast_rows"]} forecasts as {report["forecast_version_id"]} in {args.output}')
            print(DISCLAIMER)
            return 0
        if args.command == "compare":
            with closing(connect_database(args.database, read_only=True)) as connection:
                connection.execute("BEGIN")
                result = compare_projections(
                    connection, as_of=args.as_of, forecast_id=args.forecast, weeks=args.weeks,
                    scenario_id=args.scenario, po_id=args.purchase_order, delay_days=args.delay_days,
                )
            if args.html:
                write_dashboard(result, args.html)
                print(f"Created {args.html}\n{DISCLAIMER}")
            else:
                print(comparison_json(result))
            return 0
        if args.command == "trace":
            with closing(connect_database(args.database, read_only=True)) as connection:
                rows = market_supply_trace(connection, args.shipment)
            if not rows:
                parser.exit(1, f"No linked market supply records found for {args.shipment}.\n")
            print(json.dumps({"disclaimer": DISCLAIMER, "records": [dict(row) for row in rows]}, indent=2))
            return 0
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError, OverflowError) as error:
        parser.exit(1, f"{error}\n")

    print("Pharmaceutical Supply Chain Control Tower")
    print(DISCLAIMER)
    print("Use generate to create the dataset, forecast to publish demand, or compare to project inventory.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
