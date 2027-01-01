"""Price history page: collection value over time and biggest movers."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import get_settings
from src.currency import get_currency
from src.db import get_session
from src.fx import rate
from src.price_watch import list_targets
from src.prices import (
    DEFAULT_MOVERS_RANGE,
    MOVERS_RANGES,
    collection_pl,
    movers_in_range,
    movers_range_days,
    value_series,
)
from src.templating import templates

router = APIRouter(tags=["prices"])


@router.get("/prices", response_class=HTMLResponse)
async def prices(
    request: Request,
    movers_range: str = Query(DEFAULT_MOVERS_RANGE, alias="range"),
    session: AsyncSession = Depends(get_session),
) -> HTMLResponse:
    # Unknown range labels fall back to the default so the active pill and the comparison agree.
    known = {name for name, _ in MOVERS_RANGES}
    label = movers_range if movers_range in known else DEFAULT_MOVERS_RANGE
    series = await value_series(session)
    return templates.TemplateResponse(
        request,
        "prices.html",
        {
            "series": series,
            "movers": await movers_in_range(session, movers_range_days(label), range_label=label),
            "movers_ranges": MOVERS_RANGES,
            "movers_range": label,
            "pl": await collection_pl(session),
            "targets": await list_targets(session),
            "read_only": get_settings().read_only,
            "fx_rate": rate(get_currency(request)) or 1.0
        },
    )
