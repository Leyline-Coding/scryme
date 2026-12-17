"""JSON / REST API (``/api/v1``).

A typed, versioned surface over the same services the HTML UI uses — so a mobile app, scripts, or a
thinner desktop shell can drive scryme. FastAPI generates the OpenAPI schema (browse it at ``/docs``
or ``/openapi.json``). Mutations honor ``SCRYME_READ_ONLY``.

Authentication accepts either the shared ``SCRYME_API_TOKEN`` or a per-device token issued under
Settings → Devices (#204, :mod:`src.client_tokens`), presented as ``Authorization: Bearer <token>``
or ``X-API-Key``. The API is open until one of those exists.
"""

from __future__ import annotations

import hmac
import uuid

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.checklists import (
    add_checklist_items,
    add_checklist_missing,
    checklist_coverage,
    create_checklist,
    remove_checklist_item,
    rename_checklist_item,
)
from src.client_tokens import auth_required, scope_for_method, verify_token
from src.collection_edit import (
    StaleStackError,
    add_or_increment,
    delete_stack,
    scryfall_ids_to_stack_ids,
    update_stack,
)
from src.config import get_settings
from src.currency import normalize as normalize_currency
from src.db import get_session
from src.deck_export import EXPORT_FORMATS, collect_export_cards, render_deck
from src.decks import StackCoverage, apply_deck_card_edit, create_deck, deck_coverage
from src.embeddings import similar_to_oracle
from src.importers.base import UnknownFormatError
from src.importers.merge import MergeStrategy
from src.importers.service import confirm_upload, stage_upload
from src.llm import ChatClient, get_config, nl_to_query
from src.models import (
    Card,
    Checklist,
    ChecklistItem,
    CollectionCard,
    Deck,
    DeckCard,
    SavedSearch,
    ScanBatch,
)
from src.preferences import get_preferences, update_preferences
from src.prices import (
    CHART_RANGES,
    DEFAULT_RANGE,
    biggest_movers,
    card_series_in_currency,
    collection_pl,
    range_days,
    value_series,
)
from src.routes.preferences import PreferencesOut, PreferencesUpdateIn
from src.routes.saved import delete_saved_by_id, upsert_saved
from src.saved_alerts import clear_new
from src.scan import MAX_ROWS as MAX_SCAN_ROWS
from src.scan import ingest_scan, to_import_row
from src.scryfall.mapping import image_url
from src.search import SearchError, SearchScope
from src.search.engine import DEFAULT_SORT, SORT_KEYS, run_search
from src.sets import set_detail, set_progress
from src.stats import collection_stats
from src.tags import card_tags, modify_stack_tag
from src.wishlist import add_to_wishlist, list_wishlist, remove_from_wishlist


def presented_token(request: Request) -> str:
    """The credential on this request, from either accepted header."""
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        return auth[7:]
    return request.headers.get("X-API-Key", "")


async def require_api_token(
    request: Request, session: AsyncSession = Depends(get_session)
) -> None:
    """Gate the versioned API on the env token or any live per-device token (#204).

    The legacy ``SCRYME_API_TOKEN`` keeps working unchanged and always grants full access — it
    predates scopes and an operator who set it meant "this whole API". Device tokens are checked
    against the scope the request's method needs, so a ``read`` token can browse but not mutate.
    """
    if not await auth_required(session):
        return
    provided = presented_token(request)
    env_token = get_settings().api_token
    # Unlike the device-token path (which matches on an indexed hash), this compares the caller's
    # string against the secret itself, so it needs to be constant-time.
    if provided and env_token and hmac.compare_digest(provided, env_token):
        return
    if await verify_token(session, provided, scope_for_method(request.method)) is None:
        raise HTTPException(status_code=401, detail="Invalid or missing API token.")


def _guard_writable() -> None:
    if get_settings().read_only:
        raise HTTPException(status_code=403, detail="This instance is read-only.")


def _stale(exc: StaleStackError) -> HTTPException:
    """409 for a concurrent-edit conflict, carrying the row's current version (#207).

    The current version is in the body so a client can retry against it deliberately, rather than
    having to re-fetch and guess whether anything else moved in between.
    """
    return HTTPException(
        status_code=409,
        detail={"error": "stale", "message": "This stack changed since it was loaded.",
                "current_version": exc.stack.version},
    )


router = APIRouter(prefix="/api/v1", tags=["api"], dependencies=[Depends(require_api_token)])


# --- schemas ------------------------------------------------------------------------------------

class CardOut(BaseModel):
    scryfall_id: str
    oracle_id: str | None = None
    name: str
    set_code: str
    set_name: str | None = None
    collector_number: str
    rarity: str | None = None
    mana_cost: str | None = None
    cmc: float | None = None
    type_line: str | None = None
    colors: list[str] | None = None
    prices: dict | None = None
    image: str | None = None
    quantity: int = 0
    tags: list[str] = []


class StackOut(BaseModel):
    id: int
    scryfall_id: str
    quantity: int
    finish: str
    condition: str | None = None
    language: str
    location: int | None = None
    tags: list[str] | None = None


class CardDetailOut(CardOut):
    oracle_text: str | None = None
    legalities: dict | None = None
    owned: list[StackOut] = []


class SearchOut(BaseModel):
    total: int
    page: int
    page_size: int
    total_pages: int
    cards: list[CardOut]


class DeckSummaryOut(BaseModel):
    id: int
    name: str
    cards: int


class DeckCardOut(BaseModel):
    id: int
    name: str
    scryfall_id: str
    board: str
    quantity: int
    stack_coverage: StackCoverage | None = None
    matched: bool
    language: str = "en"
    finish: str = ""
    proxy: bool = False
    special: bool = False
    legality: str | None = None


