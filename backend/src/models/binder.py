"""First-class custom binders (#206).

Binders are a location type (like boxes and decks) that have some special rules with regards to
how cards are displayed.
"""

from __future__ import annotations

import datetime

from sqlalchemy import DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column

from src.db import Base
from src.models.concerns.location import LocationConcern


class Binder(LocationConcern, Base):
    __tablename__ = "binder"

    ## Inheritied from LocationConcern
    #id: Mapped[int] = mapped_column(Integer, primary_key=True)
    #name: Mapped[str] = mapped_column(String(256), unique=True)
    #location: ... LocationConcern @declared_attr
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    # Pocket layout as "columns x rows" (#463), one of ``binder_service.LAYOUTS``; NULL shows the
    # cards as one free-flowing grid rather than as pages.
    layout: Mapped[str | None] = mapped_column(String(8), nullable=True, default=None)
