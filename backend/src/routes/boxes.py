
from __future__ import annotations

import html

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from src.box_service import (
    create_box,
    delete_box,
    rename_box,
)
from src.config import get_settings
from src.db import get_session
from src.models import Box

router = APIRouter(tags=["boxes"])

_BOX_NOT_FOUND = "Box not found."

def _guard_writable() -> None:
    if get_settings().read_only:
        raise HTTPException(status_code=403, detail="This instance is read-only.")


def _back(request: Request, box: Box):
    if request.headers.get("X-Refresh-Page"):
        return Response(status_code=200, headers={"HX-Refresh": "true"})
    if(box):
        return {"id": box.id, "name": box.name, "location_id": box.location.id}
    else:
        return {}


@router.put("/boxes")
async def new_box_route(
    request: Request,
    name: str = Form(""),
    session: AsyncSession = Depends(get_session)
):
    _guard_writable()
    box = await create_box(session, name)
    if box is None:
        raise HTTPException(status_code=404, detail=_BOX_NOT_FOUND)
    await session.refresh(box, ["location"])
    return _back(request, box)


@router.post("/boxes/{box_id}/rename")
async def rename_box_route(
    box_id: int, name: str = Form(""), session: AsyncSession = Depends(get_session)
) -> HTMLResponse:
    _guard_writable()
    box = await session.get(Box, box_id)
    if box is None:
        raise HTTPException(status_code=404, detail=_BOX_NOT_FOUND)
    new_box_name = await rename_box(session, box, name)
    # htmx swaps this into the row with innerHTML, so it is an HTML fragment: escape it.
    return HTMLResponse(html.escape(new_box_name))


@router.delete("/boxes/{box_id}")
async def delete_box_route(
    request: Request,
    box_id: int,
    session: AsyncSession = Depends(get_session)
):
    _guard_writable()
    box = await session.get(Box, box_id)
    if box is None:
        raise HTTPException(status_code=404, detail=_BOX_NOT_FOUND)
    await session.refresh(box, ["location"])
    await delete_box(session, box_id)
    return _back(request, box)