class DeckDetailOut(BaseModel):
    id: int
    name: str
    pct_own: float
    total_needed: int
    total_owned: int
    missing_count: int
    missing_cost: float
    fmt: str | None = None
    is_legal: bool | None = None
    illegal_count: int = 0
    main: list[DeckCardOut]
    side: list[DeckCardOut]


class DeckCreateIn(BaseModel):
    name: str = ""
    decklist: str = ""


class DeckUpdateIn(BaseModel):
    name: str | None = None


class DeckCardUpdateIn(BaseModel):
    scryfall_id: str | None = None
    language: str | None = None
    proxy: bool | None = None
    special: bool | None = None


class CollectionRowOut(BaseModel):
    id: int
    scryfall_id: str
    name: str
    set_code: str
    collector_number: str
    quantity: int
    finish: str
    condition: str | None = None
    language: str
    location: int | None = None
    tags: list[str] | None = None
    price: float | None = None
    image: str | None = None
    # Send this back on a PATCH/DELETE to be refused (409) if the row changed meanwhile (#207).
    version: int = 1


class CollectionListOut(BaseModel):
    total: int
    page: int
    page_size: int
    total_pages: int
    items: list[CollectionRowOut]


class StackUpdateIn(BaseModel):
    quantity: int | None = None
    finish: str | None = None
    condition: str | None = None
    language: str | None = None
    tags: list[str] | None = None
    # Optional optimistic-concurrency guard (#207): the version this edit was based on. Omitted
    # means "apply regardless", which keeps existing clients working unchanged.
    version: int | None = None
    location: int | None = None


class WishlistItemOut(BaseModel):
    scryfall_id: str
    name: str
    set_code: str
    quantity: int
    note: str | None = None
    price: float | None = None


class WishlistOut(BaseModel):
    total_cards: int
    total_cost: float
    items: list[WishlistItemOut]


class BarOut(BaseModel):
    label: str
    count: int


class ValuedOut(BaseModel):
    scryfall_id: str
    name: str
    set_code: str
    usd: float


class StatsOut(BaseModel):
    total_cards: int
    printings: int
    distinct_cards: int
    total_value: float
    by_color: list[BarOut]
    by_rarity: list[BarOut]
    by_type: list[BarOut]
    by_set: list[BarOut]
    mana_curve: list[BarOut]
    most_valuable: list[ValuedOut]


class OkOut(BaseModel):
    ok: bool = True
    tags: list[str] | None = None
    quantity: int | None = None


# --- helpers ------------------------------------------------------------------------------------

def _card_out(card: Card, quantity: int = 0, tags: list[str] | None = None) -> CardOut:
    return CardOut(
        scryfall_id=str(card.scryfall_id),
        oracle_id=str(card.oracle_id) if card.oracle_id else None,
        name=card.name, set_code=card.set_code, set_name=card.set_name,
        collector_number=card.collector_number, rarity=card.rarity, mana_cost=card.mana_cost,
        cmc=card.cmc, type_line=card.type_line, colors=card.colors, prices=card.prices,
        image=image_url(card.raw), quantity=quantity, tags=tags or [],
    )


def _bars(group) -> list[BarOut]:
    return [BarOut(label=b.label, count=b.count) for b in group]


# --- read ---------------------------------------------------------------------------------------

@router.get("/search", response_model=SearchOut)
async def api_search(
    q: str = "",
    scope: str = "collection",
    page: int = 1,
    sort: str = DEFAULT_SORT,
    dir: str = "asc",
    session: AsyncSession = Depends(get_session),
) -> SearchOut:
    scope_enum = SearchScope.ALL if scope == "all" else SearchScope.COLLECTION
    sort = sort if sort in SORT_KEYS else DEFAULT_SORT
    try:
        result = await run_search(session, q, scope=scope_enum, page=page, sort=sort,
                                  descending=(dir == "desc"))
    except SearchError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # TODO: Search function backwards compatible, but not upgraded to support
    # searchnew aggregation
    cards = [
        _card_out(
            card = c,
            quantity = sum([
                cc.quantity
                for _c ,ccs in result
                if ccs and str(c.scryfall_id) == str(_c.scryfall_id)
                for cc in ccs
                if cc
            ]),
            tags = [
                tag
                for _c ,ccs in result
                if ccs and str(c.scryfall_id) == str(_c.scryfall_id)
                for cc in ccs
                if cc and cc.tags
                for tag in cc.tags
            ]
        )
        for result in result.results for c,ccs in result
    ]
    return SearchOut(total=result.row_count, page=result.page, page_size=result.page_size,
                     total_pages=result.total_pages, cards=cards)


class NLSearchOut(BaseModel):
    query: str
    ok: bool


@router.get("/search/nl", response_model=NLSearchOut)
async def api_search_nl(
    q: str = "", session: AsyncSession = Depends(get_session)
) -> NLSearchOut:
    """Translate a plain-English request into a validated Scryfall query (#171)."""
    cfg = await get_config(session)
    if not cfg.ready or not q.strip():
        return NLSearchOut(query="", ok=False)
    try:
        query = await nl_to_query(q.strip(), ChatClient(cfg))
    except (httpx.HTTPError, KeyError, IndexError, ValueError):
        query = ""
    return NLSearchOut(query=query, ok=bool(query))


