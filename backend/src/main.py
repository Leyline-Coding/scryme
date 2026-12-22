"""FastAPI application entrypoint.

Wires templates, static files, and routers. Feature routers (search, upload) are added in
later phases; this build ships the app skeleton, health/home/admin routes, and the scheduled
Scryfall bulk refresh.
"""

import asyncio
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from src import __version__, security
from src.card import card_name_text_search_matcher
from src.config import get_settings
from src.lan import access_decision, lan_state
from src.routes import (
    admin,
    ai,
    api,
    auth,
    backup,
    binders,
    boxes,
    card,
    checklists,
    collection,
    decks,
    export,
    health,
    home,
    lan,
    location_icons,
    mycollection,
    pair,
    preferences,
    prices,
    reusables,
    saved,
    scan,
    search,
    sell,
    sets,
    share,
    sleeves,
    stats,
    trade,
    upload,
    watch,
    wishlist,
)
from src.routes import (
    settings as settings_routes,
)
from src.scheduler import shutdown_scheduler, start_scheduler
from src.templating import STATIC_DIR, templates

log = structlog.get_logger()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    settings.image_cache_dir.mkdir(parents=True, exist_ok=True)
    log.info("scryme.startup", version=__version__, environment=settings.environment)
    # The daily bulk refresh runs in-process. Skip it under tests and in read-only demos.
    if settings.environment != "test" and not settings.read_only:
        start_scheduler(refresh_hours=max(1, settings.bulk_refresh_min_hours))
    # Check for outstanding migrations. The test schema is built from ORM metadata, not Alembic,
    # so there is no revision to compare and every page would show the "migrations pending" gate.
    if settings.environment == "test":
        app.state.pending_migrations, app.state.migration_type = False, "up_to_date"
    else:
        app.state.pending_migrations, app.state.migration_type = (
            await _check_has_pending_migrations()
        )
    # A full text search engine for cards names is initialized if AI is setup
    async def initialize_matcher():
      app.state.card_name_text_search_matcher = await card_name_text_search_matcher()
    # Keep a reference: the event loop only holds tasks weakly, so an unreferenced one can be
    # garbage-collected before it finishes.
    app.state.card_name_matcher_task = asyncio.create_task(initialize_matcher())
    # Mirror cached FX rates into memory so converted display currencies (#232) work from the first
    # request (even in read-only demos). Non-critical: a failure just leaves conversion unavailable.
    try:
        from src import fx
        await fx.load_rates()
    except Exception as exc:  # noqa: BLE001 - display-currency conversion is non-critical
        log.warning("fx.load_failed", error=str(exc))
    yield
    shutdown_scheduler()
    log.info("scryme.shutdown")


def _install_lan_guard(app: FastAPI) -> None:
    """Block non-loopback clients unless LAN sharing is on (and any access code matches)."""
    from fastapi.responses import PlainTextResponse

    @app.middleware("http")
    async def lan_guard(request, call_next):
        decision = access_decision(
            host=request.client.host if request.client else None,
            path=request.url.path,
            state=lan_state(),
            cookie_code=request.cookies.get("scryme_lan"),
            query_code=request.query_params.get("code"),
        )
        if decision == "deny":
            return PlainTextResponse("scryme LAN sharing is turned off.", status_code=403)
        if decision == "unlock":
            return templates.TemplateResponse(request, "_lan_unlock.html", {}, status_code=401)
        response = await call_next(request)
        if decision == "set_cookie":
            response.set_cookie("scryme_lan", request.query_params["code"], max_age=2592000,
                                samesite="lax", httponly=True)
        return response


