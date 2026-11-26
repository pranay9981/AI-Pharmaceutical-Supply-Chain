"""Command-line entry point for the synthetic control tower."""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .database import DEFAULT_DATABASE, DISCLAIMER, connect_database, initialize_database, market_supply_trace
from .dataset_export import DEFAULT_CONFIG, DEFAULT_OUTPUT, generate_dataset
from .forecast_release import DEFAULT_FORECAST_OUTPUT, DEFAULT_SOURCE, generate_forecast_release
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
    compare.add_argument("--database", type=Path, default=DEFAULT_OUTPUT / "control_tower.sqlite3")
    compare.add_argument("--as-of", type=day, help="Inventory cutoff (YYYY-MM-DD)")
    compare.add_argument("--weeks", type=int)
    compare.add_argument("--forecast", help="Select a forecast version available at the cutoff")
    compare.add_argument("--scenario", help="Select a stored API delay")
    compare.add_argument("--purchase-order", help="Override the API purchase order")
    compare.add_argument("--delay-days", type=int)
    compare.add_argument("--html", type=Path, help="Write a new offline comparison dashboard")
    forecast = commands.add_parser("forecast", help="Evaluate and publish a Week 5 demand forecast")
    forecast.add_argument("--database", type=Path, default=DEFAULT_SOURCE, help="Read-only source database")
    forecast.add_argument("--output", type=Path, default=DEFAULT_FORECAST_OUTPUT)
    forecast.add_argument("--as-of", type=day, help="Forecast publication cutoff (YYYY-MM-DD)")
    args = parser.parse_args()

    try:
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
            report = generate_forecast_release(args.database, args.output, args.as_of)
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
