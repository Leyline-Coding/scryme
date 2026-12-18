"""Command-line entrypoint for operational tasks.

Usage:
    python -m src.cli ingest [--force]      # download + ingest Default Cards bulk
    python -m src.cli backfill-images       # cache images for owned cards
    python -m src.cli queue-backfill-images # queue image downloads for owned cards (concurrent)
    python -m src.cli seed-demo            # add the curated demo collection
"""

from __future__ import annotations

import argparse
import asyncio

from sqlalchemy import select

from src.demo import seed_demo, seed_demo_decks, seed_demo_featured_sets
from src.scryfall.images import ImageCache
from src.scryfall.ingest import ingest_default_cards, last_ingest_age_days


async def _ingest(force: bool, min_age_days: int | None = None) -> None:
    if min_age_days is not None:
        age = await last_ingest_age_days()
        if age is not None and age < min_age_days:
            print(f"Card data is {age:.0f} day(s) old (under {min_age_days}); skipping ingest.")
            return
        force = True  # stale (or never ingested): refresh regardless of the 24h guard
    result = await ingest_default_cards(force=force)
    if result.skipped:
        print(f"Skipped (cached); {result.card_count} cards already ingested.")
    else:
        print(f"Ingested {result.card_count} cards.")


async def _backfill_images() -> None:
    fetched = await ImageCache().backfill_owned()
    print(f"Cached {fetched} new images.")

async def _queue_backfill_images(size: str = "normal", limit: int | None = None) -> None:
    """Queue image downloads for owned cards using a background queue system."""
    from src.background_service import queue_service
    from src.db import SessionLocal
    from src.models import Card, CollectionCard

    # Get list of card IDs to download
    async with SessionLocal() as session:
        stmt = (
            select(Card)
            .join(CollectionCard, CollectionCard.scryfall_id == Card.scryfall_id)
            .where(Card.image_status != "cached")
            .distinct()
        )
        if limit:
            stmt = stmt.limit(limit)
        cards = (await session.execute(stmt)).scalars().all()

    card_ids = [str(card.scryfall_id) for card in cards]

    # Generate a unique job ID
    import uuid
    job_id = f"image_download_{uuid.uuid4().hex[:8]}"

    # Use existing queue_service with new job type
    queue_service(job_id, "backfill-image", card_ids, size=size)
    print(f"Queued {len(card_ids)} image downloads with job ID: {job_id}")


async def _seed_demo() -> None:
    added = await seed_demo()
    print(f"Added {added} cards to the demo collection.")
    decks = await seed_demo_decks()
    print(f"Created {decks} example deck(s).")
    for name, count in (await seed_demo_featured_sets()).items():
        if count:
            print(f"Added {count} cards from {name}.")


async def _snapshot_prices() -> None:
    from src.prices import take_snapshot

    snap = await take_snapshot()
    if snap is None:
        print("No owned cards; nothing to snapshot.")
    else:
        print(f"Captured snapshot: ${snap.total_usd:,.2f} across {snap.card_count} cards.")


async def _seed_price_history(months: int) -> None:
    from src.db import SessionLocal
    from src.prices import seed_price_history

    async with SessionLocal() as session:
        n = await seed_price_history(session, months=months)
    print(f"Seeded {n} monthly price snapshots with per-card history."
          if n else "No owned, priced cards; nothing to seed.")


async def _refresh_fx() -> None:
    from src.fx import FX_RATES, refresh_fx_rates

    n = await refresh_fx_rates(force=True)
    if n:
        rates = ", ".join(f"{c}={FX_RATES[c]:.4f}" for c in sorted(FX_RATES))
        print(f"Refreshed {n} FX rate(s): {rates}")
    else:
        print("FX rates unchanged (fetch failed or nothing returned).")


async def _backfill_fx_history(code: str | None) -> None:
    from src.db import SessionLocal
    from src.fx import HIST_CODES, ensure_fx_history
    from src.prices import earliest_snapshot_date

    codes = [code.lower()] if code else list(HIST_CODES)
    async with SessionLocal() as session:
        start = await earliest_snapshot_date(session)
        if start is None:
            print("No price snapshots yet; nothing to backfill.")
            return
        for c in codes:
            ok = await ensure_fx_history(session, c, start)
            print(f"{c}: {'ok' if ok else 'no data (fetch failed?)'}")


async def _prune_digital() -> None:
    from src.scryfall.ingest import prune_digital_only

    removed = await prune_digital_only()
    print(f"Removed {removed} digital-only (Arena/MTGO) card(s).")


async def _backfill_embeddings(scope: str) -> None:
    from src.embeddings import run_backfill

    try:
        count = await run_backfill(scope)
    except RuntimeError as exc:
        print(f"Error: {exc}")
        return
    print(f"Embedded {count} card(s) ({scope}).")


async def _backfill_rules(file_path: str | None) -> None:
    from src.rules_rag import run_backfill_rules

    try:
        count = await run_backfill_rules(file_path)
    except RuntimeError as exc:
        print(f"Error: {exc}")
        return
    print(f"Embedded {count} comprehensive-rules chunk(s).")


