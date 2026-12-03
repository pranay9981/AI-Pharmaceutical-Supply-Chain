"""Explicit database-scoped prototype forecast selection."""


def selected_forecast_id(db):
    # Historical databases remain readable without an implicit schema mutation.
    if "default_forecast_version_id" not in {r[1] for r in db.execute("PRAGMA table_info(dataset)")}:
        return None
    row = db.execute("SELECT default_forecast_version_id FROM dataset WHERE singleton=1").fetchone()
    return row[0] if row else None


def select_forecast(db, version):
    """Validate full planning coverage, then set metadata. Caller owns transaction."""
    from .projections import demand_series
    from .supply import day, monday
    from .inventory import WEEK

    cutoff = db.execute("SELECT max(snapshot_on) FROM inventory_snapshot").fetchone()[0]
    if cutoff is None:
        raise ValueError("Cannot select a planning forecast without an inventory cutoff")
    as_of = day(cutoff)
    demand, source, first, horizon = demand_series(db, as_of, version, None)
    pairs = {tuple(r) for r in db.execute("SELECT sku_id, market_id FROM sku_market")}
    if set(demand) != pairs or first != monday(as_of) + WEEK or horizon < 26:
        raise ValueError("Selected forecast must cover every served pair for at least 26 weeks from the planning cutoff")
    if "default_forecast_version_id" not in {r[1] for r in db.execute("PRAGMA table_info(dataset)")}:
        db.execute("ALTER TABLE dataset ADD COLUMN default_forecast_version_id TEXT REFERENCES forecast_version(forecast_version_id)")
    result = db.execute("UPDATE dataset SET default_forecast_version_id=? WHERE singleton=1", (version,))
    if result.rowcount != 1:
        raise ValueError("Missing dataset metadata row")
    return source
