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
