"""Web card scanner (web scanner): recognise cards with the device's camera and add them.

Recognition happens in the browser. The page runs CollectorVision's scanner worker (vendored under
``static/vendor/collectorvision``) against models and a catalog this instance mirrors
(:mod:`src.scanner_assets`); what comes back is a Scryfall id, which is what the scan ingest
(:mod:`src.scan`, #164) already takes. So the server's part is small: serve the runtime, describe a
recognised card from the local card database, and apply the reviewed tray.

Decisions worth stating:

**The page commits through its own route, not** ``POST /api/v1/scan``. The JSON API authenticates
with a bearer token and ignores the browser session, so once any device has been paired the page
could not call it. ``POST /scan/commit`` sits behind the same request boundary as every other page
and shares :func:`src.scan.ingest_idempotent`, so both doors mean the same thing.

**One URL prefix serves two directories.** ``/scan/rt/`` resolves a path against the vendored
code first and the mirrored data second. Upstream's modules find each other, the ONNX Runtime
binary and the models by relative URL; overlaying the two trees at one prefix keeps that layout
intact, which is why the vendored files need only the small changes in ``scryme.patch``.

**Only an allowlist of file types is served** from that prefix. The data directory also holds
state and half-written downloads, and a file route that serves "whatever is there" is one bug away
from serving something that was never meant to be public.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src import scanner_assets
from src.card import _image as card_image_url
from src.collection_edit import _CONDITION_CODES
from src.config import get_settings
from src.db import get_session
from src.models import Binder, Box, Card, CollectionCard
from src.scan import MAX_ROWS, ingest_idempotent, to_import_row
from src.scryfall.images import start_owned_backfill
from src.templating import STATIC_DIR, templates

router = APIRouter(tags=["scan"])

VENDOR_DIR = STATIC_DIR / "vendor" / "collectorvision"

# Suffix -> media type for everything the runtime prefix will serve. ``.wasm`` must be
# ``application/wasm`` for the browser to compile it while it streams.
_RUNTIME_TYPES = {
    ".mjs": "text/javascript",
    ".wasm": "application/wasm",
    ".onnx": "application/octet-stream",
    ".gz": "application/gzip",
    ".json": "application/json",
}
# Files in the two roots that match a served suffix but are not part of the runtime.
_RUNTIME_PRIVATE = frozenset({scanner_assets.STATE_PATH})

# How many cards one lookup may describe, and how many printings the picker lists.
MAX_LOOKUP = 100
MAX_PRINTINGS = 200


def _require_enabled() -> None:
    if not get_settings().scanner_enabled:
        raise HTTPException(status_code=404, detail="The scanner is disabled on this instance.")


def _guard_writable() -> None:
    if get_settings().read_only:
        raise HTTPException(status_code=403, detail="This instance is read-only.")


# --- page -----------------------------------------------------------------------------------------

async def _location_names(session: AsyncSession) -> list[str]:
    """Existing boxes and binders, offered as suggestions for where a tray is being filed."""
    boxes = (await session.execute(select(Box.name).order_by(Box.name))).scalars().all()
    binders = (await session.execute(select(Binder.name).order_by(Binder.name))).scalars().all()
    return [*boxes, *binders]


def _script_version() -> str:
    """A token that changes whenever ``scan.js`` does, for the page's ``<script>`` URL.

    Static files are cached for a day and are not fingerprinted, while the worker under
    ``/scan/rt/`` always revalidates. Without this a browser could run yesterday's page script
    against today's worker after an upgrade.
    """
    try:
        stat = (STATIC_DIR / "scan.js").stat()
    except OSError:
        return "0"
    return f"{stat.st_mtime_ns:x}-{stat.st_size:x}"


@router.get("/scan", response_class=HTMLResponse, dependencies=[Depends(_require_enabled)])
async def scan_page(request: Request, session: AsyncSession = Depends(get_session)) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "scan.html",
        {
            "read_only": get_settings().read_only,
            "assets": scanner_assets.status(),
            "locations": await _location_names(session),
            # The same vocabulary the collection editor writes, so a scanned copy lands on the
            # stack an edited one would.
            "condition_codes": _CONDITION_CODES,
            "runtime_url": scanner_assets.RUNTIME_URL,
            "script_version": _script_version(),
            "max_rows": MAX_ROWS,
        },
    )


# --- runtime files --------------------------------------------------------------------------------

def _resolve_runtime(path: str) -> Path | None:
    """The file ``path`` names under the vendored code or the mirror, or ``None``.

    Each candidate is resolved and required to stay inside its root, so neither ``..`` segments
    nor a symlink in the data directory can reach outside it.
    """
    if path in _RUNTIME_PRIVATE or Path(path).suffix not in _RUNTIME_TYPES:
        return None
    for base in (VENDOR_DIR, scanner_assets.root()):
        try:
            resolved_base = base.resolve()
            candidate = (resolved_base / path).resolve()
        except (OSError, ValueError):
            continue
        if candidate.is_relative_to(resolved_base) and candidate.is_file():
            return candidate
    return None


@router.get("/scan/rt/{path:path}", dependencies=[Depends(_require_enabled)])
async def scan_runtime(path: str) -> FileResponse:
    """Serve one file of the scanner runtime (see the module docstring for the two roots)."""
    target = _resolve_runtime(path)
    if target is None:
        raise HTTPException(status_code=404, detail="Not found.")
    # Always revalidate: the feed and manifest change in place when the mirror syncs, and the rest
    # are cheap 304s. The browser keeps the heavy files in IndexedDB regardless.
    return FileResponse(
        target,
        media_type=_RUNTIME_TYPES[target.suffix],
        headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"},
    )


# --- mirror status and first-run download ---------------------------------------------------------

@router.get("/scan/assets/status", dependencies=[Depends(_require_enabled)])
async def scan_assets_status() -> JSONResponse:
    return JSONResponse(scanner_assets.status())


@router.post("/scan/assets/sync", dependencies=[Depends(_require_enabled)])
async def scan_assets_sync() -> JSONResponse:
    """Start downloading the scanner's models and catalog; the page polls the status route.

    Returns at once: the download is tens of megabytes, far longer than a request should hold a
    connection open.
    """
    _guard_writable()
    scanner_assets.start_background_sync()
    return JSONResponse(scanner_assets.status(), status_code=202)


# --- describing recognised cards ------------------------------------------------------------------

def _parse_ids(values: list[str]) -> list[uuid.UUID]:
    ids: list[uuid.UUID] = []
    for value in values:
        try:
            ids.append(uuid.UUID(value))
        except (ValueError, AttributeError, TypeError):
            continue  # not an id this database could hold; reported as unknown by omission
    return ids


def _finishes(card: Card) -> list[str]:
    """The finishes this printing exists in, in scryme's vocabulary (Scryfall says ``nonfoil``)."""
    names = {"nonfoil": "normal", "foil": "foil", "etched": "etched"}
    finishes = [names[f] for f in (card.raw or {}).get("finishes") or [] if f in names]
    return finishes or ["normal"]


