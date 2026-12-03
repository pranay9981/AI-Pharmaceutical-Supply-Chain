# Week 4 inventory and KPI comparison

Current workspace uses one database at `data/control_tower.sqlite3`. The release descriptions below record the original weekly deliveries. Reproduction commands create temporary or separate releases. Existing dashboards remain under their weekly output folders.

**Synthetic data for demonstration only. Not for operational decision making.**

Run from the repository root with Python 3.11 or later. If the Week 3 database is missing, create it with `python -m control_tower generate`.

```powershell
python -m control_tower compare --html data/output/week_04_v1/api_delay_comparison.html
python -m control_tower compare --database data/output/week_02_sample.sqlite3 --html data/output/week_04_v1/benchmark_comparison.html
```

Open either HTML file and expand a SKU–market panel to see its weekly chart, shortage table and shipment evidence. The dashboard works with JavaScript disabled. Each command reads its database in a single read-only transaction and creates a new file. Omit `--html` for JSON with the full weekly balances, supplier OTIF, capacity utilisation and evidence. Use a new HTML filename for a new run.

Use `--delay-days` to vary the saved scenario, `--purchase-order` to select another linked open API PO, and `--weeks` to shorten the horizon. `--as-of` selects the inventory cutoff and `--forecast` selects a version available at that date. The default cutoff is the latest inventory snapshot date. Use `python -m control_tower compare --help` for all options.

## Calculation conventions

| Measure | Convention |
|---|---|
| Opening inventory | Use the latest snapshot at or before the cutoff for each lot and location. Start from on-hand less reserved and blocked. Check material inspection, finished batch release, expiry, and minimum remaining shelf life. |
| Materials | Compare the BOM requirements with eligible opening stock and linked PO receipts. A receipt becomes usable after inspection. Opening lots with a PO reference are earmarked to requirements linked to that PO. Unlinked opening lots can be consumed by matching plant and material. Consumption uses earliest expiry first. |
| Production and receipts | Place each pending order at the earliest material-ready date with enough weekly line hours. Existing commitments beyond the orders being rescheduled retain their hours. Move completion, release and each planned shipment leg from that start, preserving planned durations and respecting the upstream arrival. Use planned released pack quantity for future batches. |
| Weekly inventory | Credit receipts that are eligible when they arrive. Before Sunday demand, remove stock that has expired or fallen below the market's shelf-life threshold. Consume eligible lots in earliest-expiry order. Ending packs = opening + receipts − ineligible − fulfilled. Unserved demand is recorded in its own week. |
| Demand and service | Use one demand series for both runs. The Week 2 fixture uses its stored forecast; the Week 3 dataset uses observed demand 52 weeks earlier. Service is total fulfilled divided by total demand. Days of supply uses ending stock divided by that week's daily demand rate. Both ratios are undefined when demand is zero. |
| Safety stock and recovery | A breach occurs when ending stock falls below its policy target. Recovery is the first subsequent week at or above target with zero unserved demand. |
| Supplier OTIF and utilisation | OTIF divides on-time, in-full orders by all orders received by the cutoff. Compare actual receipt to planned date and received quantity to ordered quantity. Utilisation divides committed hours by weekly net line hours. |

The scheduler uses the pilot's assigned lines, weekly capacity buckets, fixed routes and planned transport legs. It assumes demand is consumed once per week and uses the next full week or the first published fixture week. The Week 2 comparison reports its one SKU–market pair with fixture demand. The Week 3 comparison covers all 16 served pairs over 26 weeks. Projection results are generated as reports. Forecast fitting and publication remain in Week 5.

## Verified comparisons

| Dataset | Baseline | 14-day delay |
|---|---|---|
| Week 1 benchmark via Week 2 SQLite | Market arrival November 18. Ending packs 60, 160, 60. Service 100%. | 47.5 kg short at planned start. Market arrival November 25. Ending packs 60, 0, 100. Forty packs unserved, 86.67% service, and recovery in the week of November 23. |
| Week 3, SKU-10 / MKT-01 | Market arrival November 15. No shortage across the 26 weeks. | November 16 API receipt becomes usable November 17 after inspection. The finished shipment arrives November 23. Eleven packs unserved, 99.65% service, and recovery in the week of November 23. |

The expanded network checks cover 0-, 6-, 7-, 10- and 14-day delays. Six days still meets the production need date. Seven days reaches the site on the need date and clears inspection the next day. The comparison also verifies the unchanged paths and a different PO serving SKU-30 in MKT-08.

Run the automated checks with `python -B -m unittest discover -s tests -v`.
