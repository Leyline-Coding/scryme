"""Manual collection editing routes.

Card-page editing (add a stack, nudge quantity, delete) returns the ``_card_collection`` partial so
HTMX can swap just that block. Bulk actions operate on printings selected in the results grid and
redirect back to the same search.
"""

from __future__ import annotations

import uuid
from datetime import date
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.card import _image
from src.collection_edit import (
    _CONDITION_CODES,
    _STACK_NOT_FOUND,
    StaleStackError,
    add_or_increment,
    adjust_quantity,
    bulk_add_to_collection,
    delete_stack,
    move_stack_location,
    move_stacks_location,
    owned_for_oracle,
    pull_stack_from_existing_stack,
    remove_copies,
    scryfall_ids_to_stack_ids,
    stack_ids_to_scryfall_ids,
)
from src.combine import (
    FINISHES,
    CombineError,
    StackMove,
    combine_choice,
    combine_stacks,
    finishes_of,
)
from src.config import get_settings
from src.db import get_session
from src.decks import DECK_LANGUAGES, add_cards_to_deck
from src.fx import rate as fx_rate
from src.grading import clear_grade, safe_photo_path, save_grade_photo, set_grade
from src.locations import find_or_create_grouped_locations
from src.models import Card, CollectionCard, Location
from src.routes.validators import ValidCondition, ValidFinish, ValidLanguage
from src.tags import modify_stacks_tag
from src.templating import templates
from src.trade_pool import open_pools, trade_pool_in, trade_pool_out
from src.wishlist import add_to_wishlist

router = APIRouter(tags=["collection"])



def _guard_writable() -> None:
    if get_settings().read_only:
        raise HTTPException(status_code=403, detail="This instance is read-only.")



async def _collection_partial_generator(
    request: Request, session: AsyncSession, scryfall_id: uuid.UUID, conflict: bool = False
) -> dict:
    card = await session.get(Card, scryfall_id)
    if(card is None):
        raise HTTPException(status_code=404, detail="Card not found.")
    owned = list(
        (
            await session.execute(
                select(CollectionCard)
                .where(CollectionCard.scryfall_id == card.scryfall_id)
                .order_by(CollectionCard.finish, CollectionCard.language)
            )
        )
        .scalars()
        .all()
    )

    if card.oracle_id is not None:
        all_oracle_printings = list(
            (
                await session.execute(
                    select(Card, CollectionCard)
                    .outerjoin(CollectionCard, CollectionCard.scryfall_id==Card.scryfall_id)
                    .where(Card.oracle_id == card.oracle_id)
                    .order_by(Card.released_at.desc(), Card.collector_number.asc())
                )
            )
            .tuples()
            .all()
        )
    else:
        all_oracle_printings = []

    return {
            "card":card,
            "owned_this_printing": owned,
            "owned_total": sum(s.quantity for s in owned),
            "owned_foil": any((s.finish or "").lower() == "foil" for s in owned),
            "owned_etched": any((s.finish or "").lower() == "etched" for s in owned),
            "read_only": get_settings().read_only,
            "all_oracle_printings": [
                c
                for c, _ in all_oracle_printings
            ],
            # The same printings, shaped for the image-grid printing picker
            # (reusables/printing_picker.html): plain values the template can serialize.
            "printing_options": [
                {
                    "scryfall_id": str(c.scryfall_id),
                    "name": c.name,
                    "set_code": c.set_code,
                    "set_name": c.set_name,
                    "rarity": c.rarity,
                    "collector_number": c.collector_number,
                    "released_at": c.released_at.isoformat() if c.released_at else None,
                    "image": _image(c),
                }
                for c, _ in all_oracle_printings
            ],
            "all_owned_oracle_printing_stacks": [
                (c,ccs)
                for c, ccs in all_oracle_printings
                if ccs is not None
            ],
            "all_owned_oracle_printings_quantity": sum([
                cc.quantity
                for _, cc in all_oracle_printings
                if cc is not None
            ]),
            "conflict": conflict,
            "grouped_locations": await find_or_create_grouped_locations(session),
            "trade_pools": await open_pools(session),
            "languages": DECK_LANGUAGES,
            "condition_codes": _CONDITION_CODES,
        }


async def _collection_partial(
    request: Request, session: AsyncSession, scryfall_id: uuid.UUID, conflict: bool = False
) -> HTMLResponse:


    return templates.TemplateResponse(
        request,
        "_card_collection.html",
        (await _collection_partial_generator(request, session, scryfall_id)),
    )






