""" This concern governs general downstream polymorphic location behaviour of all foreign
references. For example, all valid locations types must have a name.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import (
    Integer,
    String,
)
from sqlalchemy.orm import Mapped, declared_attr, mapped_column, relationship

if TYPE_CHECKING:
    from src.models import Location

class LocationConcern:
    """ Defines common functionality inherited by all location polymorphic classes """

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(256))
    # A key from ``location_icons.ICONS`` (#462); NULL wears the kind's default icon.
    icon: Mapped[str | None] = mapped_column(String(48), nullable=True, default=None)

    @property
    def icon_class(self) -> str:
        """CSS classes for this place's icon: its own choice, else its kind's default."""
        from src.location_icons import icon_class

        return icon_class(self.__tablename__, self.icon)  # type: ignore[attr-defined]

    @declared_attr
    def location(cls) -> Mapped[Location]:
        return relationship(
            "Location",
            primaryjoin=(
                f"and_("
                f"{cls.__name__}.id == foreign(Location.foreign_id), " # type: ignore
                f"Location.type == '{cls.__tablename__}'" # type: ignore
                f")"
            ),
            uselist=False,
            viewonly=True,
        )
