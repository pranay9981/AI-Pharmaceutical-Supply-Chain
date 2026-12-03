"""Export the offline ERD and branching API-delay learning guide, read-only.

Run: python -B -m control_tower.learning_guide
"""

import base64
import hashlib
import json
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .database import DEFAULT_DATABASE, connect_database
from .inventory import opening_inventory
from .learning_content import TABLES, column_meaning
from .projections import compare_projections
from .reporting import encode_date


# Table rectangles measured in the user's accepted Mermaid PNG, normalized to
# a 3000 x 2673 preview. The source image is embedded unchanged in the output.
ERD_BOXES = {
    'market_supply_trace':[1245,29,1451,329], 'scenario_purchase_order':[2295,72,2595,286],
    'dataset':[220,114,397,244], 'location':[415,178,579,329], 'product':[2144,178,2276,329],
    'sku':[2049,398,2191,569], 'route':[193,405,341,555], 'market':[2299,440,2511,527],
    'production_line':[406,445,598,553], 'capacity':[287,638,514,810], 'material':[743,638,879,831],
    'sku_line':[603,681,705,746], 'supplier':[1474,702,1595,831],
    'production_order':[571,910,778,1252], 'bill_of_material':[880,981,1041,1110],
    'supplier_material':[1059,981,1239,1110], 'sku_market':[2204,1066,2424,1174],
    'forecast_version':[1858,1123,1993,1252], 'scenario':[1463,1144,1591,1252],
    'purchase_order':[1110,1331,1333,1651], 'demand_forecast':[1865,1331,2054,1545],
    'demand_history':[2409,1331,2636,1524], 'batch':[570,1379,779,1635],
    'material_requirement':[842,1405,981,1577], 'planning_run':[2129,1446,2391,1575],
    'requirement_purchase_order':[1024,1720,1168,1828], 'api_receipt_delay':[1304,1720,1539,1871],
    'risk_event':[2365,1720,2644,2084], 'shipment':[343,1727,552,2069],
    'inventory_projection':[1638,1741,1912,2041], 'inventory_lot':[573,1797,747,1969],
    'inventory_snapshot':[3,2192,203,2385], 'risk_evidence':[976,2192,1241,2470],
    'recommendation':[2699,2199,2997,2456], 'recommendation_review':[2716,2519,2979,2670],
}