async def _backfill_mtgjson_ids() -> None:
    from src.market_prices import backfill_mtgjson_ids

    n = await backfill_mtgjson_ids(force=True)
    print(f"Mapped {n} card(s) to MTGJSON ids (needed for Card Kingdom prices).")


async def _sync_market_prices(force: bool) -> None:
    from src.market_prices import sync_market_prices

    result = await sync_market_prices(force=force)
    print("Synced market prices: "
          f"Card Kingdom {result.get('cardkingdom', 0)}, ManaPool {result.get('manapool', 0)}.")
    if result.get("cardkingdom", 0) == 0:
        print("  (Card Kingdom empty? run `backfill-mtgjson-ids` once first.)")


async def _sync_scanner_assets(force: bool) -> None:
    from src.scanner_assets import ScannerAssetError, status, sync_scanner_assets

    try:
        result = await sync_scanner_assets(force=force)
    except ScannerAssetError as exc:
        raise SystemExit(f"Scanner assets not synced: {exc}") from exc
    state = status()
    if result.get("skipped"):
        print("Scanner assets are up to date (checked recently; use --force to check again).")
    else:
        print(f"Synced scanner assets: {result['downloaded']} file(s) downloaded.")
    print(f"  catalog version {state['catalog_version']}, {state['catalog_rows']} cards.")


async def _refresh_sets() -> None:
    from src.db import SessionLocal
    from src.set_calendar import refresh_sets

    async with SessionLocal() as session:
        n = await refresh_sets(session, force=True)
    print(f"Synced {n} set(s) for the release calendar.")


async def _backup(directory: str | None, passphrase: str | None) -> None:
    from pathlib import Path

    from src.backup import take_disk_backup
    from src.config import get_settings

    settings = get_settings()
    target = Path(directory) if directory else settings.backup_dir
    if target is None:
        print("No backup directory. Pass --dir or set SCRYME_BACKUP_DIR.")
        return
    path = await take_disk_backup(target, keep=settings.backup_keep,
                                  passphrase=passphrase or settings.backup_passphrase)
    print(f"Wrote backup: {path}")


async def _restore(path: str, apply: bool, passphrase: str | None) -> None:
    from pathlib import Path

    from src.backup import restore_from_path
    from src.config import get_settings
    from src.db import SessionLocal

    phrase = passphrase or get_settings().backup_passphrase
    async with SessionLocal() as session:
        result = await restore_from_path(session, Path(path), dry_run=not apply, passphrase=phrase)
    if not result.ok:
        print(f"Error: {result.error}")
        return
    verb = "Restored" if result.applied else "Would restore"
    print(f"{verb} {result.total} rows: " + ", ".join(f"{k}={v}" for k, v in result.counts.items()))
    if result.skipped_missing_cards:
        print(f"  ({result.skipped_missing_cards} skipped — card not in the database)")
    if not apply:
        print("Dry run. Re-run with --apply to replace your current data.")


async def _backfill_purchase_prices() -> None:
    """Backfill missing purchase prices using the nearest
    available market price based on added_at date.
    """

    from sqlalchemy import select

    from src.db import SessionLocal
    from src.models import CardPricePoint, CollectionCard, PriceSnapshot

    async with SessionLocal() as session:
        # Get collection cards that don't have a purchase price yet
        stmt = select(CollectionCard).where(CollectionCard.purchase_price.is_(None))
        unpriced_cards = (await session.execute(stmt)).scalars().all()

        if not unpriced_cards:
            print("No unpriced cards found.")
            return

        print(f"Found {len(unpriced_cards)} unpriced cards to backfill...")

        # Get all price snapshots ordered by date
        snapshots = (await session.execute(
            select(PriceSnapshot).order_by(PriceSnapshot.captured_at)
        )).scalars().all()

        if not snapshots:
            print("No price snapshots found. Cannot backfill prices.")
            return

        # Create a mapping of snapshot dates to snapshot IDs
        snapshot_map = {snap.captured_at: snap.id for snap in snapshots}
        sorted(snapshot_map.keys())

        # Get all card prices from the latest snapshot for reference
        latest_snapshot_id = snapshots[-1].id
        snapshot_prices = {}
        price_points = (await session.execute(
            select(CardPricePoint.scryfall_id, CardPricePoint.usd)
            .where(CardPricePoint.snapshot_id == latest_snapshot_id)
        )).all()

        for sid, usd in price_points:
            snapshot_prices[str(sid)] = usd

        # For each unpriced card, find the nearest available market price
        updated_count = 0
        for card in unpriced_cards:
            # Get the card's current market price from the latest snapshot
            market_price = snapshot_prices.get(str(card.scryfall_id))

            if market_price is not None and market_price > 0:
                # Update the purchase price with the market price
                card.purchase_price = market_price
                updated_count += 1

        await session.commit()

        print(f"Backfilled {updated_count} cards with market prices.")


