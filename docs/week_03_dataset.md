# Week 3 synthetic dataset

Current workspace uses one database at `data/control_tower.sqlite3`. The release descriptions below record the original weekly deliveries. Reproduction commands create temporary or separate releases. Existing dashboards remain under their weekly output folders.

**Synthetic data for demonstration only. Not for operational decision making.**

The default release contains one fictional product family, two pack SKUs, 10 materials, six suppliers, four plants, three distribution centres and eight markets. Both SKUs serve all eight markets. The 1,664 historical demand rows cover 104 Mondays from November 4, 2024 through October 26, 2026. Planned orders and shipments cover the 26 weeks beginning November 2, 2026.

## Generate a release

```powershell
python -m control_tower generate
python -m control_tower generate --config examples/week_03_config.json --output data/output/week_03_replay
```

Use a new directory for each run. The default output is `data/output/week_03_v1/`. The manifest lists the configuration, seed, schema version, date ranges, table counts and SHA-256 checksums. The CSV directory contains one file per SQLite table, including headers for empty tables. SQLite also exposes the scenario and trace views.

| Planning input | Generation convention |
|---|---|
| Demand | Base demand varies by SKU and market. The generator applies trend, seasonality, a mature lifecycle factor, recurring seasonal uplifts and seeded noise. Each row retains its driver values. |
| Supply plan | Historical production follows realized synthetic demand. The first historical week builds a starting buffer. Future order quantities use demand from the corresponding week a year earlier. Forecast fitting and evaluation are scheduled for Week 5. |
| Materials | Each run has five requirements, including an API and packaging. Each requirement is linked to its own qualified PO. The two pack SKUs use separate material specifications for the fictional API. Baseline material is usable after one calendar day of inspection. |
| Capacity and distribution | Each order uses an eligible plant line with weekly capacity. Baseline production takes two calendar days, release takes one, and the two road legs take two and one days, respectively. |
| Inventory | The last historical Sunday, November 1, 2026, is the opening planning snapshot. Historical market demand consumes stock in earliest-expiry order. Manufacturing consumes raw material from its earmarked lot. Baseline reservations, quality blocks and in-transit balances at the weekly cutoff are zero. |

## API receipt delay

Set `api_delay.purchase_order_id` to an open API PO and `api_delay.days` to an integer delay in a copy of the [configuration](../examples/week_03_config.json), then pass that copy with `--config`. The default scenario moves `PO-P02-SKU-10-MKT-01-MAT-01` from November 2 to November 16, past its November 9 material need date. Query `scenario_purchase_order` for both receipt dates or trace the affected supply path:

```powershell
python -m control_tower trace --database data/control_tower.sqlite3 --shipment SHIP-P02-SKU-10-MKT-01-MKT
```

The export's `scenario_ground_truth.json` records the selected order, expected receipt dates and whether the receipt can pass inspection by the material need date. The [Week 1 fixture](../examples/api_delay_benchmark.json) contains hand-calculated quantities and downstream expectations for its own supply path. Week 4 will calculate downstream projections for the generated network.

## Validation

The generator checks SQLite integrity, foreign keys, coverage of the supply network, history and planning periods, material quantities and inspection dates, capacity, batch release and shipment chronology, inventory reconciliation, and scenario isolation. Results are recorded in `quality_report.json`. The test suite also checks same-seed file checksums, protection of existing exports, and cleanup after an invalid scenario target.