def export(output=Path('docs/api_delay_learning_guide.html')):
    before = hashlib.sha256(DEFAULT_DATABASE.read_bytes()).hexdigest()
    with closing(connect_database(DEFAULT_DATABASE, read_only=True)) as db:
        db.execute('BEGIN')
        # This authored teaching snapshot uses the original regression example,
        # independently of the model selected for current prototype planning.
        result = compare_projections(db, forecast_id='FCST-W05-20261101-29603fd0')
        linked = [p for p in result['series'] if p['directly_linked']]
        if len(linked) != 1 or len(result['material_evidence']) != 1:
            raise ValueError('This authored guide expects the current single-path pilot. Review content for a changed scenario.')
        pair = linked[0]
        po = result['scenario']['purchase_order_id']
        order = result['material_evidence'][0]['production_order_id']
        expected = ('PO-P02-SKU-10-MKT-01-MAT-01', 'SKU-10', 'MKT-01', 14)
        if (po, pair['sku_id'], pair['market_id'], result['scenario']['delay_days']) != expected:
            raise ValueError('Scenario differs from the authored teaching example; update the story before exporting.')
        # The teaching prose deliberately includes hand-worked numbers. Refuse
        # to silently publish stale explanations after these inputs change.
        planned = dict(db.execute('SELECT * FROM production_order WHERE production_order_id=?',(order,)).fetchone())
        batch = dict(db.execute('SELECT * FROM batch WHERE production_order_id=?',(order,)).fetchone())
        recipe = dict(db.execute("SELECT * FROM bill_of_material WHERE sku_id='SKU-10' AND material_id='MAT-01'").fetchone())
        policy = dict(db.execute("SELECT * FROM sku_market WHERE sku_id='SKU-10' AND market_id='MKT-01'").fetchone())
        checks = [
            str(result['as_of'])=='2026-11-01',
            planned['planned_quantity_packs']==140, planned['planned_hours']==5,
            planned['planned_start_on']=='2026-11-09', planned['planned_completion_on']=='2026-11-11',
            batch['planned_quantity_packs']==137, batch['quality_status']=='PENDING',
            recipe['batch_size_packs']==100, recipe['quantity_per_batch']==1, recipe['scrap_factor_pct']==0,
            policy['safety_stock_packs']==50, policy['minimum_remaining_shelf_life_days']==60,
            str(result['scenario']['baseline_expected_material_receipt'])=='2026-11-02',
            result['scenario']['inspection_days']==1,
            result['material_evidence'][0]['delayed']['production_start'].isoformat()=='2026-11-17',
            pair['baseline']['weeks'][0]['opening_packs']==100,
            all(pair['baseline']['weeks'][i]['unserved_packs']==0 for i in (1,2)),
            all(r['net_available_hours']==112 for r in db.execute("SELECT net_available_hours FROM capacity WHERE line_id='LINE-PLT-01' AND week_start IN ('2026-11-09','2026-11-16')")),
        ]
        if not all(checks):
            raise ValueError('Teaching-example inputs changed. Update the authored explanations before rebuilding this guide.')
        schemas = {}
        for obj in db.execute("SELECT name,type,sql FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name"):
            name = obj['name']
            columns = [dict(r) for r in db.execute(f'PRAGMA table_xinfo("{name}")')]
            pk = [r['name'] for r in sorted(columns, key=lambda r:r['pk']) if r['pk']]
            fks = {}
            for r in db.execute(f'PRAGMA foreign_key_list("{name}")'):
                fks.setdefault(r['id'], []).append(dict(r))
            for col in columns:
                col['meaning'] = column_meaning(name, col['name'])
            purpose, grain, role, origin, caution = TABLES[name]
            schemas[name] = dict(name=name, type=obj['type'], sql=obj['sql'], columns=columns,
                pk=pk, fks=list(fks.values()), count=db.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0],
                purpose=purpose, grain=grain, role=role, origin=origin, caution=caution, rows=[])
        assert set(schemas) == set(TABLES) == set(ERD_BOXES)
        # Start with scenario-linked examples, then capture their parent records.
        filters = {
            'product':("product_id='PROD-01'",()), 'sku':("sku_id='SKU-10'",()),
            'location':("location_id IN ('PLT-01','DC-01','MKT-01')",()),
            'market':("market_id='MKT-01'",()), 'material':("material_id='MAT-01'",()),
            'supplier':("supplier_id='SUP-01'",()),
            'supplier_material':("supplier_id='SUP-01' AND material_id='MAT-01'",()),
            'bill_of_material':("sku_id='SKU-10'",()),
            'sku_line':("sku_id='SKU-10' AND line_id='LINE-PLT-01'",()),
            'production_line':("line_id='LINE-PLT-01'",()),
            'sku_market':("sku_id='SKU-10' AND market_id='MKT-01'",()),
            'route':("route_id IN ('PLT-01-DC-01','DC-01-MKT-01')",()),
            'production_order':('production_order_id=?',(order,)),
            'purchase_order':("purchase_order_id LIKE 'PO-P02-SKU-10-MKT-01-%'",()),
            'material_requirement':('production_order_id=?',(order,)),
            'requirement_purchase_order':("purchase_order_id LIKE 'PO-P02-SKU-10-MKT-01-%'",()),
            'capacity':("line_id='LINE-PLT-01' AND week_start IN ('2026-11-09','2026-11-16')",()),
            'batch':('production_order_id=?',(order,)),
            'shipment':("batch_id='BATCH-P02-SKU-10-MKT-01'",()),
            'inventory_lot':("lot_id IN ('LOT-BATCH-H208-SKU-10-MKT-01','LOT-PO-P01-SKU-10-MKT-01-MAT-01','LOT-PO-P01-SKU-10-MKT-05-MAT-01')",()),
            'inventory_snapshot':("lot_id IN ('LOT-BATCH-H208-SKU-10-MKT-01','LOT-PO-P01-SKU-10-MKT-01-MAT-01','LOT-PO-P01-SKU-10-MKT-05-MAT-01') AND snapshot_on='2026-11-01'",()),
            'demand_history':("sku_id='SKU-10' AND market_id='MKT-01' AND week_start>='2026-10-12'",()),
            'demand_forecast':("sku_id='SKU-10' AND market_id='MKT-01'",()),
            'scenario_purchase_order':('purchase_order_id=?',(po,)),
            'market_supply_trace':('purchase_order_id=?',(po,)),
        }
        def add(name, row):
            row = dict(row)
            if row not in schemas[name]['rows']:
                schemas[name]['rows'].append(row)
                return True
            return False
        for name in schemas:
            where, args = filters.get(name, ('1=1', ()))
            sort = schemas[name]['pk'] or [c['name'] for c in schemas[name]['columns']]
            query = f'SELECT * FROM "{name}" WHERE {where} ORDER BY ' + ','.join(f'"{c}"' for c in sort) + ' LIMIT 30'
            for row in db.execute(query,args): add(name,row)
        changed = True
        while changed:
            changed = False
            for name, schema in schemas.items():
                for row in schema['rows'][:]:
                    for fk in schema['fks']:
                        fk.sort(key=lambda r:r['seq'])
                        parent = fk[0]['table']
                        parent_cols = [r['to'] or schemas[parent]['pk'][r['seq']] for r in fk]
                        values = [row[r['from']] for r in fk]
                        if any(v is None for v in values): continue
                        where = ' AND '.join(f'"{col}"=?' for col in parent_cols)
                        found = db.execute(f'SELECT * FROM "{parent}" WHERE {where}', values).fetchone()
                        if found is None: raise ValueError(f'Missing linked example {name} -> {parent}')
                        changed = add(parent,found) or changed
        raw, finished = opening_inventory(db,result['as_of'])
        raw_summary = []
        for lot in raw.get(('PLT-01','MAT-01'),[]):
            raw_summary.append(dict(lot_id=lot.lot_id, quantity=lot.quantity, expiry_on=lot.expiry_on,
                purchase_order_id=lot.purchase_order_id,
                linked=(lot.purchase_order_id is None or lot.purchase_order_id==po),
                eligible_on_need=lot.eligible(result['material_evidence'][0]['delayed']['requirements'][0]['need_on'])))
        data = dict(tables=schemas, comparison=result, pair=pair,
            raw_stock=raw_summary, opening_finished=[vars(l) for l in finished[('SKU-10','MKT-01')]],
            generated=datetime.now(timezone.utc).isoformat(), database_sha256=before,
            erd_boxes=ERD_BOXES,
            unchanged_pairs=sum(p['baseline']==p['delayed'] for p in result['series'] if not p['directly_linked']))
        assert not result['unprojected_pairs']
        assert data['unchanged_pairs'] == 15
        for run in ('baseline','delayed'):
            for week in pair[run]['weeks']:
                assert abs(week['opening_packs']+week['receipt_packs']-week['ineligible_packs']-week['fulfilled_packs']-week['ending_packs']) < 1e-6
                assert abs(week['demand_packs']-week['fulfilled_packs']-week['unserved_packs']) < 1e-6
    template = Path(__file__).with_name('learning_guide.html').read_text(encoding='utf-8')
    image = base64.b64encode(Path('docs/current_database_erd.png').read_bytes()).decode('ascii')
    html = template.replace('__GUIDE_DATA__',json.dumps(data,default=encode_date).replace('<','\\u003c'))
    html = html.replace('__ERD_IMAGE__',image)
    output.write_text(html,encoding='utf-8')
    assert hashlib.sha256(DEFAULT_DATABASE.read_bytes()).hexdigest()==before
    print(f'Created {output}; {len(schemas)} guides, {sum(len(s["columns"]) for s in schemas.values())} field explanations, {sum(len(s["rows"]) for s in schemas.values())} linked example records. Database unchanged.')


if __name__ == '__main__':
    export()