def _describe(card: Card, owned: int) -> dict:
    """What the tray shows for one printing."""
    return {
        "scryfall_id": str(card.scryfall_id),
        "oracle_id": str(card.oracle_id) if card.oracle_id else None,
        "name": card.name,
        "set": card.set_code,
        "set_name": card.set_name,
        "collector_number": card.collector_number,
        "released_at": card.released_at.isoformat() if card.released_at else None,
        "finishes": _finishes(card),
        "image": card_image_url(card, "normal"),
        "owned": owned,
    }


async def _owned_counts(session: AsyncSession, ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    if not ids:
        return {}
    rows = await session.execute(
        select(CollectionCard.scryfall_id, func.coalesce(func.sum(CollectionCard.quantity), 0))
        .where(CollectionCard.scryfall_id.in_(ids))
        .group_by(CollectionCard.scryfall_id)
    )
    return {sid: int(total) for sid, total in rows.all()}


@router.get("/scan/lookup", dependencies=[Depends(_require_enabled)])
async def scan_lookup(
    ids: list[str] = Query(default_factory=list, alias="id", max_length=MAX_LOOKUP),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    """Describe recognised printings from the local card database (``?id=…&id=…``).

    The catalog the browser matched against is published separately from the Scryfall data this
    instance ingested, so an id can be one this database does not have yet. Those come back under
    ``unknown`` rather than as an error: the person is holding a real card, and the useful answer
    is "refresh your card data", not a failed scan.
    """
    wanted = _parse_ids(ids)
    cards = []
    if wanted:
        cards = (
            await session.execute(select(Card).where(Card.scryfall_id.in_(wanted)))
        ).scalars().all()
    owned = await _owned_counts(session, [c.scryfall_id for c in cards])
    found = {str(c.scryfall_id) for c in cards}
    return JSONResponse({
        "cards": [_describe(c, owned.get(c.scryfall_id, 0)) for c in cards],
        "unknown": [v for v in ids if v.lower() not in found],
    })


@router.get("/scan/printings/{scryfall_id}", dependencies=[Depends(_require_enabled)])
async def scan_printings(
    scryfall_id: str, session: AsyncSession = Depends(get_session)
) -> JSONResponse:
    """Every printing of the same card, newest first, for correcting a wrong-printing match.

    Recognition works from the art, and the same art is often reprinted across several sets, so
    "right card, wrong printing" is the expected way for a match to be off.
    """
    ids = _parse_ids([scryfall_id])
    card = await session.get(Card, ids[0]) if ids else None
    if card is None:
        raise HTTPException(status_code=404, detail="Card not found.")
    query = select(Card).order_by(Card.released_at.desc().nulls_last(), Card.set_code,
                                  Card.collector_number).limit(MAX_PRINTINGS)
    if card.oracle_id is not None:
        query = query.where(Card.oracle_id == card.oracle_id)
    else:
        query = query.where(Card.name == card.name)
    printings = (await session.execute(query)).scalars().all()
    owned = await _owned_counts(session, [c.scryfall_id for c in printings])
    return JSONResponse({
        "printings": [_describe(c, owned.get(c.scryfall_id, 0)) for c in printings],
    })


# --- commit ---------------------------------------------------------------------------------------

class CommitRowIn(BaseModel):
    scryfall_id: str
    quantity: int = 1
    finish: str | None = None
    condition: str | None = None
    language: str | None = None


class CommitIn(BaseModel):
    rows: list[CommitRowIn]
    # Where the tray is being filed; one place for the whole tray, as in ``POST /api/v1/scan``.
    location: str | None = None


@router.post("/scan/commit", dependencies=[Depends(_require_enabled)])
async def scan_commit(
    body: CommitIn, request: Request, session: AsyncSession = Depends(get_session)
) -> JSONResponse:
    """Add a reviewed tray to the collection.

    The page sends an ``Idempotency-Key`` it generated for this tray, so a retry after a dropped
    connection — or a double tap — returns the first answer instead of adding the cards twice.
    """
    _guard_writable()
    if not body.rows:
        raise HTTPException(status_code=400, detail="No cards to add.")
    if len(body.rows) > MAX_ROWS:
        raise HTTPException(
            status_code=413,
            detail=f"A tray may hold at most {MAX_ROWS} rows; add it in several goes.",
        )
    rows = [
        to_import_row(
            scryfall_id=r.scryfall_id, quantity=r.quantity, finish=r.finish,
            condition=r.condition, language=r.language,
        )
        for r in body.rows
    ]
    location = (body.location or "").strip() or None
    key = request.headers.get("Idempotency-Key") or ""
    outcome = await ingest_idempotent(session, rows, location=location, key=key)
    start_owned_backfill()  # cache the scanned cards' images in the background (#461)
    return JSONResponse(outcome)