@router.post("/collection/add", response_class=HTMLResponse)
async def add(
    request: Request,
    scryfall_id: str = Form(...),
    quantity: int = Form(1),
    finish: str = Form("normal"),
    condition: str = Form(""),
    language: str = Form("en"),
    location: int | None = Form(None),
    session: AsyncSession = Depends(get_session),
) -> HTMLResponse:
    _guard_writable()
    sid = uuid.UUID(scryfall_id)
    await add_or_increment(session, sid, quantity, finish=finish, condition=condition,
                           language=language, location=location)
    return await _collection_partial(request, session, sid)


@router.post("/collection/stack/{stack_id}/adjust", response_class=HTMLResponse)
async def adjust(
    request: Request,
    stack_id: int,
    delta: int = Form(...),
    session: AsyncSession = Depends(get_session),
) -> HTMLResponse:
    _guard_writable()
    sid = await adjust_quantity(session, stack_id, delta)
    if sid is None:
        raise HTTPException(status_code=404, detail=_STACK_NOT_FOUND)
    return await _collection_partial(request, session, sid)


def _expected(raw: str) -> int | None:
    """The version a form was rendered with; absent or unparseable means "don't guard".

    An old page that predates this feature simply behaves as it always did, rather than becoming
    unusable — the guard is a safety net, not a gate.
    """
    raw = (raw or "").strip()
    return int(raw) if raw.isdigit() else None


async def _conflict(
    request: Request, session: AsyncSession, scryfall_id: uuid.UUID
) -> HTMLResponse:
    """Re-render the card's stacks with a "this changed" notice, at HTTP 409.

    The current values come back with it: the editor needs to see what it is *now* to decide
    whether to re-apply, so failing without them would cost two edits instead of one.
    """
    resp = await _collection_partial(request, session, scryfall_id, conflict=True)
    resp.status_code = 409
    return resp


@router.post("/collection/stack/{stack_id}/delete", response_class=HTMLResponse)
async def remove_stack(
    request: Request,
    stack_id: int,
    version: str = Form(""),
    session: AsyncSession = Depends(get_session),
) -> HTMLResponse:
    """Delete a stack, refusing if it changed since the page was rendered (#207)."""
    _guard_writable()
    stack = await session.get(CollectionCard, stack_id)
    if stack is None:
        raise HTTPException(status_code=404, detail=_STACK_NOT_FOUND)
    card_sid = stack.scryfall_id
    try:
        await delete_stack(session, stack_id, expected_version=_expected(version))
    except StaleStackError:
        return await _conflict(request, session, card_sid)
    return await _collection_partial(request, session, card_sid)


@router.get("/card/{scryfall_id}/remove-modal", response_class=HTMLResponse)
async def remove_modal(
    request: Request, scryfall_id: str, session: AsyncSession = Depends(get_session)
) -> HTMLResponse:
    """The remove-from-collection modal: pick how many copies (and which printings) to remove."""
    card = await session.get(Card, uuid.UUID(scryfall_id))
    if card is None:
        raise HTTPException(status_code=404, detail="Card not found.")
    if card.oracle_id is not None:
        stacks = await owned_for_oracle(session, card.oracle_id)
    else:
        owned = (await session.execute(
            select(CollectionCard).where(CollectionCard.scryfall_id == card.scryfall_id)
        )).scalars().all()
        stacks = [(cc, card) for cc in owned]
    return templates.TemplateResponse(
        request, "_card_bulk_modal.html",
        {"card_id": scryfall_id, "name": card.name, "stacks": stacks,
         "read_only": get_settings().read_only},
    )


@router.post("/collection/remove", response_class=HTMLResponse)
async def remove_route(
    request: Request,
    card_id: str = Form(...),
    stack_id: list[int] = Form(default=[]),
    count: list[int] = Form(default=[]),
    session: AsyncSession = Depends(get_session),
) -> HTMLResponse:
    _guard_writable()
    await remove_copies(session, list(zip(stack_id, count, strict=False)))
    return await _collection_partial(request, session, uuid.UUID(card_id))