def _install_cache_headers(app: FastAPI) -> None:
    """Let browsers (and any CDN in front, e.g. Cloudflare) cache static assets.

    Card images are content-addressed (the scryfall id + size is in the filename), so they're
    safe to cache forever — this is what makes card grids feel instant on repeat views and lets a
    CDN serve them without touching the origin. Bundled static assets (CSS/JS) can change between
    releases and aren't fingerprinted, so they get a modest TTL and still revalidate via ETag.
    """

    @app.middleware("http")
    async def cache_headers(request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path.startswith("/images/"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif path.startswith("/static/"):
            response.headers.setdefault("Cache-Control", "public, max-age=86400")
        return response


def _install_prefs_loader(app: FastAPI) -> None:
    """Resolve the collection preferences singleton once per HTML request onto
    ``request.state.prefs`` (#203), so the sync currency/price-source/search read helpers and the
    template context processor can consult it without threading a session everywhere.

    Skips static/image/health/metrics and the token-gated ``/api`` surface. Never 500s a request
    over prefs: a DB hiccup (or the table not yet migrated) falls back to ``None``, and the read
    helpers use their existing cookie/default path.

    Also updates specific cookie preferences from cookies to the database when they differ from
    stored values, but only for non-read-only deployments.
    """
    from sqlalchemy.exc import SQLAlchemyError

    from src.db import SessionLocal
    from src.models import Preferences
    from src.preferences import resolve, sync_cookie_prefs_to_db, update_preferences

    _skip = ("/static/", "/images/", "/api/", "/health", "/metrics", "/alerts")

    @app.middleware("http")
    async def load_prefs(request, call_next):
        path = request.url.path
        if not (path.startswith(_skip)):
            try:
                async with SessionLocal() as s:
                    row = await s.get(Preferences, 1)
                    # Save cookie values to database if they differ from stored values and we're not
                    # read-only
                    if row is not None and not get_settings().read_only:
                        # Check for changes in cookie preferences and update DB if needed
                        update_fields = sync_cookie_prefs_to_db(s, row, request.cookies)

                        # If there are changes, save them to the database
                        if update_fields:
                            await update_preferences(s, **update_fields)
                            # Reload the row to get updated values
                            row = await s.get(Preferences, 1)

                    request.state.prefs = resolve(
                        row, request.cookies, writable=not get_settings().read_only
                    )
                    request.state.prefs_saved = row is not None  # a value has actually been saved
            except SQLAlchemyError as exc:
                # This return state dangerously returns no preferences silently, masking potential
                # underlying issues with preferences. At least throw a warning in the console
                log.warning("templating.no_prefs_available", exc=exc)
                request.state.prefs = None
        return await call_next(request)


async def _check_has_pending_migrations() -> tuple[bool, str]:
    """
    Check if migrations are pending and distinguish between:
    1. No alembic_version table at all (completely empty database)
    2. Stale alembic version (migrations applied but not up to date)

    Returns:
        tuple: (has_pending_migrations, migration_type)
        - migration_type can be "empty_db", "stale_version", or "up_to_date"
    """
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory

    from src.db import SessionLocal
    from src.migrations import alembic_config

    script = ScriptDirectory.from_config(alembic_config())
    head_revs = set(script.get_heads())

    # First check if the alembic_version table exists at all
    try:
        async with SessionLocal() as session:
            # Check if alembic_version table exists
            result = await session.execute(
                text("SELECT EXISTS (SELECT FROM pg_tables WHERE tablename = 'alembic_version')")
            )
            alembic_table_exists = result.scalar()

            if not alembic_table_exists:
                # Database is completely empty - no alembic table at all
                log.warn("scryme.empty_database")
                return True, "empty_db"

            # If table exists, check current revision
            def _check_revs(sync_conn) -> set[str]:
                context = MigrationContext.configure(sync_conn)
                return set(context.get_current_heads())

            conn = await session.connection()
            current_revs = await conn.run_sync(_check_revs)

            if(current_revs != head_revs):
                log.warn("scryme.migrations_pending")
                return True, "stale_version"
            else:
                log.info("scryme.no_pending_migrations")
                return False, "up_to_date"

    except Exception as exc:
        # If we can't even connect to check the table, assume there's an issue
        log.error("scryme.migration_check_failed", error=str(exc))
        return True, "check_failed"


# Postgres SQLSTATEs that mean "the request asked for something impossible", not "scryme broke".
_BAD_INPUT_STATES = {
    "22P02",  # invalid text representation (e.g. a card id that is not a UUID)
    "2201B",  # invalid regular expression
    "2201W",  # invalid LIMIT
    "2201X",  # invalid OFFSET
}
_QUERY_CANCELED = "57014"


def _install_db_error_handlers(app: FastAPI) -> None:
    """Answer bad input and timed-out statements with a 4xx/503 instead of a bare 500."""
    from fastapi.responses import JSONResponse
    from sqlalchemy.exc import DBAPIError

    @app.exception_handler(DBAPIError)
    async def db_error(request, exc: DBAPIError):
        state = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
        # asyncpg rejects a malformed UUID/number while encoding, before Postgres sees it.
        encoding_error = "invalid input for query argument" in str(exc.orig)
        if state in _BAD_INPUT_STATES or encoding_error:
            log.error("db.bad_input_states", state=state, error=exc.orig)
            return JSONResponse({"detail": "That request could not be understood."},
                                status_code=400)
        elif state == _QUERY_CANCELED:
            log.warning("db.statement_timeout", path=request.url.path)
            return JSONResponse(
                {"detail": "That took too long and was stopped. Try a narrower search."},
                status_code=503,
            )
        else:
            log.error("db.error", path=request.url.path, error=str(exc.orig))
        return JSONResponse({"detail": "Internal Server Error"}, status_code=500)


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="scryme", version=__version__, lifespan=lifespan)

    # Compress text responses (HTML, the value-chart SVG, JSON API). Skips small bodies.
    app.add_middleware(GZipMiddleware, minimum_size=512)

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    _install_cache_headers(app)
    _install_prefs_loader(app)
    # Outside everything above, so a refused request costs no database work.
    security.install(app)
    _install_db_error_handlers(app)
    if settings.lan_guard:
        _install_lan_guard(app)

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(home.router)
    app.include_router(admin.router)
    app.include_router(search.router)
    app.include_router(upload.router)
    app.include_router(card.router)
    app.include_router(export.router)
    app.include_router(saved.router)
    app.include_router(stats.router)
    app.include_router(decks.router)
    app.include_router(binders.router)
    app.include_router(prices.router)
    app.include_router(sets.router)
    app.include_router(wishlist.router)
    app.include_router(collection.router)
    app.include_router(backup.router)
    app.include_router(trade.router)
    app.include_router(share.router)
    app.include_router(sell.router)
    app.include_router(checklists.router)
    app.include_router(mycollection.router)
    app.include_router(api.router)
    app.include_router(preferences.router)
    app.include_router(settings_routes.router)
    app.include_router(lan.router)
    app.include_router(pair.router)
    app.include_router(watch.router)
    app.include_router(ai.router)
    app.include_router(sleeves.router)
    app.include_router(reusables.router)
    app.include_router(boxes.router)
    app.include_router(location_icons.router)
    app.include_router(scan.router)

    # Cached card images are served from the data volume.
    settings.image_cache_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/images", StaticFiles(directory=settings.image_cache_dir), name="images")

    return app


app = create_app()