async def _get_card(session: AsyncSession, scryfall_id: str) -> Card:
    try:
        sid = uuid.UUID(scryfall_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Card not found.") from exc
    card = await session.get(Card, sid)
    if card is None:
        raise HTTPException(status_code=404, detail="Card not found.")
    return card


@router.get("/cards/{scryfall_id}", response_model=CardDetailOut)
async def api_card(
    scryfall_id: str, session: AsyncSession = Depends(get_session)
) -> CardDetailOut:
    card = await _get_card(session, scryfall_id)
    owned = list(
        (await session.execute(
            select(CollectionCard).where(CollectionCard.scryfall_id == card.scryfall_id)
        )).scalars().all()
    )
    base = _card_out(card, sum(s.quantity for s in owned),
                     await card_tags(session, card.scryfall_id))
    return CardDetailOut(
        **base.model_dump(),
        oracle_text=card.oracle_text, legalities=card.legalities,
        owned=[StackOut(id=s.id, scryfall_id=str(s.scryfall_id), quantity=s.quantity,
                        finish=s.finish, condition=s.condition, language=s.language,
                        location=s.location, tags=s.tags) for s in owned],
    )


class SimilarCardOut(CardOut):
    score: float


async def _representative_cards(session: AsyncSession, oracle_ids: list):
    """Newest printing per oracle + owned quantity, for a list of oracle ids."""
    if not oracle_ids:
        return {}, {}
    rows = (
        await session.execute(
            select(Card).where(Card.oracle_id.in_(oracle_ids)).distinct(Card.oracle_id)
            .order_by(Card.oracle_id, Card.released_at.desc().nulls_last())
        )
    ).scalars().all()
    owned = dict(
        (await session.execute(
            select(Card.oracle_id, func.sum(CollectionCard.quantity))
            .join(CollectionCard, CollectionCard.scryfall_id == Card.scryfall_id)
            .where(Card.oracle_id.in_(oracle_ids)).group_by(Card.oracle_id)
        )).all()
    )
    return {c.oracle_id: c for c in rows}, owned


@router.get("/cards/{scryfall_id}/similar", response_model=list[SimilarCardOut])
async def api_similar(
    scryfall_id: str, scope: str = "owned", limit: int = 12,
    session: AsyncSession = Depends(get_session),
) -> list[SimilarCardOut]:
    card = await _get_card(session, scryfall_id)
    if card.oracle_id is None:
        return []
    scored = await similar_to_oracle(
        session, card.oracle_id, limit=min(max(1, limit), 50), scope=scope
    )
    by_oracle, owned = await _representative_cards(session, [oid for oid, _ in scored])
    out: list[SimilarCardOut] = []
    for oid, score in scored:
        rep = by_oracle.get(oid)
        if rep is None:  # pragma: no cover - every scored oracle resolves to a representative
            continue
        base = _card_out(rep, int(owned.get(oid, 0) or 0))
        out.append(SimilarCardOut(**base.model_dump(), score=round(score, 4)))
    return out


@router.get("/decks", response_model=list[DeckSummaryOut])
async def api_decks(session: AsyncSession = Depends(get_session)) -> list[DeckSummaryOut]:
    rows = await session.execute(
        select(Deck, func.count()).outerjoin(Deck.cards)
        .group_by(Deck.id).order_by(Deck.created_at.desc())
    )
    return [DeckSummaryOut(id=d.id, name=d.name, cards=n) for d, n in rows.all()]


def _deck_card_out(r) -> DeckCardOut:
    return DeckCardOut(
        id=r.card_id, name=r.name, scryfall_id=str(getattr(r.scryfall_card, 'scryfall_id', '')),
        board=r.board, quantity=r.quantity,
        stack_coverage=r.stack_coverage, matched=r.matched, legality=r.legality,
        proxy=r.proxy, special=r.special, language=r.language, finish=r.finish,
    )


async def _deck_detail(session: AsyncSession, deck: Deck, fmt: str | None) -> DeckDetailOut:
    cov = await deck_coverage(session, deck=deck, fmt=fmt or None)
    return DeckDetailOut(
        id=deck.id, name=deck.name, pct_own=cov.pct_own,
        total_needed=cov.total_needed, total_owned=cov.total_owned,
        missing_count=cov.missing_count, missing_cost=round(cov.missing_cost, 2),
        fmt=cov.fmt, is_legal=cov.is_legal if cov.fmt else None, illegal_count=cov.illegal_count,
        main=[_deck_card_out(r) for r in cov.main], side=[_deck_card_out(r) for r in cov.side],
    )


async def _require_deck(session: AsyncSession, deck_id: int) -> Deck:
    deck = await session.get(Deck, deck_id)
    if deck is None:
        raise HTTPException(status_code=404, detail="Deck not found.")
    return deck


@router.get("/decks/{deck_id}", response_model=DeckDetailOut)
async def api_deck(
    deck_id: int, format: str = "", session: AsyncSession = Depends(get_session)
) -> DeckDetailOut:
    return await _deck_detail(session, await _require_deck(session, deck_id), fmt=format)


@router.post("/decks", response_model=DeckDetailOut, status_code=201)
async def api_deck_create(
    body: DeckCreateIn, session: AsyncSession = Depends(get_session)
) -> DeckDetailOut:
    _guard_writable()
    deck = await create_deck(session, body.name, body.decklist)
    return await _deck_detail(session, deck, fmt=None)


@router.patch("/decks/{deck_id}", response_model=DeckDetailOut)
async def api_deck_update(
    deck_id: int, body: DeckUpdateIn, session: AsyncSession = Depends(get_session)
) -> DeckDetailOut:
    _guard_writable()
    deck = await _require_deck(session, deck_id)
    if body.name is not None:
        deck.name = body.name.strip()[:256] or deck.name
    await session.commit()
    return await _deck_detail(session, deck, fmt=None)


@router.delete("/decks/{deck_id}", response_model=OkOut)
async def api_deck_delete(deck_id: int, session: AsyncSession = Depends(get_session)) -> OkOut:
    _guard_writable()
    deck = await session.get(Deck, deck_id)
    if deck is not None:
        await session.delete(deck)
        await session.commit()
    return OkOut()


@router.get("/decks/{deck_id}/export", response_class=PlainTextResponse)
async def api_deck_export(
    deck_id: int, fmt: str = "text", session: AsyncSession = Depends(get_session)
) -> PlainTextResponse:
    deck = await _require_deck(session, deck_id)
    if fmt not in EXPORT_FORMATS:
        fmt = "text"
    cards = await collect_export_cards(session, deck)
    return PlainTextResponse(render_deck(cards, fmt))


@router.patch("/decks/{deck_id}/cards/{card_id}", response_model=OkOut)
async def api_deck_card_update(
    deck_id: int, card_id: int, body: DeckCardUpdateIn,
    session: AsyncSession = Depends(get_session),
) -> OkOut:
    _guard_writable()
    dc = await session.get(DeckCard, card_id)
    if dc is None or dc.deck_id != deck_id:
        raise HTTPException(status_code=404, detail="Card not found in this deck.")
    await apply_deck_card_edit(
        session, dc, scryfall_id=body.scryfall_id, language=body.language,
        proxy=body.proxy, special=body.special,
    )
    return OkOut()


@router.get("/wishlist", response_model=WishlistOut)
async def api_wishlist(
    currency: str = "usd", session: AsyncSession = Depends(get_session)
) -> WishlistOut:
    cur = normalize_currency(currency) or "usd"
    view = await list_wishlist(session, cur)
    items = []
    for item in view.items:
        prices = item.card.prices or {}
        raw = prices.get(cur) if cur == "eur" else prices.get("usd")
        items.append(WishlistItemOut(
            scryfall_id=str(item.scryfall_id), name=item.card.name,
            set_code=item.card.set_code, quantity=item.quantity, note=item.note,
            price=float(raw) if raw else None,
        ))
    return WishlistOut(total_cards=view.total_cards, total_cost=view.total_cost, items=items)


@router.get("/stats", response_model=StatsOut)
async def api_stats(
    currency: str = "usd", session: AsyncSession = Depends(get_session)
) -> StatsOut:
    s = await collection_stats(session, normalize_currency(currency) or "usd")
    return StatsOut(
        total_cards=s.total_cards, printings=s.printings, distinct_cards=s.distinct_cards,
        total_value=round(s.total_value, 2),
        by_color=_bars(s.by_color), by_rarity=_bars(s.by_rarity), by_type=_bars(s.by_type),
        by_set=_bars(s.by_set), mana_curve=_bars(s.mana_curve),
        most_valuable=[ValuedOut(scryfall_id=v.scryfall_id, name=v.name, set_code=v.set_code,
                                 usd=round(v.usd, 2)) for v in s.most_valuable],
    )


def _collection_row(s: CollectionCard, currency: str) -> CollectionRowOut:
    prices = s.card.prices or {}
    raw = prices.get("eur") if currency == "eur" else prices.get("usd")
    return CollectionRowOut(
        id=s.id, scryfall_id=str(s.scryfall_id), name=s.card.name, set_code=s.card.set_code,
        collector_number=s.card.collector_number, quantity=s.quantity, finish=s.finish,
        condition=s.condition, language=s.language, location=s.location, tags=s.tags,
        price=float(raw) if raw else None, image=image_url(s.card.raw), version=s.version,
    )


@router.get("/collection", response_model=CollectionListOut)
async def api_collection_list(
    page: int = 1,
    page_size: int = 50,
    q: str = "",
    location: int | None = None,
    currency: str = "usd",
    session: AsyncSession = Depends(get_session),
) -> CollectionListOut:
    page = max(1, page)
    page_size = min(max(1, page_size), 200)
    cur = normalize_currency(currency) or "usd"
    stmt = select(CollectionCard).join(Card, Card.scryfall_id == CollectionCard.scryfall_id)
    if q:
        stmt = stmt.where(func.lower(Card.name).like(f"%{q.lower()}%"))
    if location:
        stmt = stmt.where(CollectionCard.location == location)
    total = await session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = (
        await session.execute(
            stmt.order_by(Card.name, CollectionCard.id)
            .offset((page - 1) * page_size).limit(page_size)
        )
    ).scalars().all()
    return CollectionListOut(
        total=total, page=page, page_size=page_size,
        total_pages=(total + page_size - 1) // page_size,
        items=[_collection_row(s, cur) for s in rows],
    )


# --- mutations ----------------------------------------------------------------------------------

class CollectionAddIn(BaseModel):
    scryfall_id: str
    quantity: int = 1
    finish: str = "normal"
    condition: str | None = None
    language: str = "en"
    location: int | None = None


@router.post("/collection", response_model=OkOut)
async def api_collection_add(
    body: CollectionAddIn, session: AsyncSession = Depends(get_session)
) -> OkOut:
    _guard_writable()
    stack = await add_or_increment(
        session, body.scryfall_id, body.quantity, finish=body.finish,
        condition=body.condition, language=body.language, location=body.location,
    )
    if stack is None:
        raise HTTPException(status_code=404, detail="Unknown card.")
    return OkOut(quantity=stack.quantity)


@router.patch("/collection/{row_id}", response_model=CollectionRowOut)
async def api_collection_update(
    row_id: int, body: StackUpdateIn, currency: str = "usd",
    session: AsyncSession = Depends(get_session),
) -> CollectionRowOut:
    _guard_writable()
    fields = body.model_dump(exclude_unset=True)
    expected = fields.pop("version", None)
    try:
        stack = await update_stack(session, row_id, expected_version=expected, **fields)
    except StaleStackError as exc:
        raise _stale(exc) from exc
    if stack is None:
        raise HTTPException(status_code=404, detail="Stack not found.")
    return _collection_row(stack, normalize_currency(currency) or "usd")


@router.delete("/collection/{row_id}", response_model=OkOut)
async def api_collection_delete(
    row_id: int, version: int | None = None, session: AsyncSession = Depends(get_session)
) -> OkOut:
    """Delete a stack. Pass ``?version=`` to be refused (409) if it changed meanwhile (#207)."""
    _guard_writable()
    try:
        deleted = await delete_stack(session, row_id, expected_version=version)
    except StaleStackError as exc:
        raise _stale(exc) from exc
    if deleted is None:
        raise HTTPException(status_code=404, detail="Stack not found.")
    return OkOut()


class TagIn(BaseModel):
    tag: str


@router.post("/collection/{scryfall_id}/tags", response_model=OkOut)
async def api_add_tag(
    scryfall_id: str, body: TagIn, session: AsyncSession = Depends(get_session)
) -> OkOut:
    _guard_writable()
    stack_id = (await scryfall_ids_to_stack_ids(session, [scryfall_id]))[0]
    await modify_stack_tag(session, stack_id, tag=body.tag)
    return OkOut(tags=(await session.get(CollectionCard, stack_id)).tags)


@router.delete("/collection/{scryfall_id}/tags", response_model=OkOut)
async def api_remove_tag(
    scryfall_id: str, tag: str = Query(...), session: AsyncSession = Depends(get_session)
) -> OkOut:
    _guard_writable()
    stack_id = (await scryfall_ids_to_stack_ids(session, [scryfall_id]))[0]
    await modify_stack_tag(session, stack_id, tag=tag, remove=True)
    return OkOut(tags=(await session.get(CollectionCard, stack_id)).tags)


class WishlistAddIn(BaseModel):
    scryfall_id: str
    quantity: int = 1
    note: str | None = None


@router.post("/wishlist", response_model=OkOut)
async def api_wishlist_add(
    body: WishlistAddIn, session: AsyncSession = Depends(get_session)
) -> OkOut:
    _guard_writable()
    item = await add_to_wishlist(session, body.scryfall_id, body.quantity, body.note)
    if item is None:
        raise HTTPException(status_code=404, detail="Unknown card.")
    return OkOut(quantity=item.quantity)


@router.delete("/wishlist/{scryfall_id}", response_model=OkOut)
async def api_wishlist_remove(
    scryfall_id: str, session: AsyncSession = Depends(get_session)
) -> OkOut:
    _guard_writable()
    await remove_from_wishlist(session, scryfall_id)
    return OkOut()


# --- prices / sets / checklists / saved searches ------------------------------------------------

class PricePointOut(BaseModel):
    date: str
    value: float


class MoverOut(BaseModel):
    name: str
    set_code: str
    scryfall_id: str
    old: float
    new: float
    delta: float
    pct: float


class MoversOut(BaseModel):
    gainers: list[MoverOut] = []
    losers: list[MoverOut] = []


class PLCardOut(BaseModel):
    name: str
    set_code: str
    scryfall_id: str
    finish: str
    quantity: int
    cost: float
    market: float
    total_delta: float
    pct: float


class ProfitLossOut(BaseModel):
    cost_basis: float
    market_value: float
    unrealized: float
    pct: float
    winners: list[PLCardOut] = []
    losers: list[PLCardOut] = []


class PricesOut(BaseModel):
    current_value: float
    series: list[PricePointOut]
    movers: MoversOut
    profit_loss: ProfitLossOut


def _mover_out(m) -> MoverOut:
    return MoverOut(name=m.name, set_code=m.set_code, scryfall_id=m.scryfall_id,
                    old=round(m.old, 2), new=round(m.new, 2), delta=round(m.delta, 2),
                    pct=round(m.pct, 1))


def _pl_out(c) -> PLCardOut:
    return PLCardOut(name=c.name, set_code=c.set_code, scryfall_id=c.scryfall_id, finish=c.finish,
                     quantity=c.quantity, cost=round(c.cost, 2), market=round(c.market, 2),
                     total_delta=round(c.total_delta, 2), pct=round(c.pct, 1))


@router.get("/prices", response_model=PricesOut)
async def api_prices(session: AsyncSession = Depends(get_session)) -> PricesOut:
    series = await value_series(session)
    points = [PricePointOut(date=s.captured_at.date().isoformat(), value=round(s.total_usd, 2))
              for s in series]
    movers = await biggest_movers(session)
    pl = await collection_pl(session)
    return PricesOut(
        current_value=points[-1].value if points else 0.0,
        series=points,
        movers=MoversOut(gainers=[_mover_out(m) for m in (movers.gainers or [])],
                         losers=[_mover_out(m) for m in (movers.losers or [])]),
        profit_loss=ProfitLossOut(
            cost_basis=round(pl.cost_basis, 2), market_value=round(pl.market_value, 2),
            unrealized=round(pl.unrealized, 2), pct=round(pl.pct, 1),
            winners=[_pl_out(c) for c in pl.winners], losers=[_pl_out(c) for c in pl.losers]),
    )


class CardPricesOut(BaseModel):
    scryfall_id: str
    currency: str
    range: str
    approximate: bool = False
    series: list[PricePointOut] = []


@router.get("/cards/{scryfall_id}/prices", response_model=CardPricesOut)
async def api_card_prices(
    scryfall_id: str,
    chart_range: str = Query(DEFAULT_RANGE, alias="range"),
    currency_code: str | None = Query(None, alias="currency"),
    session: AsyncSession = Depends(get_session),
) -> CardPricesOut:
    """One card's price history (#233) — the JSON twin of the card page's chart.

    History is recorded in USD and converted on read. ``currency`` overrides the collection
    preference (``hist_currency``, falling back to ``currency``); ``approximate`` is True when no
    historical FX rates were available and today's rate stood in for every point.
    """
    card = await _get_card(session, scryfall_id)
    prefs = await get_preferences(session)
    code = normalize_currency(currency_code) or prefs.hist_currency or prefs.currency
    series, approximate = await card_series_in_currency(
        session, card.scryfall_id, range_days(chart_range), code
    )
    return CardPricesOut(
        scryfall_id=str(card.scryfall_id),
        currency=code,
        range=chart_range if chart_range in dict(CHART_RANGES) else DEFAULT_RANGE,
        approximate=approximate,
        series=[PricePointOut(date=p.captured_at.date().isoformat(), value=round(p.total_usd, 2))
                for p in series],
    )


class SetProgressOut(BaseModel):
    code: str
    name: str
    set_type: str
    released_at: str | None = None
    total: int
    owned: int
    missing: int
    pct: float
    complete: bool


class MissingCardOut(BaseModel):
    scryfall_id: str
    name: str
    collector_number: str
    rarity: str | None = None


class SetDetailOut(BaseModel):
    code: str
    name: str
    set_type: str
    total: int
    owned: int
    missing: int
    pct: float
    missing_cards: list[MissingCardOut]


@router.get("/sets", response_model=list[SetProgressOut])
async def api_sets(session: AsyncSession = Depends(get_session)) -> list[SetProgressOut]:
    return [
        SetProgressOut(
            code=s.code, name=s.name, set_type=s.set_type,
            released_at=s.released_at.isoformat() if s.released_at else None,
            total=s.total, owned=s.owned, missing=s.missing, pct=s.pct, complete=s.complete,
        )
        for s in await set_progress(session)
    ]


@router.get("/sets/{code}", response_model=SetDetailOut)
async def api_set_detail(
    code: str, session: AsyncSession = Depends(get_session)
) -> SetDetailOut:
    d = await set_detail(session, code)
    if d is None:
        raise HTTPException(status_code=404, detail="Set not found.")
    return SetDetailOut(
        code=d.code, name=d.name, set_type=d.set_type, total=d.total, owned=d.owned,
        missing=d.missing, pct=d.pct,
        missing_cards=[MissingCardOut(scryfall_id=m.scryfall_id, name=m.name,
                                      collector_number=m.collector_number, rarity=m.rarity)
                       for m in d.missing_cards],
    )


class ChecklistSummaryOut(BaseModel):
    id: int
    name: str
    total: int


class ChecklistRowOut(BaseModel):
    item_id: int
    name: str
    scryfall_id: str | None = None
    matched: bool
    owned: bool


class ChecklistDetailOut(BaseModel):
    id: int
    name: str
    total: int
    total_owned: int
    unmatched: int
    pct_own: int
    rows: list[ChecklistRowOut]


class ChecklistCreateIn(BaseModel):
    name: str = ""
    cards: str = ""


class ChecklistItemsIn(BaseModel):
    cards: str = ""


class ChecklistItemUpdateIn(BaseModel):
    name: str


class ChecklistItemsAddedOut(BaseModel):
    added: int
    checklist: ChecklistDetailOut


async def _get_checklist(session: AsyncSession, checklist_id: int) -> Checklist:
    cl = (
        await session.execute(
            select(Checklist).where(Checklist.id == checklist_id)
            .options(selectinload(Checklist.items))
        )
    ).scalar_one_or_none()
    if cl is None:
        raise HTTPException(status_code=404, detail="Checklist not found.")
    return cl


async def _checklist_out(session: AsyncSession, cl: Checklist) -> ChecklistDetailOut:
    cov = await checklist_coverage(session, cl)
    return ChecklistDetailOut(
        id=cl.id, name=cl.name, total=cov.total, total_owned=cov.total_owned,
        unmatched=cov.unmatched, pct_own=cov.pct_own,
        rows=[ChecklistRowOut(item_id=r.item_id, name=r.name, scryfall_id=r.scryfall_id,
                              matched=r.matched, owned=r.owned) for r in cov.rows],
    )


@router.get("/checklists", response_model=list[ChecklistSummaryOut])
async def api_checklists(session: AsyncSession = Depends(get_session)) -> list[ChecklistSummaryOut]:
    rows = (
        await session.execute(
            select(Checklist.id, Checklist.name, func.count(ChecklistItem.id))
            .outerjoin(ChecklistItem).group_by(Checklist.id).order_by(Checklist.created_at.desc())
        )
    ).all()
    return [ChecklistSummaryOut(id=i, name=n, total=t) for i, n, t in rows]


@router.get("/checklists/{checklist_id}", response_model=ChecklistDetailOut)
async def api_checklist_detail(
    checklist_id: int, session: AsyncSession = Depends(get_session)
) -> ChecklistDetailOut:
    return await _checklist_out(session, await _get_checklist(session, checklist_id))


@router.post("/checklists", response_model=ChecklistDetailOut, status_code=201)
async def api_checklist_create(
    body: ChecklistCreateIn, session: AsyncSession = Depends(get_session)
) -> ChecklistDetailOut:
    """Create a checklist from pasted card names, one per line.

    Accepts decklist-shaped lines too — a leading count, a trailing ``(set) 123`` printing hint and
    ``*foil*`` markers are stripped, comment/sideboard lines are skipped, and duplicates collapse.
    Names that don't resolve are **kept** as unmatched rows rather than dropped.
    """
    _guard_writable()
    cl = await create_checklist(session, body.name, body.cards)
    return await _checklist_out(session, await _get_checklist(session, cl.id))


@router.delete("/checklists/{checklist_id}", response_model=OkOut)
async def api_checklist_delete(
    checklist_id: int, session: AsyncSession = Depends(get_session)
) -> OkOut:
    """Delete a checklist and its items.

    Idempotent, so a replayed offline delete still returns ok.
    """
    _guard_writable()
    cl = await session.get(Checklist, checklist_id)
    if cl is not None:
        await session.delete(cl)
        await session.commit()
    return OkOut()


@router.post("/checklists/{checklist_id}/items", response_model=ChecklistItemsAddedOut)
async def api_checklist_add_items(
    checklist_id: int, body: ChecklistItemsIn, session: AsyncSession = Depends(get_session)
) -> ChecklistItemsAddedOut:
    """Add cards to a checklist. Names already on it are skipped; ``added`` reports how many
    were actually new, so a client can tell a no-op apart from a success."""
    _guard_writable()
    cl = await _get_checklist(session, checklist_id)
    added = await add_checklist_items(session, cl, body.cards)
    return ChecklistItemsAddedOut(
        added=added, checklist=await _checklist_out(session, await _get_checklist(session, cl.id))
    )


@router.patch("/checklists/{checklist_id}/items/{item_id}", response_model=ChecklistDetailOut)
async def api_checklist_edit_item(
    checklist_id: int, item_id: int, body: ChecklistItemUpdateIn,
    session: AsyncSession = Depends(get_session),
) -> ChecklistDetailOut:
    """Change an item's card, re-resolving the new name against the collection."""
    _guard_writable()
    await _get_checklist(session, checklist_id)
    if not body.name.strip():
        raise HTTPException(status_code=400, detail="A card name is required.")
    if not await rename_checklist_item(session, checklist_id, item_id, body.name):
        raise HTTPException(status_code=404, detail="Checklist item not found.")
    return await _checklist_out(session, await _get_checklist(session, checklist_id))


@router.delete("/checklists/{checklist_id}/items/{item_id}", response_model=OkOut)
async def api_checklist_delete_item(
    checklist_id: int, item_id: int, session: AsyncSession = Depends(get_session)
) -> OkOut:
    """Remove one card from a checklist.

    404s on an unknown *checklist* (a client addressing the wrong list should hear about it), but
    an already-removed item still returns ok so a replayed offline delete isn't a spurious failure.
    """
    _guard_writable()
    await _get_checklist(session, checklist_id)
    await remove_checklist_item(session, checklist_id, item_id)
    return OkOut()


@router.post("/checklists/{checklist_id}/wishlist", response_model=OkOut)
async def api_checklist_to_wishlist(
    checklist_id: int, session: AsyncSession = Depends(get_session)
) -> OkOut:
    """Add every missing (matched) card on the checklist to the wishlist.

    ``quantity`` reports how many were added. Unmatched rows are skipped — there is no printing to
    wishlist — which is why ``unmatched`` on the detail response is worth surfacing to the user.
    """
    _guard_writable()
    cl = await _get_checklist(session, checklist_id)
    return OkOut(quantity=await add_checklist_missing(session, cl))


class SavedSearchOut(BaseModel):
    id: int
    name: str
    query: str
    scope: str
    sort: str
    direction: str
    new_count: int


def _saved_out(s: SavedSearch) -> SavedSearchOut:
    return SavedSearchOut(id=s.id, name=s.name, query=s.query, scope=s.scope, sort=s.sort,
                          direction=s.direction, new_count=len(s.new_ids or []))


@router.get("/saved", response_model=list[SavedSearchOut])
async def api_saved(session: AsyncSession = Depends(get_session)) -> list[SavedSearchOut]:
    rows = (
        await session.execute(select(SavedSearch).order_by(SavedSearch.created_at.desc()))
    ).scalars().all()
    return [_saved_out(s) for s in rows]


class SavedSearchIn(BaseModel):
    name: str
    query: str = ""
    scope: str = SearchScope.COLLECTION.value
    sort: str = DEFAULT_SORT
    direction: str = "asc"


@router.post("/saved", response_model=SavedSearchOut, status_code=201)
async def api_saved_create(
    body: SavedSearchIn, session: AsyncSession = Depends(get_session)
) -> SavedSearchOut:
    """Create or overwrite a saved search.

    Single-user, so the name is the unique key: posting an existing name updates it in place
    rather than erroring, which also makes a replayed offline write safe.
    """
    _guard_writable()
    saved = await upsert_saved(session, body.name, body.query, body.scope, body.sort,
                               body.direction)
    return _saved_out(saved)


@router.delete("/saved/{saved_id}", response_model=OkOut)
async def api_saved_delete(
    saved_id: int, session: AsyncSession = Depends(get_session)
) -> OkOut:
    """Delete a saved search. Idempotent: deleting one that is already gone still returns ok,
    so an offline client replaying its queue does not see a spurious failure."""
    _guard_writable()
    await delete_saved_by_id(session, saved_id)
    return OkOut()


@router.post("/saved/{saved_id}/reviewed", response_model=SavedSearchOut)
async def api_saved_reviewed(
    saved_id: int, session: AsyncSession = Depends(get_session)
) -> SavedSearchOut:
    """Mark a saved search's new matches as seen, clearing ``new_count``.

    The write half of the alert loop: ``GET /saved`` reports how many cards newly match, and a
    client that has shown them to the user calls this to reset the badge — the same thing the
    web UI does when you open a saved search.
    """
    _guard_writable()
    saved = await session.get(SavedSearch, saved_id)
    if saved is None:
        raise HTTPException(status_code=404, detail="Saved search not found.")
    await clear_new(session, saved_id)
    await session.refresh(saved)
    return _saved_out(saved)


# --- collection import (two-phase: stage -> confirm) --------------------------------------------

class ImportIn(BaseModel):
    text: str


class ConflictOut(BaseModel):
    index: int
    name: str
    finish: str
    existing_qty: int
    import_qty: int


class ImportPreviewOut(BaseModel):
    token: str
    source_format: str
    total_rows: int
    matched_count: int
    unmatched_count: int
    new_stacks: int
    unmatched_samples: list[str]
    conflicts: list[ConflictOut]


class ImportConfirmIn(BaseModel):
    token: str
    strategy: str = "increment"
    decisions: dict[int, str] | None = None


class ImportResultOut(BaseModel):
    ok: bool = True
    strategy: str
    inserted: int
    updated: int
    total_quantity: int


@router.post("/import", response_model=ImportPreviewOut)
async def api_import_stage(
    body: ImportIn, session: AsyncSession = Depends(get_session)
) -> ImportPreviewOut:
    _guard_writable()
    try:
        preview = await stage_upload(session, body.text)
    except UnknownFormatError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ImportPreviewOut(
        token=preview.token, source_format=preview.source_format, total_rows=preview.total_rows,
        matched_count=preview.matched_count, unmatched_count=preview.unmatched_count,
        new_stacks=preview.new_stacks,
        unmatched_samples=[r.name for r in preview.unmatched_samples],
        conflicts=[ConflictOut(index=c.index, name=c.name, finish=c.finish,
                               existing_qty=c.existing_qty, import_qty=c.import_qty)
                   for c in preview.conflicts],
    )


@router.post("/import/confirm", response_model=ImportResultOut)
async def api_import_confirm(
    body: ImportConfirmIn, session: AsyncSession = Depends(get_session)
) -> ImportResultOut:
    _guard_writable()
    try:
        strat = MergeStrategy(body.strategy)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Unknown merge strategy.") from exc
    try:
        summary = await confirm_upload(session, body.token, strat, body.decisions)
    except UnknownFormatError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return ImportResultOut(strategy=summary.strategy.value, inserted=summary.inserted,
                           updated=summary.updated, total_quantity=summary.total_quantity)


# --- Batch scan ingest (#164) --------------------------------------------------------------------

class ScanRowIn(BaseModel):
    """One scanned card. Identify it by ``scryfall_id``, or by ``set`` + ``collector_number``.

    ``name`` is accepted but is the weakest signal — a scanner that can read the collector number
    should send it, because a name alone resolves to *some* printing rather than the one in hand.
    """

    scryfall_id: str | None = None
    set: str | None = None
    collector_number: str | None = None
    name: str | None = None
    quantity: int = 1
    finish: str | None = None
    condition: str | None = None
    language: str | None = None


class ScanIn(BaseModel):
    rows: list[ScanRowIn]
    # Where these cards physically went. Applied to every row in the batch — a scan session is
    # "I am filling Box A", not a per-card decision.
    location: str | None = None


class ScanRowOut(BaseModel):
    index: int
    matched: bool
    method: str
    quantity: int
    scryfall_id: str | None = None
    name: str | None = None
    set: str | None = None
    collector_number: str | None = None


class ScanOut(BaseModel):
    ok: bool = True
    # True when this response is the stored answer to a batch that was already applied.
    replayed: bool = False
    idempotency_key: str | None = None
    total_rows: int
    matched: int
    unmatched: int
    inserted: int
    updated: int
    total_quantity: int
    location: str | None = None
    rows: list[ScanRowOut]


def _scan_out(report, *, key: str | None) -> ScanOut:
    """Shape a fresh ingest as a response. A *replay* is rebuilt from the stored dict instead."""
    return ScanOut(
        replayed=False, idempotency_key=key,
        total_rows=report.total_rows, matched=report.matched, unmatched=report.unmatched,
        inserted=report.inserted, updated=report.updated,
        total_quantity=report.total_quantity, location=report.location,
        rows=[ScanRowOut(index=r.index, matched=r.matched, method=r.method, quantity=r.quantity,
                         scryfall_id=r.scryfall_id, name=r.name, set=r.set_code,
                         collector_number=r.collector_number)
              for r in report.rows],
    )


@router.post("/scan", response_model=ScanOut)
async def api_scan(
    body: ScanIn, request: Request, session: AsyncSession = Depends(get_session)
) -> ScanOut:
    """Ingest a batch of scanned cards straight into the collection (#164).

    Send an ``Idempotency-Key`` header. The scanner is a phone on a home network with an offline
    queue, so the same batch *will* arrive twice; with a key, the second arrival returns the first
    one's answer (``replayed: true``) instead of adding the cards again. Without one the batch is
    applied as given, which is the caller's choice to make.
    """
    _guard_writable()
    if not body.rows:
        raise HTTPException(status_code=400, detail="No rows to ingest.")
    if len(body.rows) > MAX_SCAN_ROWS:
        raise HTTPException(
            status_code=413,
            detail=f"A batch may hold at most {MAX_SCAN_ROWS} rows; send several batches.",
        )

    key = (request.headers.get("Idempotency-Key") or "").strip()[:128]
    if key:
        prior = await session.scalar(
            select(ScanBatch).where(ScanBatch.idempotency_key == key)
        )
        if prior is not None:
            return ScanOut(**{**prior.response, "replayed": True})

    rows = [
        to_import_row(
            name=r.name, quantity=r.quantity, set_code=r.set,
            collector_number=r.collector_number, scryfall_id=r.scryfall_id,
            finish=r.finish, condition=r.condition, language=r.language,
        )
        for r in body.rows
    ]

    if not key:
        return _scan_out(await ingest_scan(session, rows, location=body.location), key=None)

    # The merge and the record of having done it are one transaction. Checking for the key first
    # (above) is only a fast path: two retries that race past that check both reach this commit,
    # where the unique index lets exactly one through and rolls the other's increments back with
    # it. Applying the batch and then discovering the key was taken would need the rows un-applied
    # afterwards, and a compensating decrement is not something to get wrong in someone's
    # collection.
    report = await ingest_scan(session, rows, location=body.location, commit=False)
    out = _scan_out(report, key=key)
    session.add(ScanBatch(idempotency_key=key, response=out.model_dump()))
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        prior = await session.scalar(select(ScanBatch).where(ScanBatch.idempotency_key == key))
        if prior is None:  # pragma: no cover - the index is the only source of this error
            raise
        return ScanOut(**{**prior.response, "replayed": True})
    return out


# --- Preferences (#203) — same data as the browser /prefs router, for external clients ----------

@router.get("/preferences", response_model=PreferencesOut)
async def api_preferences(session: AsyncSession = Depends(get_session)) -> PreferencesOut:
    return PreferencesOut(**(await get_preferences(session)).to_dict())


@router.patch("/preferences", response_model=PreferencesOut)
async def api_preferences_update(
    body: PreferencesUpdateIn, session: AsyncSession = Depends(get_session)
) -> PreferencesOut:
    _guard_writable()
    prefs = await update_preferences(session, **body.model_dump(exclude_unset=True))
    return PreferencesOut(**prefs.to_dict())
