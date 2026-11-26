# Pharmaceutical Supply Chain Control Tower

**Synthetic data for demonstration only. Not for operational decision making.**

The control tower will help a planner see which markets could run short after an active pharmaceutical ingredient (API) delivery slips, trace the impact to supply records, and compare responses for human review.

## Publish and review the Week 5 forecast

```powershell
python -m control_tower forecast
```

Open `data/output/week_05_v1/forecast_review.html` for the holdout results and its linked inventory comparison. The [forecast model card](docs/week_05_forecast_model_card.md) records the models, evaluation split, and limitations.

## Compare baseline and API-delay inventory

```powershell
python -m control_tower compare --html data/output/week_04_v1/api_delay_comparison.html
```

Generate the Week 3 dataset first if it is missing. Open the resulting file to compare weekly inventory, shortage and service by SKU and market. The [Week 4 projection guide](docs/week_04_projection.md) covers the benchmark, assumptions, and alternate delay inputs.

## Generate the Week 3 dataset

From the repository root with Python 3.11 or later, run:

```powershell
python -m control_tower generate
python -m control_tower trace --database data/output/week_03_v1/control_tower.sqlite3 --shipment SHIP-P02-SKU-10-MKT-01-MKT
```

The generator writes SQLite, CSV files, a manifest, a quality report, and scenario ground truth to `data/output/week_03_v1/`. See the [Week 3 dataset guide](docs/week_03_dataset.md) for generation parameters and planning assumptions.

## Run the Week 2 sample

Run these commands from the repository root with Python 3.11 or later and SQLite 3.38 or later as bundled with Python.

```powershell
python -m control_tower init-db --sample --database data/output/week_02_sample.sqlite3
python -m control_tower trace --database data/output/week_02_sample.sqlite3 --shipment DEMO-SHIP-MKT
```

The first command creates the local sample database and refuses to overwrite an existing file. If the sample already exists, run the trace command directly. Omit `--sample` for an empty schema. The trace reads the market shipment’s linked batch, production, material requirements, and purchase orders.

Run the schema, sample, and generator checks with `python -B -m unittest discover -s tests -v`.

## Project references

- [Week 1 scope, architecture, glossary, and acceptance checks](docs/week_01_foundation.md)
- [Week 2 entity relationships, data dictionary, and scenario catalogue](docs/week_02_data_model.md)
- [Hand-calculated API-delay benchmark](examples/api_delay_benchmark.json)
- [12-week schedule and daily tasks](AI_Supply_Chain_Control_Tower_12_Week_Executive_Schedule.xlsx)
- Company brief (local reference)

The earlier implementation and dataset are available on `main`.