@router.post("/collection/stack/{stack_id}/edit", response_class=HTMLResponse)
async def locate_collection_stack(
    request: Request,
    stack_id: int,
    printing: str = Form(""),
    finish: ValidFinish = Form(""),
    condition: ValidCondition = Form(""),
    language: ValidLanguage = Form(""),
    location_moved: bool = Form(False), #location_id = None is a valid edited location
    location_id: int = Form(None),
    session: AsyncSession = Depends(get_session),
) -> HTMLResponse:
    """Unified location picker (#160): file a stack into a box, binder, or deck. """
    _guard_writable()
    stack = await session.get(CollectionCard, stack_id)
    if stack is None:
        raise HTTPException(status_code=404, detail=_STACK_NOT_FOUND)
    scryfall_id = stack.scryfall_id
    if(stack and condition):
        stack.condition = condition
    if(stack and language):
        stack.language = language
    if(stack and finish):
        stack.finish = finish
    if(stack and printing):
        stack.scryfall_id = uuid.UUID(printing)
    await session.commit()
    if(location_moved):
      new_stack_id = await move_stack_location(session, stack_id=stack_id, location_id=location_id)
      if(not new_stack_id):
          raise HTTPException(status_code=404, detail=_STACK_NOT_FOUND)
    return await _collection_partial(request, session, scryfall_id)


@router.post("/collection/stack/{stack_id}/grade", response_class=HTMLResponse)
async def grade_stack(
    request: Request,
    stack_id: int,
    company: str = Form(""),
    grade: str = Form(""),
    cert: str = Form(""),
    value_override: str = Form(""),
    photo: UploadFile | None = File(None),
    session: AsyncSession = Depends(get_session),
) -> HTMLResponse:
    """Set graded-card metadata (+ optional photo) on a stack (#179)."""
    _guard_writable()
    stack = await session.get(CollectionCard, stack_id)
    if stack is None:
        raise HTTPException(status_code=404, detail=_STACK_NOT_FOUND)
    try:
        override = float(value_override) if value_override.strip() else None
    except ValueError:
        override = None
    await set_grade(session, stack_id, company=company, grade=grade, cert=cert,
                    value_override=override)
    if photo is not None and photo.filename:
        await save_grade_photo(session, stack_id, photo)
    return await _collection_partial(request, session, stack.scryfall_id)


@router.post("/collection/stack/{stack_id}/grade/clear", response_class=HTMLResponse)
async def grade_clear(
    request: Request, stack_id: int, session: AsyncSession = Depends(get_session)
) -> HTMLResponse:
    _guard_writable()
    stack = await session.get(CollectionCard, stack_id)
    if stack is None:
        raise HTTPException(status_code=404, detail=_STACK_NOT_FOUND)
    sid = stack.scryfall_id
    await clear_grade(session, stack_id)
    return await _collection_partial(request, session, sid)


@router.post("/collection/stack/{stack_id}/pull", response_class=HTMLResponse)
async def pull_stack(
    request: Request,
    stack_id: int,
    version: str = Form(""),
    session: AsyncSession = Depends(get_session),
) -> HTMLResponse:
    """Pull one card from an existing stack into a new stack with all the same attributes."""
    _guard_writable()
    stack = await session.get(CollectionCard, stack_id)
    if stack is None:
        raise HTTPException(status_code=404, detail=_STACK_NOT_FOUND)

    try:
        # Call the pull function from collection_edit
        card_sid = await pull_stack_from_existing_stack(
            session, stack_id, expected_version=_expected(version)
        )
    except StaleStackError:
        return await _conflict(request, session, stack.scryfall_id)

    if card_sid is None:
        raise HTTPException(status_code=404, detail="Failed to pull stack.")

    return await _collection_partial(request, session, card_sid)


@router.get("/collection/stack/{stack_id}/purchase-modal", response_class=HTMLResponse)
async def purchase_modal(
    request: Request,
    stack_id: int,
    session: AsyncSession = Depends(get_session),
) -> HTMLResponse:
    """Return the modal for editing purchase information."""
    _guard_writable()
    stack = await session.get(CollectionCard, stack_id)
    if stack is None:
        raise HTTPException(status_code=404, detail=_STACK_NOT_FOUND)

    # Get current date in YYYY-MM-DD format for the default value
    today = date.today().strftime("%Y-%m-%d")

    # Get the current currency from request state
    prefs = getattr(getattr(request, "state", None), "prefs", None)
    if prefs is not None and prefs.currency:
        currency = prefs.currency
    else:
        from src.config import get_settings
        currency = get_settings().default_currency or "usd"

    rate = fx_rate(currency) or 1.0

    return templates.TemplateResponse(
        request,
        "_purchase_modal.html",
        {
            "stack_id": stack_id,
            # None, not "": the template's currency filter formats a number or nothing.
            "purchase_price": stack.purchase_price * rate if stack.purchase_price else None,
            "acquisition_date": stack.added_at.strftime("%Y-%m-%d") if stack.added_at else today,
            "version": stack.version,
            "currency": currency.upper()
        }
    )


