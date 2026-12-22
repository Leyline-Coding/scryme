"""Storage locations for collection cards.

A ``Location`` is a physical or logical storage location for collection cards.
It can be a box, binder, or deck with an associated ID reference to the specific
instance of that storage type.

To access box, binder, deck attributes, be sure to eager load them!
    select(Location).where(...)
    .options(
        selectinload(Location.binder),
        selectinload(Location.box),
        selectinload(Location.deck)
    )

"""

from __future__ import annotations

import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.db import Base

if TYPE_CHECKING:
    from src.models import Binder, Box, Deck


class Location(Base):
    __tablename__ = "location"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    type: Mapped[str] = mapped_column(String(16))  # 'box', 'binder', or 'deck'
    foreign_id: Mapped[int] = mapped_column(Integer)  # ID of the corresponding box/binder/deck
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    # Relationships for easier access to related objects
    box: Mapped[Box] = relationship(
        "Box",
        primaryjoin="Location.foreign_id == Box.id and Location.type == 'box'",
        viewonly=True,
        foreign_keys=[foreign_id]
    )
    binder: Mapped[Binder] = relationship(
        "Binder",
        primaryjoin="Location.foreign_id == Binder.id and Location.type == 'binder'",
        viewonly=True,
        foreign_keys=[foreign_id]
    )
    deck: Mapped[Deck] = relationship(
        "Deck",
        primaryjoin="Location.foreign_id == Deck.id and Location.type == 'deck'",
        viewonly=True,
        foreign_keys=[foreign_id]
    )

    @property
    def label(self) -> str:
        # Determine the label based on type and foreign_id
        location_object = self.get_location_object()
        if location_object is None:
            return ''
        else:
            return location_object.name

    @property
    def icon_class(self) -> str:
        """CSS classes for the icon of the box, binder or deck this row points at (#462)."""
        from src.location_icons import icon_class

        location_object = self.get_location_object()
        return icon_class(self.type, location_object.icon if location_object else None)

    def get_location_object(self) -> Box | Binder | Deck | None:
        if self.type == 'box' and self.box:
            return self.box
        elif self.type == 'binder' and self.binder:
            return self.binder
        elif self.type == 'deck' and self.deck:
            return self.deck
        else:
            return None