def main() -> None:
    parser = argparse.ArgumentParser(prog="scryme")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ingest = sub.add_parser("ingest", help="Ingest the Scryfall Default Cards bulk file")
    p_ingest.add_argument("--force", action="store_true", help="Ignore the 24h cache guard")
    p_ingest.add_argument(
        "--min-age-days", type=int, default=None, metavar="N",
        help="Only ingest when the card data is at least N days old (or missing); then refresh "
             "regardless of the 24h guard. For start-up scripts that should not ingest on every "
             "restart but must not let the data go stale either.",
    )

    sub.add_parser("backfill-images", help="Cache images for owned cards")

    p_queue_images = sub.add_parser(
        "queue-backfill-images", help="Queue image downloads for owned cards (concurrent)"
    )
    p_queue_images.add_argument("--size", default="normal", help="Image size (default: normal)")
    p_queue_images.add_argument("--limit", type=int, help="Limit number of cards to process")

    sub.add_parser("seed-demo", help="Add sample cards to the collection (demo)")

    sub.add_parser("snapshot-prices", help="Capture a price snapshot of the owned collection")

    p_seedhist = sub.add_parser(
        "seed-price-history",
        help="Synthesize monthly per-card price history for the owned collection (dev/demo #5)",
    )
    p_seedhist.add_argument("--months", type=int, default=24,
                            help="How many months of history to generate (default: 24)")

    sub.add_parser("refresh-fx", help="Refresh FX rates for converted display currencies (#232)")

    p_fxhist = sub.add_parser(
        "backfill-fx-history",
        help="Download historical FX rates for the card price-history chart (#233)",
    )
    p_fxhist.add_argument("--code", help="One currency code (default: all convertible currencies)")

    sub.add_parser("prune-digital", help="Remove digital-only (Arena/MTGO) cards from the DB")

    p_embed = sub.add_parser("backfill-embeddings",
                             help="Compute card-text embeddings for semantic similarity")
    p_embed.add_argument("--all", action="store_true",
                         help="Embed every card (default: only owned cards)")

    p_rules = sub.add_parser("backfill-rules",
                             help="Embed the comprehensive rules for grounded rules Q&A")
    p_rules.add_argument("--file", help="Path to the comprehensive rules .txt (default: bundled)")

    sub.add_parser("organize-locations",
                   help="Set each card's storage location to its color-identity group")

    sub.add_parser("refresh-sets", help="Sync the set-release calendar from Scryfall")

    sub.add_parser("backfill-mtgjson-ids",
                   help="Map cards to MTGJSON ids (one-time; needed for Card Kingdom prices)")

    sub.add_parser("backfill-purchase-prices",
                   help="Backfill missing purchase prices using nearest available market price")
    p_market = sub.add_parser("sync-market-prices",
                              help="Sync Card Kingdom (MTGJSON) + ManaPool prices (#231)")
    p_market.add_argument("--force", action="store_true", help="Ignore the daily cache guard")

    p_scanner = sub.add_parser("sync-scanner-assets",
                               help="Download or refresh the web scanner's models and catalog")
    p_scanner.add_argument("--force", action="store_true", help="Check even if checked recently")

    p_backup = sub.add_parser("backup", help="Write a backup of your data to disk")
    p_backup.add_argument("--dir", help="Target directory (default: SCRYME_BACKUP_DIR)")
    p_backup.add_argument("--passphrase", help="Encrypt the backup with this passphrase")

    p_restore = sub.add_parser("restore", help="Restore your data from a backup file")
    p_restore.add_argument("file", help="Path to a scryme backup .json file")
    p_restore.add_argument("--apply", action="store_true",
                           help="Apply the restore (default is a dry-run preview)")
    p_restore.add_argument("--passphrase", help="Passphrase for an encrypted backup")

    args = parser.parse_args()
    # command -> a no-arg callable returning the coroutine to run. Commands that take arguments use
    # a small lambda to bind them from `args`; the rest reference their worker directly.
    handlers = {
        "ingest": lambda: _ingest(args.force, args.min_age_days),
        "backfill-images": _backfill_images,
        "queue-backfill-images": lambda: _queue_backfill_images(args.size, args.limit),
        "seed-demo": _seed_demo,
        "snapshot-prices": _snapshot_prices,
        "seed-price-history": lambda: _seed_price_history(args.months),
        "refresh-fx": _refresh_fx,
        "backfill-fx-history": lambda: _backfill_fx_history(args.code),
        "prune-digital": _prune_digital,
        "backfill-embeddings": lambda: _backfill_embeddings("all" if args.all else "owned"),
        "backfill-rules": lambda: _backfill_rules(args.file),
        "refresh-sets": _refresh_sets,
        "backfill-mtgjson-ids": _backfill_mtgjson_ids,
        "sync-market-prices": lambda: _sync_market_prices(args.force),
        "sync-scanner-assets": lambda: _sync_scanner_assets(args.force),
        "backup": lambda: _backup(args.dir, args.passphrase),
        "restore": lambda: _restore(args.file, args.apply, args.passphrase),
        "backfill-purchase-prices": _backfill_purchase_prices,
    }
    asyncio.run(handlers[args.command]())


if __name__ == "__main__":  # pragma: no cover
    main()