@router.post("/collection/stack/{stack_id}/purchase", response_class=HTMLResponse)
async def update_purchase_info(
    request: Request,
    stack_id: int,
    purchase_price: float = Form(None),
    acquisition_date: str = Form(None),
    currency: str = Form("usd"),
    version: str = Form(""),
    session: AsyncSession = Depends(get_session),
) -> HTMLResponse:
    """Update the purchase price and acquisition date for a stack."""
    _guard_writable()
    stack = await session.get(CollectionCard, stack_id)
    if stack is None:
        raise HTTPException(status_code=404, detail=_STACK_NOT_FOUND)
    if stack.version!= _expected(version):
        raise HTTPException(status_code=409, detail="Conflicting request")

    # Convert the purchase price from localized currency back to USD
    converted_price = purchase_price
    if purchase_price is not None:
        rate = fx_rate(currency.lower()) or 1.0
        converted_price = purchase_price / (rate if rate else 1.0)

    # Update the stack with new purchase information
    stack.purchase_price = converted_price

    # Handle acquisition date - only update if provided
    if acquisition_date and acquisition_date.strip():
        from datetime import datetime
        stack.added_at = datetime.strptime(acquisition_date, "%Y-%m-%d")

    await session.commit()

    return await _collection_partial(request, session, stack.scryfall_id)


@router.get("/grades/{filename}")
async def grade_photo(filename: str) -> FileResponse:
    path = safe_photo_path(filename)
    if path is None:
        raise HTTPException(status_code=404, detail="Photo not found.")
    return FileResponse(path)


def _uuids(values: list[str]) -> list[uuid.UUID]:
    out = []
    for value in values:
        try:
            out.append(uuid.UUID(value))
        except ValueError:
            continue  # not an id we could have rendered; ignore it
    return out


async def _combine_modal(
    request: Request, session: AsyncSession, *, stack_ids: list[int],
    scryfall_ids: list[str], whole_card: bool, problem: str = "",
) -> HTMLResponse:
    """Render the combine dialog for a selection, with ``problem`` shown above the form."""
    context: dict = {"choice": None, "problem": problem, "finishes": FINISHES,
                     "whole_card": whole_card}
    try:
        choice = await combine_choice(session, stack_ids=stack_ids,
                                      scryfall_ids=_uuids(scryfall_ids), whole_card=whole_card)
    except CombineError as exc:
        context["problem"] = problem or str(exc)
    else:
        context["choice"] = choice
        context["printing_finishes"] = {p.scryfall_id: finishes_of(p) for p in choice.printings}
    return templates.TemplateResponse(request, "_combine_modal.html", context)


@router.post("/collection/combine/preview", response_class=HTMLResponse)
async def combine_preview(
    request: Request,
    scryfall_ids: list[str] = Form(default=[]),
    stack_ids: list[int] = Form(default=[]),
    session: AsyncSession = Depends(get_session),
) -> HTMLResponse:
    """The combine dialog for the cards ticked in the results grid. Changes nothing."""
    _guard_writable()
    # The "Oracles" view shows one tile per card, so a ticked tile stands for all its printings.
    whole_card = request.cookies.get("scryme_combined_by") == "combined_oracle"
    return await _combine_modal(request, session, stack_ids=stack_ids,
                                scryfall_ids=scryfall_ids, whole_card=whole_card)


def _count(form, name: str) -> int:
    """A copy count from the dialog. Blank is zero; anything else that is not a whole number is
    refused rather than guessed at."""
    raw = str(form.get(name) or "").strip()
    if not raw:
        return 0
    if not raw.isdigit():
        raise CombineError("Copy counts must be whole numbers, zero or more.")
    return int(raw)


