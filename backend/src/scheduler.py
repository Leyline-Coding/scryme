"""In-process scheduler for the periodic Scryfall bulk refresh.

Uses APScheduler so the app stays a single service (no Celery/Redis). The job is guarded by the
24h cache rule inside ``ingest_default_cards``, so a daily trigger never re-downloads early.
"""



from __future__ import annotations

from datetime import datetime, timedelta

import structlog
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger

from src.config import get_settings
from src.scryfall.ingest import ingest_default_cards

log = structlog.get_logger()

_scheduler: AsyncIOScheduler | None = None


async def _refresh_job_on_near_startup() -> None:
    log.info("running.near_startup.scheduled.tasks")
    await _refresh_job(run_on_startup=True)

async def _refresh_job(run_on_startup:bool=False) -> None:
    try:
        if(not run_on_startup):
            await ingest_default_cards()
        # Capture a price snapshot once prices are fresh (best-effort).
        from src.prices import take_snapshot

        await take_snapshot(maximum_per_24_hours=1)
        # Re-evaluate saved searches against the new data and record newly-matching cards (#58).
        from src.saved_alerts import evaluate_alerts

        await evaluate_alerts()
        # Re-evaluate price-watchlist targets against the refreshed prices (#88).
        from src.price_watch import evaluate_targets

        await evaluate_targets()
        # Refresh alternate-marketplace prices (Card Kingdom + ManaPool, #231) — best-effort, each
        # source guarded by its own daily cache and isolated so one failure doesn't stop the others.
        from src.market_prices import sync_market_prices

        await sync_market_prices()
        # Refresh FX rates for converted display currencies (#232) — best-effort, 24h-guarded.
        # Then top up the recent tail of any historical FX series already in use (#233).
        from src.fx import refresh_fx_rates, topup_fx_history

        await refresh_fx_rates()
        await topup_fx_history()
    except Exception as exc:  # noqa: BLE001 - never let a scheduled job crash the loop
        log.error("scryfall.refresh.failed", error=str(exc))


async def _scanner_assets_job() -> None:
    """Keep an installed scanner catalog current. A catalog nobody downloaded is left alone: the
    first sync is something a person asks for, not a 70 MB surprise on a fresh install."""
    try:
        from src.scanner_assets import is_ready, sync_scanner_assets

        if is_ready():
            await sync_scanner_assets()
    except Exception as exc:  # noqa: BLE001 - never let a scheduled job crash the loop
        log.error("scanner.assets.refresh.failed", error=str(exc))


async def _image_cache_job() -> None:
    """Cache images for owned cards that have none on disk, and repair a cache that lost files
    (#461). Cheap when there is nothing to do: one query and a stat per owned printing."""
    try:
        from src.scryfall.images import ImageCache

        await ImageCache().backfill_owned()
    except Exception as exc:  # noqa: BLE001 - never let a scheduled job crash the loop
        log.error("scryfall.images.scheduled.failed", error=str(exc))


async def _update_check_job() -> None:
    """Learn whether a newer release exists, for the notice on Settings and Status (#520)."""
    try:
        from src.update_check import refresh

        await refresh()
    except Exception as exc:  # noqa: BLE001 - never let a scheduled job crash the loop
        log.error("update_check.scheduled.failed", error=str(exc))


async def _backup_job() -> None:
    settings = get_settings()
    if not settings.backup_dir:
        return
    try:
        from src.backup import take_disk_backup

        path = await take_disk_backup(settings.backup_dir, keep=settings.backup_keep,
                                      passphrase=settings.backup_passphrase)
        log.info("backup.scheduled.done", path=str(path))
    except Exception as exc:  # noqa: BLE001 - never let a scheduled job crash the loop
        log.error("backup.scheduled.failed", error=str(exc))


def start_scheduler(refresh_hours: int = 24) -> AsyncIOScheduler:
    """ Containers that are restarted frequently, say less than every 24 hours on average
    tend to not trigger these jobs using an AsyncIOScheduler.
    """
    global _scheduler
    if _scheduler is not None:
        return _scheduler
    settings = get_settings()
    _scheduler = AsyncIOScheduler()
    _scheduler.add_job(
        _refresh_job,
        IntervalTrigger(hours=refresh_hours),
        id="scryfall_refresh",
        replace_existing=True,
    )
    if settings.scanner_enabled:
        _scheduler.add_job(
            _scanner_assets_job,
            IntervalTrigger(hours=refresh_hours),
            id="scanner_assets",
            replace_existing=True,
        )
    _scheduler.add_job(
        _refresh_job_on_near_startup,
        DateTrigger(run_date=datetime.now() + timedelta(minutes=10)),
        id="refresh_run_on_near_startup",
        replace_existing=True,
    )
    _scheduler.add_job(
        _image_cache_job,
        IntervalTrigger(hours=refresh_hours),
        id="image_cache",
        replace_existing=True,
        next_run_time=datetime.now() + timedelta(minutes=5),
    )
    # Update notice (#520): shortly after startup, then daily. Not scheduled when switched off.
    from src.update_check import enabled as update_check_enabled

    if update_check_enabled(settings):
        _scheduler.add_job(
            _update_check_job,
            IntervalTrigger(hours=24),
            id="update_check",
            replace_existing=True,
            next_run_time=datetime.now() + timedelta(minutes=2),
        )
    # Scheduled on-disk backups are opt-in: a backup directory + a positive interval.
    if settings.backup_dir and settings.backup_interval_hours > 0:
        _scheduler.add_job(
            _backup_job,
            IntervalTrigger(hours=settings.backup_interval_hours),
            id="disk_backup",
            replace_existing=True,
        )
        log.info("scheduler.backup_enabled", hours=settings.backup_interval_hours,
                 dir=str(settings.backup_dir))
    _scheduler.start()
    log.info("scheduler.started", refresh_hours=refresh_hours)
    return _scheduler


def shutdown_scheduler() -> None:
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
