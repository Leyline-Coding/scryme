"""Custom binders (#206): a binder's card view + create/rename/delete + card-page add/remove.

The binder *index* lives on the collection page's Binders tab (/collection/binders); the
legacy import-``binder_name`` browse (``/binders/cards``) is kept for cards imported with a binder
column.
"""

from __future__ import annotations

import html
from dataclasses import dataclass

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from src.binder_service import (
    LAYOUTS,
    create_binder,
    delete_binder,
    get_all_binder_cards,
    layout_size,
    rename_binder,
    reorder_binder,
    set_binder_layout,
)
from src.collection_edit import _STACK_NOT_FOUND, move_stack_location
from src.config import get_settings
from src.db import get_session
from src.models import Binder, Card
from src.routes._safe import local_redirect
from src.scryfall.images import ImageCache
from src.share import BINDER, just_minted_token, links_for, revoke_links_for
from src.templating import templates

router = APIRouter(tags=["binders"])

_BINDER_NOT_FOUND = "Binder not found."
_BINDERS_URL = "/collection/binders"
_cache = ImageCache()

NONE_SENTINEL = "__none__"


def _guard_writable() -> None:
    if get_settings().read_only:
        raise HTTPException(status_code=403, detail="This instance is read-only.")


def _back(request: Request, binder: Binder):
    if request.headers.get("X-Refresh-Page"):
        return Response(status_code=200, headers={"HX-Refresh": "true"})
    if(binder):
        return {"id": binder.id, "name": binder.name, "location_id":  binder.location.id}
    else:
        return {}


@dataclass
class CardView:
    card: Card
    quantity: int
    image: str


# --- custom binders (#206) ----------------------------------------------------------------------

@router.get("/binders")
async def binders_home() -> RedirectResponse:
    # The binder index lives on the collection Binders tab.
    return RedirectResponse(url=_BINDERS_URL, status_code=307)


@router.get("/binders/view/{binder_id}", response_class=HTMLResponse)
async def binder_view(
    request: Request, binder_id: int, session: AsyncSession = Depends(get_session),
    shared: str = "",
) -> HTMLResponse:
    """``shared`` is a token just minted for this binder, shown once so it can be copied (#80)."""
    binder = await session.get(Binder, binder_id)
    if binder is None:
        raise HTTPException(status_code=404, detail=_BINDER_NOT_FOUND)
    cards = await get_all_binder_cards(session, binder_id)
    size = layout_size(binder.layout)
    return templates.TemplateResponse(
        request, "binder_view.html",
        {"binder": binder,
         "cards": cards,
         "layouts": LAYOUTS,
         "columns": size[0] if size else 0,
         "per_page": size[0] * size[1] if size else 0,
         "read_only": get_settings().read_only,
         "share_kind": BINDER, "share_target": binder.id,
         "share_links": await links_for(session, BINDER, binder.id),
         "share_new": await just_minted_token(session, BINDER, binder.id, shared)},
    )


@router.put("/binders")
async def new_binder(
    request: Request,
    name: str = Form(""),
    session: AsyncSession = Depends(get_session)
):
    _guard_writable()
    binder = await create_binder(session, name)
    if binder is None:
        raise HTTPException(status_code=404, detail=_BINDER_NOT_FOUND)
    await session.refresh(binder, ["location"])
    return _back(request, binder)


@router.post("/binders/{binder_id}/rename")
async def rename_binder_route(
    request: Request,
    binder_id: int,
    name: str = Form(""),
    session: AsyncSession = Depends(get_session)
) -> HTMLResponse:
    _guard_writable()
    binder = await session.get(Binder, binder_id)
    if binder is None:
        raise HTTPException(status_code=404, detail=_BINDER_NOT_FOUND)
    new_binder_name = await rename_binder(session, binder, name)
    # htmx swaps this into the heading with innerHTML, so it is an HTML fragment: escape it.
    return HTMLResponse(html.escape(new_binder_name))


@router.delete("/binders/{binder_id}")
async def delete_binder_route(
    request: Request,
    binder_id: int,
    session: AsyncSession = Depends(get_session)
):
    _guard_writable()
    binder = await session.get(Binder, binder_id)
    if binder is None:
        raise HTTPException(status_code=404, detail=_BINDER_NOT_FOUND)
    # Withdraw any share links first: a link outliving its binder would 404, which reads as a
    # broken app rather than as "that isn't shared any more" (#80).
    # Deprecated: this looks like a model concern, not a route concern,
    # to enforce cohesive behaviour on delete
    await revoke_links_for(session, BINDER, binder_id)
    await session.refresh(binder, ["location"])
    binder = await delete_binder(session, binder)
    return _back(request, binder)


@router.post("/binders/{binder_id}/reorder")
async def reorder_binder_route(
    binder_id: int,
    stack_id: list[int] = Form(default_factory=list),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Store the order the binder page was dragged into (#463): ``stack_id`` once per stack."""
    _guard_writable()
    if await session.get(Binder, binder_id) is None:
        raise HTTPException(status_code=404, detail=_BINDER_NOT_FOUND)
    return {"order": await reorder_binder(session, binder_id, stack_id)}


@router.post("/binders/{binder_id}/layout")
async def binder_layout_route(
    binder_id: int,
    layout: str = Form(""),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    """Choose the binder's pocket layout (#463); anything unknown means "no pages"."""
    _guard_writable()
    binder = await session.get(Binder, binder_id)
    if binder is None:
        raise HTTPException(status_code=404, detail=_BINDER_NOT_FOUND)
    await set_binder_layout(session, binder, layout)
    return local_redirect(f"/binders/view/{binder_id}")


@router.post("/binders/{binder_id}/stack/{stack_id}/locate")
async def locate_binder_stack(
    binder_id: int,
    stack_id: int,
    location_id: int = Form(None),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    _guard_writable()
    sid = await move_stack_location(session, stack_id=stack_id, location_id=location_id)
    if(not sid):
        raise HTTPException(status_code=404, detail=_STACK_NOT_FOUND)
    return local_redirect(f"/binders/view/{binder_id}")