@router.post("/collection/combine", response_class=HTMLResponse)
async def combine(
    request: Request, session: AsyncSession = Depends(get_session)
) -> Response:
    """Re-file the chosen copies under one printing (see ``src.combine``)."""
    _guard_writable()
    form = await request.form()
    shown = [int(v) for v in form.getlist("stack_id") if str(v).isdigit()]
    again = {"stack_ids": shown, "scryfall_ids": [],
             "whole_card": form.get("whole_card") == "1"}
    try:
        moves = [
            StackMove(stack_id=sid,
                      counts={f: _count(form, f"{f}_{sid}") for f in FINISHES},
                      version=_expected(str(form.get(f"version_{sid}") or "")))
            for sid in shown
        ]
        target = _uuids([str(form.get("target") or "")])
        if not target:
            raise CombineError("Choose the printing to combine into.")
        await combine_stacks(session, target[0], moves)
    except CombineError as exc:
        await session.rollback()
        return await _combine_modal(request, session, problem=str(exc), **again)
    except StaleStackError:
        await session.rollback()
        return await _combine_modal(
            request, session, **again,
            problem="These copies changed while this was open. The numbers below are current; "
                    "check them and combine again.")
    return Response(status_code=200, headers={"HX-Refresh": "true"})


@router.post("/collection/bulk")
async def bulk(
    bulk_action: str = Form(...),
    scryfall_ids: list[str] = Form(default=[]),
    stack_ids: list[int] = Form(default=[]),
    tag: str = Form(""),
    bulk_location_id: int = Form(default=None),
    bulk_deck_id: str = Form(""),
    pool_id: str = Form(""),
    quantity: int = Form(default=1),
    q: str = Form(""),
    scope: str = Form("collection"),
    sort: str = Form("name"),
    dir: str = Form("asc"),
    refresh: bool = Form(False),
    session: AsyncSession = Depends(get_session),
) -> Response:
    _guard_writable()
    ## When scryfall_ids are passed, convert these to stack ids first. The difference between a
    ## scryfall_id and a stack ID is that scryfall_id can match multiple stacks with the same
    ## scryfall_id but other different prooperties, such as finish, location, etc.
    if len(scryfall_ids) == 0 and stack_ids:
        scryfall_ids += (await stack_ids_to_scryfall_ids(session, stack_ids))
    if scryfall_ids:
        # The bar's − / + counter: its buttons read "+N to collection" and "+N Wishlist", and the
        # count was sent but ignored, so every press added exactly one (#441).
        copies = min(max(quantity, 1), 99)
        if bulk_action == "add":
            await bulk_add_to_collection(session, scryfall_ids, copies)
        elif bulk_action == "add_to_deck" and bulk_deck_id.strip().isdigit():
            # Plan the selected printings into a deck under construction, straight from the
            # results grid — the decks-only picker sends the Location id of the deck's place
            # (what locations_select selects), resolved here to the deck behind it. A missing
            # or non-deck place is a no-op.
            place = await session.get(Location, int(bulk_deck_id))
            if place is not None and place.type == "deck":
                await add_cards_to_deck(session, place.foreign_id, scryfall_ids, copies)
        elif bulk_action == "wishlist":
            for sid in scryfall_ids:
                await add_to_wishlist(session, sid, quantity=copies)
        elif bulk_action == "trade_in" and pool_id.strip().isdigit():
            await trade_pool_in(session, int(pool_id), scryfall_ids=scryfall_ids)
        if len(stack_ids) == 0:
            stack_ids += (await scryfall_ids_to_stack_ids(session, scryfall_ids))
    if stack_ids:
        if bulk_action == "tag" and tag.strip():
            await modify_stacks_tag(session, stack_ids=stack_ids, tag=tag)
        elif bulk_action == "tag-remove" and tag.strip():
            await modify_stacks_tag(session, stack_ids=stack_ids, tag=tag, remove=True)
        elif (bulk_action == "location"): # and bulk_location_id #location is nullable
            await move_stacks_location(
                session, stack_ids=stack_ids, location_id=bulk_location_id
            )
        elif bulk_action == "trade_out" and pool_id.strip().isdigit():
            await trade_pool_out(session, int(pool_id), stack_ids=stack_ids, quantity=quantity)
    if(refresh):
        return Response(status_code=200, headers={"HX-Refresh": "true"})
    params = urlencode({"q": q, "scope": scope, "sort": sort, "dir": dir})
    return RedirectResponse(url=f"/search?{params}", status_code=303)

