from __future__ import annotations

from typing import Any

from db.models import Database, listing_ms_to_iso


def update_token_listing_dates(
    db: Database,
    conn,
    token_id: int,
    *,
    symbol: str,
    list_data: dict[str, Any],
    snapshot: dict[str, Any],
    client,
    captured_at: str,
    alpha_listed_at: str | None = None,
    existing=None,
) -> None:
    """Persist Alpha/spot/futures listing dates on tokens table."""
    listing_ms = list_data.get("listingTime")
    alpha_iso = alpha_listed_at or listing_ms_to_iso(listing_ms) if listing_ms else None
    if alpha_iso and (existing is None or not existing["alpha_listed_at"]):
        db.set_listing_date_if_empty(conn, token_id, "alpha_listed_at", alpha_iso)

    if snapshot.get("listing_cex") == 1 and (existing is None or not existing["spot_listed_at"]):
        spot_iso = client.get_spot_onboard_iso(symbol) or captured_at
        db.set_listing_date_if_empty(conn, token_id, "spot_listed_at", spot_iso)

    if snapshot.get("snapshot_source") == "live_no_futures_catalog":
        return
    if snapshot.get("has_futures") == 1 and (existing is None or not existing["futures_listed_at"]):
        fut_iso = client.get_futures_onboard_iso(symbol) or captured_at
        db.set_listing_date_if_empty(conn, token_id, "futures_listed_at", fut_iso)
