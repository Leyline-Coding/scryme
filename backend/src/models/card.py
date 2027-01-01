"""The `cards` table: one row per Scryfall printing (from the Default Cards bulk file).

Frequently-searched attributes get dedicated, indexed columns; the complete Scryfall
card object is retained in `raw` (JSONB) so the search engine and UI can reach any
field without a schema migration.
"""

from __future__ import annotations

import datetime
import re
import uuid
from collections import Counter

from sqlalchemy import Date, Float, Index, String, Text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.db import Base
from src.scryfall.mapping import image_url as cdn_image_url

COLORED_MANA_TYPES = {"W", "U", "B", "R", "G"}
MANA_TYPES = ["W", "U", "B", "R", "G", "C"]
class Card(Base):
    __tablename__ = "cards"

    # Scryfall's per-printing UUID is the natural primary key.
    scryfall_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    oracle_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)

    name: Mapped[str] = mapped_column(String(512), index=True)
    set_code: Mapped[str] = mapped_column(String(16), index=True)
    set_name: Mapped[str | None] = mapped_column(String(256))
    collector_number: Mapped[str] = mapped_column(String(32))
    rarity: Mapped[str | None] = mapped_column(String(32), index=True)

    mana_cost: Mapped[str | None] = mapped_column(String(128))
    cmc: Mapped[float | None] = mapped_column(Float, index=True)
    type_line: Mapped[str | None] = mapped_column(String(256))
    oracle_text: Mapped[str | None] = mapped_column(Text)
    power: Mapped[str | None] = mapped_column(String(16))
    toughness: Mapped[str | None] = mapped_column(String(16))
    loyalty: Mapped[str | None] = mapped_column(String(16))

    colors: Mapped[list[str] | None] = mapped_column(ARRAY(String(2)))
    color_identity: Mapped[list[str] | None] = mapped_column(ARRAY(String(2)))
    keywords: Mapped[list[str] | None] = mapped_column(ARRAY(String(64)))

    lang: Mapped[str] = mapped_column(String(8), default="en", index=True)
    layout: Mapped[str | None] = mapped_column(String(32))
    released_at: Mapped[datetime.date | None] = mapped_column(Date, index=True)

    legalities: Mapped[dict | None] = mapped_column(JSONB)
    prices: Mapped[dict | None] = mapped_column(JSONB)  # Scryfall: usd (TCGplayer), eur, tix

    # Prices from other marketplaces, keyed by source (#231): e.g.
    # {"cardkingdom": {"usd": "1.23", "usd_foil": "4.56"}, "manapool": {...}}. Populated by the
    # market-price sync (MTGJSON for Card Kingdom, ManaPool API for ManaPool); NULL until synced.
    market_prices: Mapped[dict | None] = mapped_column(JSONB)
    # MTGJSON printing UUID, used to join this printing to MTGJSON's Card Kingdom prices.
    mtgjson_id: Mapped[str | None] = mapped_column(String(64))

    # Local image cache bookkeeping: 'pending' | 'cached' | 'missing' | 'none'.
    image_status: Mapped[str] = mapped_column(String(16), default="pending")

    # Full Scryfall card object for everything not promoted to a column above.
    raw: Mapped[dict] = mapped_column(JSONB)

    __table_args__ = (
        Index("ix_cards_set_collector", "set_code", "collector_number"),
        # GIN indexes (created in migration) accelerate array containment + JSONB lookups.
        Index("ix_cards_colors_gin", "colors", postgresql_using="gin"),
        Index("ix_cards_color_identity_gin", "color_identity", postgresql_using="gin"),
        Index("ix_cards_keywords_gin", "keywords", postgresql_using="gin"),
        Index("ix_cards_raw_gin", "raw", postgresql_using="gin"),
    )


    def can_rotate(self) -> bool:
        """ determine if a card should have visual rotation controls.
        Sideways-read cards get a rotate button. Battles are stored with layout "transform" (so they
        also get the flip button — front battle ⇄ back permanent), so detect them by type line;
        planes use the "planar" layout; aftermath is a keyword.
        """
        return bool(
            self.layout
            and (
                "planar" in self.layout
                or "split" in self.layout
                or self.rotate_cw()
            )
        )


    def rotate_cw(self) -> bool:
        """ Battles read by turning the card clockwise; planes/aftermath turn counter-clockwise
        (#11).
        """
        keywords = [k.lower() for k in (self.keywords or [])]
        return (
            "battle" in (self.type_line or "").lower()
            or "aftermath" in keywords
        )


    def front_face_image(self, cache=None, size: str = "normal") -> str | None:
        """Return front-face image URL."""
        sid = str(self.scryfall_id)
        # If a cache is provided and the image is cached in it, use that path
        if size == "normal":
            if cache is not None and cache.is_cached(sid):
                return cache.url_path(sid)
            # When no explicit cache is passed (as in templates), check if the default cache has it
            # Import ImageCache locally to avoid circular imports
            try:
                from src.scryfall.images import ImageCache
                default_cache = ImageCache()
                if default_cache.is_cached(sid):
                    return default_cache.url_path(sid)
            except Exception:
                pass  # If we can't access cache, fall back to CDN

        # If we don't have a cached image, and this is the first time accessing it,
        # trigger background download of the image
        return cdn_image_url(self.raw, size) or cdn_image_url(self.raw) or ""


    def back_face_image(self) -> str | None:
        """Return back-face image URL for a double-faced card (both faces must have their own
        image)."""
        faces = self.raw.get("card_faces") or []
        uris = [f.get("image_uris") or {} for f in faces]
        if len(uris) < 2:
            return None
        front = uris[0].get("normal") or uris[0].get("large") or uris[0].get("small")
        back = uris[1].get("normal") or uris[1].get("large") or uris[1].get("small")
        return back if front and back else None


    def is_legendary_creature(self) -> bool:
        """Check if this card is a legendary creature."""
        if not self.type_line:
            return False
        type_line = self.type_line.lower()
        return "legendary" in type_line and "creature" in type_line


    def simple_price(self, finish="normal") -> float | None:
        if(self.prices and finish=="foil" and self.prices.get('usd_foil')):
            return float(self.prices['usd_foil'])
        elif(self.prices and self.prices.get('usd')):
            return float(self.prices['usd'])
        else:
            return None


    def parse_mana_sources(self, include_mana_generated_by_spells=False) -> list[dict[str,int]]:
        """ From Oracle text, attempt to identify any mana production.
        Returns a list of potential mana production outcomes, and each
        outcome lists the mana produced for each color.

        This is more sophisticated source over self.raw.produced_mana,
        since produced_mana does not track quantity or outcome options.
        """
        if(not self.oracle_text):
            return []


        NUMBER_WORDS = {
            "one": 1,
            "two": 2,
            "three": 3,
            "four": 4,
            "five": 5,
            "six": 6,
            "seven": 7,
            "eight": 8,
            "nine": 9,
            "ten": 10,
        }

        # Matches a full "{T}: Add ..." clause:
        #   Group 1: Symbol choices, e.g. "{G}{W}", "{R}, {G} or {B}"
        #   Group 2: Amount word/digit for any color, e.g. "two" or "2"
        CLAUSE_RE = re.compile(
            r"\{T\}:\s*Add\s+"
            r"(?:"
            r"((?:\{[RBWGUC]\})+(?:(?:,\s*(?:or\s+)?|\s+or\s+)(?:\{[RBWGUC]\})+)*)"
            r"|([a-zA-Z0-9]+)\s+mana\s+of\s+any\s+(?:one\s+)?color(?:s|\s+combination)?"
            r")",
            re.IGNORECASE,
        )

        # Splits a symbol choice list on "," or "or". Whitespace is deliberately not absorbed
        # into the separators: SYMBOL_RE below pulls the {X} tokens out of each option either
        # way, and `\s*` runs on both sides of the alternation are what let the engine re-scan
        # whitespace runs super-linearly.
        OPTION_SPLIT_RE = re.compile(r",|\bor\b", re.IGNORECASE)
        SYMBOL_RE = re.compile(r"\{([RBWGUC])\}")


        def parse_number(token: str) -> int:
            low = token.lower()
            if low in NUMBER_WORDS:
                return NUMBER_WORDS[low]
            if low.isdigit():
                return int(low)
            return 1  # Fallback (e.g., if 'X' appears)

        seen = set()
        results: list[dict[str, int]] = []

        for symbols_clause, any_color_qty in CLAUSE_RE.findall(self.oracle_text):
            if any_color_qty:
                mana_dict = {"M": parse_number(any_color_qty)}
                key = tuple(mana_dict.items())
                if key not in seen:
                    seen.add(key)
                    results.append(mana_dict)
            else:
                for option in OPTION_SPLIT_RE.split(symbols_clause):
                    symbols = SYMBOL_RE.findall(option)
                    if symbols:
                        counts = dict(sorted(Counter(symbols).items()))
                        key = tuple(counts.items())
                        if key not in seen:
                            seen.add(key)
                            results.append(counts)

        if(include_mana_generated_by_spells and self.type_line and
           ('Instant' in self.type_line or 'Sorcery' in self.type_line)):

            # 1. Capture each contiguous block of mana symbols after "Add"
            blocks = re.findall(r"Add\s+((?:\{[WUBRGC]\})+)", self.oracle_text)

            # 2. Count symbols inside each block independently
            results += [dict(Counter(re.findall(r"\{([WUBRGC])\}", block))) for block in blocks]

        # Also check self.raw.produced_mana as a fallback
        if("produced_mana" in self.raw.keys()):
            max_counts: dict[str, int] = {}
            for item in results + [{item: 1} for item in self.raw["produced_mana"]]:
              for key, value in item.items():
                if value > max_counts.get(key, 0):
                  max_counts[key] = value
            results = [{k: v} for k, v in max_counts.items()]

        return results


    def get_mana_sources(self) -> dict:
        results = self.parse_mana_sources()
        if not results:
            return {}

        return {mana_type: max(
            (
                option.get(mana_type, 0) + (option.get("M", 0)
                    if mana_type in COLORED_MANA_TYPES else 0)
                for option in results
            ),
            default=0,
        ) for mana_type in MANA_TYPES}


    def get_combined_mana_sources(self) -> dict:
        results = self.parse_mana_sources()
        if not results:
            return {}

        # 1. Find the max obtainable amount for each individual color
        max_per_color = {
            c: max(
                (opt.get(c, 0) + opt.get("M", 0) for opt in results),
                default=0,
            )
            for c in COLORED_MANA_TYPES
        }
        # Keep only colors that can actually be produced (> 0)
        active = {c: amt for c, amt in max_per_color.items() if amt > 0}

        if not active:
            # Fallback if only colorless {'C': n} is produced
            max_c = max((opt.get("C", 0) for opt in results), default=0)
            return {"C": max_c} if max_c else {}

        # 2. If only 1 color is producible, return {color: amount}
        if len(active) == 1:
            color, amt = next(iter(active.items()))
            return {color: amt}

        # 3. Multiple colors producible: shared baseline becomes 'M'
        shared_m = min(active.values())
        output: dict[str, int] = {"M": shared_m}

        # 4. Add any remaining surplus above the shared 'M' baseline
        for color, amt in sorted(active.items()):
            surplus = amt - shared_m
            if surplus > 0:
                output[color] = surplus

        return output


    def parse_mana_cost(self) -> dict[str,int]:
        """
          Parses Scryfall mana cost and returns the
          combined mana value (CMC) and a breakdown by symbol.
          """
        if(not self.mana_cost):
            return {}

        counts = {}
        symbols = re.findall(r"\{([^}]+)\}", self.mana_cost)

        for sym in symbols:
            if sym.isdigit():
                counts["C"] = counts.get("C", 0) + int(sym)
            else:
                if sym=='X':
                    continue #X costs are ignored
                # Split on '/' so '{G/U}' becomes ['G', 'U']
                for part in sym.split("/"):
                    if part.isdigit():
                        # Handles twobrid mana like {2/W}
                        counts["C"] = counts.get("C", 0) + int(part)
                    else:
                        counts[part] = counts.get(part, 0) + 1
        return counts


    @classmethod
    def get_representative_printing(cls, cards: list[Card]) -> Card | None:
        """ Standardized way of picking, amongst Cards with the same
        scryfall_id, the card that most "represents" that oracle

        What is oracle "representation"? In this developper's humble opinion,
        to keep "special" cards actually special, an oracle "representation"
        should be the most plain, common printing of this card possible:
        skip foils, full arts, promos, limited releases etc.

        """
        assert len({c.scryfall_id for c in cards}) <= 1

        if len(cards) == 0:
            return None
        #TODO
        return [cards][0]
