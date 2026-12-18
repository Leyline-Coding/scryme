"""ManaBox CSV importer.

ManaBox exports include a ``Scryfall ID`` column (the most reliable match key) alongside set
code + collector number. Header:

    Binder Name,Binder Type,Name,Set code,Set name,Collector number,Foil,Rarity,Quantity,
    ManaBox ID,Scryfall ID,Purchase price,Misprint,Altered,Condition,Language,
    Purchase price currency,Added
"""

from __future__ import annotations

import csv
import io
from datetime import datetime
from typing import ClassVar

from src.fx import rate  #fx_history_points, rate_on
from src.importers.base import ImportRow, register


def _to_int(value: str | None, default: int = 1) -> int:
    try:
        return int(value) if value else default
    except ValueError:
        return default


def _to_float(value: str | None) -> float | None:
    try:
        return float(value) if value else None
    except ValueError:
        return None

def _to_datetime(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None

def _finish(value: str | None) -> str:
    v = (value or "normal").strip().lower()
    return v if v in ("normal", "foil", "etched") else "normal"


def _clean(raw: dict, key: str, default: str | None = None) -> str | None:
    """Trimmed cell value, or ``default`` when blank/missing."""
    return (raw.get(key) or "").strip() or default


def _convert_purchase_price_to_usd(
    purchase_price: str | None,
    purchase_price_currency: str | None = None,
    added_at: datetime | None = None
) -> float | None:
    """Convert purchase price from its original currency to USD using FX rates."""
    if purchase_price is None:
        return None
    if purchase_price_currency is None:
        return _to_float(purchase_price)

    # Convert currency to lowercase for consistency
    currency_code = purchase_price_currency.strip().lower()

    # If the currency is already USD or 0, no conversion needed
    if currency_code == "usd" or purchase_price=='0.00':
        return _to_float(purchase_price)

    # Get FX rate from the FX module for conversion to USD
    try:
        # Attempt to get historical FX rate based on the date when card was added
        fx_rate = None

        # 1. Get all historical FX points for currency_code
        # 2. Find the rate on the date when the card was added
        # 3. Fall back to current rate if historical rate is not available or fails

        #TODO: Get fx_history_points needs a DB session injected in here...
        #if added_at is not None:
        #    points = await fx_history_points(session, currency_code)
        #    historical_rate = rate_on(points, added_at.date(), 0.0)
        #    if historical_rate > 0:
        #        fx_rate = historical_rate


        # Use current FX rate as fallback
        if fx_rate is None:
            fx_rate = rate(currency_code)

        if fx_rate is not None and fx_rate > 0:
            # To convert from currency_code to USD: price_in_currency / fx_rate
            return round(_to_float(purchase_price) / fx_rate, 2)
        else:
            # If we don't have a valid FX rate, return the original value (as fallback)
            return _to_float(purchase_price)
    except Exception:
        # If there's any error in conversion, return the original value (most conservative approach)
        return _to_float(purchase_price)


@register
class ManaBoxImporter:
    format_name: ClassVar[str] = "manabox"

    @classmethod
    def detect(cls, text: str) -> bool:
        header = text.lstrip().splitlines()[0] if text.strip() else ""
        return "Scryfall ID" in header and "ManaBox ID" in header

    @classmethod
    def parse(cls, text: str) -> list[ImportRow]:
        reader = csv.DictReader(io.StringIO(text))
        rows: list[ImportRow] = []
        for raw in reader:
            name = _clean(raw, "Name")
            if not name:
                continue
            set_code = _clean(raw, "Set code")

            added_at = _to_datetime(raw.get("Added"))


            # Handle purchase price currency conversion
            purchase_price = _convert_purchase_price_to_usd(
                purchase_price = raw.get("Purchase price"),
                purchase_price_currency = raw.get("Purchase price currency"),
                added_at = added_at,
            )

            rows.append(
                ImportRow(
                    name=name,
                    quantity=_to_int(raw.get("Quantity")),
                    set_code=set_code.lower() if set_code else None,
                    collector_number=_clean(raw, "Collector number"),
                    scryfall_id=_clean(raw, "Scryfall ID"),
                    finish=_finish(raw.get("Foil")),
                    condition=_clean(raw, "Condition"),
                    language=_clean(raw, "Language", "en") or "en",
                    purchase_price=purchase_price,
                    source_location_name=_clean(raw, "Binder Name"),
                    location=None,
                    added_at=(added_at if added_at else datetime.now()).isoformat(),
                )
            )
        return rows
