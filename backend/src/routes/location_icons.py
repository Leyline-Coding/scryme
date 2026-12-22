"""Choosing the icon a box, binder or deck wears (#462).

``GET`` returns the picker as a modal; ``POST`` stores the chosen key and refreshes the page, since
the icon shows in several places on it. Only keys from ``location_icons.ICONS`` are accepted.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from src.db import get_session
from src.location_icons import DEFAULTS, normalize, picker_groups
from src.locations import LOCATION_TYPES
from src.templating import templates

router = APIRouter(tags=["locations"])


async def _place(session: AsyncSession, kind: str, place_id: int):
    model = LOCATION_TYPES.get(kind)
    place = await session.get(model, place_id) if model else None
    if place is None:
        raise HTTPException(status_code=404, detail="No such box, binder or deck.")
    return place


@router.get("/locations/{kind}/{place_id}/icon", response_class=HTMLResponse)
async def icon_picker(
    request: Request, kind: str, place_id: int, session: AsyncSession = Depends(get_session)
) -> HTMLResponse:
    place = await _place(session, kind, place_id)
    return templates.TemplateResponse(
        request, "_location_icon_modal.html",
        {"kind": kind, "place": place, "groups": picker_groups(), "default_class": DEFAULTS[kind]},
    )


@router.post("/locations/{kind}/{place_id}/icon")
async def set_icon(
    kind: str, place_id: int, icon: str = Form(""),
    session: AsyncSession = Depends(get_session),
) -> Response:
    """Store the icon; an empty or unknown key puts the kind's default back."""
    place = await _place(session, kind, place_id)
    place.icon = normalize(icon)
    await session.commit()
    return Response(status_code=204, headers={"HX-Refresh": "true"})
