"""Deck parsing, card resolution, and ownership coverage.

`parse_decklist` reads a plain decklist (``4 Lightning Bolt``, optional ``(SET) NUM`` suffix,
``Sideboard`` marker / ``SB:`` prefix). `create_deck` resolves each line to a representative
printing + oracle id. `deck_coverage` compares the deck against the owned collection by oracle id
(any printing you own counts) to answer "what am I missing".
"""

from __future__ import annotations

import copy
import datetime
import re
import uuid
from dataclasses import dataclass, field

from sqlalchemy import func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from src.collection_edit import move_qty_from_existing_stack, move_stack_location
from src.currency import unit_price
from src.models import Card, CollectionCard, Deck, DeckCard, DeckVersion, Location
from src.pricing import resolve_prices
from src.printings import star_finish_overrides
from src.stats import Bar, _bars, _color_bucket, _primary_type

# These patterns are written so each has exactly one way to match, which is what keeps them
# linear: no `$` anchor (in Python `$` also matches *before* a trailing newline, so a `\s*$` tail
# has two valid end positions and backtracks over trailing whitespace — `\Z` is unambiguous), and
# no two adjacent constructs that accept the same character. Trailing whitespace is removed with
# rstrip() in code rather than absorbed by the pattern.
#
# A decklist line: an optional count, an optional "x" marker, then the name. `\s+` is followed by
# `\S` so the whitespace run has a single end point; "2x Bolt" and "2 Bolt" are both accepted,
# "2 x Bolt" is not (no exporter emits it).
_LINE = re.compile(r"^\s*(\d+)[xX]?\s+(\S.*)")
# A trailing "(SET) 123" / "(SET)" printing hint — captured so the exact printing is honoured.
# `name` is already rstripped, so the pattern needs no trailing whitespace of its own. Collector
# numbers are not only alphanumeric: Scryfall's carry ★ (Warhammer 40,000 Surge Foils, older
# core-set foils), † and Φ, and without those here the whole "(40K) 249★" stays in the name and
# the card goes unmatched.
_SET_SUFFIX = re.compile(r"\(([A-Za-z0-9]{2,6})\)\s*([A-Za-z0-9★†Φ_-]*)\Z")
# Export finish markers -> the finish they mean.
_FINISH_MARKERS = {"f": "foil", "foil": "foil", "e": "etched", "etched": "etched"}


@dataclass
class ParsedLine:
    quantity: int
    name: str
    board: str  # main | side
    # Printing hints from the line, when the export carried them (#import fidelity):
    set_code: str = ""
    collector_number: str = ""
    finish: str = "normal"  # normal | foil | etched


async def all_decks(session: AsyncSession) -> list[Deck]:
    return list((await session.execute(select(Deck).order_by(Deck.name))).scalars().all())


async def rename_deck(session: AsyncSession, deck: Deck, name: str = '') -> str:
    if deck and name.strip():
        deck.name = name.strip()[:128]
        await session.commit()
    return deck.name


def _peel_marker(text: str) -> tuple[str, str] | None:
    """Peel one trailing ``*F*``-style export marker off ``text``.

    Returns ``(marker_body, remainder)``, or None when ``text`` doesn't end in a marker. Done with
    string operations rather than a pattern so the scan is unambiguously linear.
    """
    if not text.endswith("*"):
        return None
    start = text.rfind("*", 0, len(text) - 1)
    if start < 0:
        return None
    return text[start + 1 : -1], text[:start].rstrip()


def _parse_deck_line(s: str, board: str) -> ParsedLine | None:
    """Parse one decklist line, keeping its printing hint and finish (or None if unparseable).

    Understands the common export shape ``2 Lightning Bolt (MH2) 122 *F*`` — the set code and
    collector number identify the exact printing, and ``*F*``/``*E*`` the finish.
    """
    sb = False
    if s.lower().startswith("sb:"):
        sb, s = True, s[3:].strip()
    m = _LINE.match(s)
    if not m:
        return None
    name = m.group(2).rstrip()
    finish = "normal"
    while (mark := _peel_marker(name)) is not None:
        body, name = mark
        finish = _FINISH_MARKERS.get(body.strip().lower(), finish)
    set_code = collector_number = ""
    hint = _SET_SUFFIX.search(name)
    if hint:
        set_code, collector_number = hint.group(1), hint.group(2)
        name = name[: hint.start()]
    name = name.strip()
    if not name:
        return None
    return ParsedLine(int(m.group(1)), name, "side" if sb else board,
                      set_code=set_code, collector_number=collector_number, finish=finish)


def parse_decklist(text: str | None) -> list[ParsedLine]:
    out: list[ParsedLine] = []
    board = "main"
    for raw in (text or "").splitlines():
        s = raw.strip()
        if not s:
            continue
        if re.search(r"^.{0,20}sideboard", s, re.IGNORECASE):
            board = "side"
            continue
        if s.startswith(("#", "//")):
            continue
        line = _parse_deck_line(s, board)
        if line:
            out.append(line)
    return out


def _merge_lines(parsed: list[ParsedLine]) -> list[ParsedLine]:
    """Combine identical lines, keeping distinct printings/finishes as separate lines.

    Two lines only merge when their card, board, printing hint *and* finish match — so a deck
    running the same card in two printings (or foil + nonfoil) keeps both.
    """
    merged: dict[tuple, ParsedLine] = {}
    order: list[tuple] = []
    for p in parsed:
        key = (p.name.lower(), p.board, p.set_code.lower(), p.collector_number, p.finish)
        if key in merged:
            merged[key].quantity += p.quantity
        else:
            merged[key] = ParsedLine(p.quantity, p.name, p.board, p.set_code,
                                     p.collector_number, p.finish)
            order.append(key)
    return [merged[k] for k in order]


async def _owned_by_oracle(session: AsyncSession) -> dict:
    rows = await session.execute(
        select(Card.oracle_id, func.sum(CollectionCard.quantity))
        .join(CollectionCard, CollectionCard.scryfall_id == Card.scryfall_id)
        .group_by(Card.oracle_id)
    )
    return {o: int(q) for o, q in rows.all() if o}


async def _swappable_by_oracle(session: AsyncSession, oracle_ids: set) -> dict:
    """Owned copies sitting outside deck locations, summed per oracle id — the substitution pool
    a deck line can draw on. One grouped query stands in for ``deck_card``'s per-line
    ``find_swappable_deck_card_in_collection_card`` (same filters, many ids at once)."""
    if not oracle_ids:
        return {}
    rows = await session.execute(
        select(Card.oracle_id, func.sum(CollectionCard.quantity))
        .join(Card, CollectionCard.scryfall_id == Card.scryfall_id)
        .outerjoin(Location, CollectionCard.location == Location.id)
        .where(
            Card.oracle_id.in_(oracle_ids),
            (Location.type != "deck") | (Location.id.is_(None)),
        )
        .group_by(Card.oracle_id)
    )
    return {o: int(q) for o, q in rows.all() if o}


def _is_playable(legalities: dict | None) -> bool:
    """True for a real, tournament-usable printing.

    Scryfall marks non-playable variants (art-series, tokens, gold-bordered World Championship /
    Collector's Edition, oversized, acorn un-cards) as ``not_legal`` in *every* format, so a
    printing counts as playable when it is legal/restricted/banned in at least one format.
    """
    return bool(legalities) and any(v != "not_legal" for v in legalities.values())


async def _resolve_names(session: AsyncSession, names: list[str], owned_sids: set) -> dict:
    """Map each lowercased name -> (oracle_id, scryfall_id).

    Prefers a printing the user owns (collection alignment), then a tournament-legal printing, then
    the newest — so a deck line never silently resolves to an art-series / oversized variant that
    Scryfall reports as illegal in every format.
    """
    wanted = {n.lower() for n in names}
    if not wanted:
        return {}
    rows = (
        await session.execute(
            select(
                Card.name, Card.oracle_id, Card.scryfall_id, Card.released_at, Card.legalities
            ).where(func.lower(Card.name).in_(wanted))
        )
    ).all()
    by_name: dict[str, list] = {}
    for name, oracle, sid, released, legalities in rows:
        by_name.setdefault(name.lower(), []).append((oracle, sid, released, legalities))

    resolved: dict[str, tuple] = {}
    for low, cands in by_name.items():
        # Owned first (nicer image/price + collection alignment), then playable, then newest.
        cands.sort(
            key=lambda c: (c[1] in owned_sids, _is_playable(c[3]), c[2] or datetime.date.min),
            reverse=True,
        )
        resolved[low] = (cands[0][0], cands[0][1])

    # Fallback: match the front face of split / double-faced cards ("Name // Other"). Prefer a
    # playable printing so we don't land on an art-series card, which is also named "Name // Name".
    for low in wanted - set(resolved):
        cands = (
            await session.execute(
                select(Card.oracle_id, Card.scryfall_id, Card.released_at, Card.legalities)
                .where(func.lower(Card.name).like(low + " //%"))
                .order_by(Card.released_at.desc().nulls_last())
            )
        ).all()
        if cands:
            best = max(cands, key=lambda c: (_is_playable(c[3]), c[2] or datetime.date.min))
            resolved[low] = (best[0], best[1])
    return resolved


async def _resolve_exact(session: AsyncSession, pairs: set[tuple[str, str]]) -> dict:
    """(lowercased set code, collector number) -> (oracle_id, scryfall_id) for exact printings.

    Lets an import honour the printing the source actually specified instead of re-picking one by
    name — the difference between a deck's real value and a base-printing approximation.
    """
    wanted = {(s.lower(), cn) for s, cn in pairs if s and cn}
    if not wanted:
        return {}
    rows = (await session.execute(
        select(Card.set_code, Card.collector_number, Card.oracle_id, Card.scryfall_id)
        .where(tuple_(func.lower(Card.set_code), Card.collector_number).in_(list(wanted)))
    )).all()
    exact: dict = {(sc.lower(), cn): (oracle, sid) for sc, cn, oracle, sid in rows}
    # Finish-specific entries, keyed (set, number, finish): a foil that is catalogued as its own
    # "<number>★" printing (Warhammer 40,000 Surge Foils) when the list gives the plain number.
    for key, (oracle, sid) in (await star_finish_overrides(session, wanted)).items():
        exact[key] = (oracle, uuid.UUID(sid))
    return exact


def _printing_for(line: ParsedLine, exact: dict, by_name: dict) -> tuple:
    """The printing a line asked for: its exact (SET) NUM if we have it, else the by-name pick."""
    if line.set_code and line.collector_number:
        pair = (line.set_code.lower(), line.collector_number)
        hit = exact.get((*pair, line.finish)) or exact.get(pair)
        if hit:
            return hit
    return by_name.get(line.name.lower(), (None, None))


async def resync_printings(session: AsyncSession, deck: Deck, decklist_text: str) -> int:
    """Correct an existing deck's printings + finishes from a freshly-fetched decklist.

    Matches each source line to a deck line by name + board (each deck line is used once) and
    updates only its printing and finish — quantities, extra lines and the deck itself are left
    alone, so a deck imported before printings were honoured can be repaired in place. Returns how
    many lines changed.
    """
    lines = _merge_lines(parse_decklist(decklist_text))
    owned_sids = set(await session.scalars(select(CollectionCard.scryfall_id)))
    resolved = await _resolve_names(session, [x.name for x in lines], owned_sids)
    exact = await _resolve_exact(session, {(x.set_code, x.collector_number) for x in lines})

    remaining: dict[tuple, list[DeckCard]] = {}
    for dc in deck.cards:
        remaining.setdefault((dc.name.lower(), dc.board), []).append(dc)

    changed = 0
    for line in lines:
        bucket = remaining.get((line.name.lower(), line.board))
        if not bucket:
            continue
        dc = bucket.pop(0)
        oracle, sid = _printing_for(line, exact, resolved)
        if sid is None:
            continue
        if dc.scryfall_id != sid or dc.finish != line.finish:
            dc.oracle_id, dc.scryfall_id, dc.finish = oracle, sid, line.finish
            changed += 1
    if changed:
        await session.commit()
    return changed


async def add_card_to_deck(session: AsyncSession, deck_id: int, card: Card,
                           quantity: int = 1) -> bool:
    """Add ``quantity`` copies of ``card`` to a deck's main board (bumps if already present).

    Used by the unified location picker (#160): filing a stack "into a deck" adds it to the
    decklist. Returns False if the deck is missing.
    """
    deck = await session.get(Deck, deck_id)
    if deck is None:
        return False
    quantity = max(1, quantity)
    # On an owned deck, a card filed in is owned too (its later edits sync to the collection, #298).
    owned = deck.ownership in ("full", "partial")
    existing = next(
        (dc for dc in deck.cards if dc.board == "main"
         and dc.name.lower() == card.name.lower()), None
    )
    if existing:
        existing.quantity += quantity
    else:
        deck.cards.append(DeckCard(
            name=card.name, quantity=quantity, board="main",
            oracle_id=card.oracle_id, scryfall_id=card.scryfall_id, owned=owned,
        ))
    await session.commit()
    return True


async def add_cards_to_deck(
    session: AsyncSession, deck_id: int, scryfall_ids: list, quantity: int = 1
) -> int:
    """Add ``quantity`` copies of each printing to a deck's planned list. Returns how many were
    added.

    Lets a card researched elsewhere — the card page's "don't own this printing yet" section, the
    search bulkbar — be planned into a deck under construction without going back to the deck page
    and searching for it by name. Unknown printings are skipped; the deck itself is left alone if
    it is missing.
    """
    deck = await session.get(Deck, deck_id)
    if deck is None:
        return 0
    added = 0
    for sid in scryfall_ids:
        try:
            card = await session.get(Card, uuid.UUID(str(sid)))
        except ValueError:
            continue
        if card is None:
            continue
        await add_card_to_deck(session, deck_id, card, quantity=quantity)
        added += 1
    return added


@dataclass
class OwnershipRow:
    name: str
    quantity: int              # summed across boards (ownership is shared)
    scryfall_id: str | None    # representative printing, or None when unmatched
    matched: bool
    finish: str = "normal"     # the finish the deck runs, so owned copies land as foil/etched


async def resolve_ownership_rows(session: AsyncSession, decklist_text: str) -> list[OwnershipRow]:
    """One row per unique card in a decklist (quantities summed across boards), each resolved to a
    representative printing — backs the import "which of these do you own?" checklist."""
    merged: dict[tuple, ParsedLine] = {}
    order: list[tuple] = []
    for p in parse_decklist(decklist_text):
        # Keep distinct printings apart so ownership lands on the printing the deck actually runs.
        key = (p.name.lower(), p.set_code.lower(), p.collector_number)
        if key in merged:
            merged[key].quantity += p.quantity
        else:
            merged[key] = ParsedLine(p.quantity, p.name, "main", p.set_code,
                                     p.collector_number, p.finish)
            order.append(key)
    lines = [merged[k] for k in order]

    owned_sids = set(await session.scalars(select(CollectionCard.scryfall_id)))
    resolved = await _resolve_names(session, [line.name for line in lines], owned_sids)
    exact = await _resolve_exact(session, {(x.set_code, x.collector_number) for x in lines})
    rows: list[OwnershipRow] = []
    for line in lines:
        _oracle, sid = _printing_for(line, exact, resolved)
        rows.append(OwnershipRow(line.name, line.quantity,
                                 str(sid) if sid else None, sid is not None, line.finish))
    return rows


async def create_deck(
    session: AsyncSession,
    name: str,
    decklist_text: str,
    source_url: str = "",
    description: str = ""
) -> Deck:
    parsed = _merge_lines(parse_decklist(decklist_text))
    owned_sids = set(await session.scalars(select(CollectionCard.scryfall_id)))
    resolved = await _resolve_names(session, [p.name for p in parsed], owned_sids)
    exact = await _resolve_exact(session, {(p.set_code, p.collector_number) for p in parsed})

    deck = Deck(name=(name or "").strip()[:256] or "Untitled deck",
                description=(description or None),
                source_url=(source_url or None))
    for p in parsed:
        oracle, sid = _printing_for(p, exact, resolved)
        deck.cards.append(
            DeckCard(name=p.name, quantity=p.quantity, board=p.board,
                     oracle_id=oracle, scryfall_id=sid, finish=p.finish)
        )
    session.add(deck)
    await session.commit()
    await session.refresh(deck)
    return deck


# Formats offered for the deck legality check (Scryfall reports ~20; this is the useful subset).
LEGALITY_FORMATS = [
    "standard", "pioneer", "modern", "legacy", "vintage",
    "commander", "pauper", "brawl", "historic", "oathbreaker",
]
# A card is allowed in a deck when legal (restricted = legal but limited to one copy).
_ALLOWED_LEGALITIES = {"legal", "restricted"}

# Languages a physical printing can be in (Scryfall codes). English is the default; the card DB is
# English-only per printing, so a deck line just records the language it's played in.
DECK_LANGUAGES = [
    ("en", "English"), ("es", "Spanish"), ("fr", "French"), ("de", "German"),
    ("it", "Italian"), ("pt", "Portuguese"), ("ja", "Japanese"), ("ko", "Korean"),
    ("ru", "Russian"), ("zhs", "Chinese (S)"), ("zht", "Chinese (T)"), ("ph", "Phyrexian"),
]
_LANGUAGE_CODES = {code for code, _ in DECK_LANGUAGES}


def normalize_language(code: str | None) -> str:
    """Clamp a language code to one we offer, defaulting to English."""
    code = (code or "").strip().lower()
    return code if code in _LANGUAGE_CODES else "en"


@dataclass
class CardRow:
    # Although scryfall cards have names, they are not guaranteed. A user could submit any name...
    # so we track DeckCard.name independantly
    name: str
    scryfall_card: Card | None      # Inherit the attributes of a scryfall card
    board: str
    quantity: int
    stack_coverage: StackCoverage | None
    matched: bool
    legality: str | None = None     # status in the selected format, or None when no format chosen
    card_id: int = 0                # deck_card row id (for editing the printing)
    proxy: bool = False             # printed proxy
    special: bool = False           # art card / alter / other genuine non-standard copy
    language: str = "en"            # language the copy is played in (Scryfall code)
    finish: str = "normal"          # normal | foil | etched — drives this line's price
    # List of all sibling scryfall cards in a combined stack (for combined coverage olny)
    sibling_scryfall_cards: list[Card] | None = None
    # Every deck_card id this row stands for: one for a distinct row, all of them for a
    # combined row. Bulk selection keys off this (the row is rendered twice, list + grid).
    card_ids: list[int] = field(default_factory=list)


async def _legalities_by_oracle(session: AsyncSession, oracles: set) -> dict:
    """Legalities per oracle id, taken from a *playable* printing.

    Legality is a property of the card, not of whichever printing a deck line resolved to, so we
    ignore non-playable variants (all ``not_legal``) when a real printing of the same card exists.
    """
    ids = [o for o in oracles if o]
    if not ids:
        return {}
    rows = (
        await session.execute(
            select(Card.oracle_id, Card.legalities).where(Card.oracle_id.in_(ids))
        )
    ).all()
    best: dict = {}
    for oracle, legalities in rows:
        legalities = legalities or {}
        # Keep the first printing seen, but upgrade to a playable one as soon as we find it.
        if oracle not in best or (_is_playable(legalities) and not _is_playable(best[oracle])):
            best[oracle] = legalities
    return best


async def apply_deck_card_edit(
    session: AsyncSession,
    dc: DeckCard,
    *,
    scryfall_id=None,
    language: str | None = None,
    proxy: bool | None = None,
    special: bool | None = None,
    finish: str | None = None,
) -> DeckCard:
    """Apply a printing / language / proxy / special change to a deck card.

    Shared by the HTML deck page and the JSON API. Only non-``None`` fields change; a new printing
    is accepted only when it belongs to the same card (matching ``oracle_id``).
    """
    if scryfall_id:
        try:
            sid = scryfall_id if isinstance(scryfall_id, uuid.UUID) else uuid.UUID(str(scryfall_id))
        except (ValueError, AttributeError):
            sid = None
        chosen = await session.get(Card, sid) if sid else None
        if chosen is not None and chosen.oracle_id == dc.oracle_id:
            dc.scryfall_id = chosen.scryfall_id
    if language is not None:
        dc.language = normalize_language(language)
    if proxy is not None:
        dc.proxy = bool(proxy)
    if special is not None:
        dc.special = bool(special)
    if finish is not None:
        # Validate that the finish is one of the allowed values
        if finish in ("normal", "foil", "etched"):
            dc.finish = finish
    await session.commit()
    return dc


async def deck_printings(session: AsyncSession, oracle_id) -> list[dict]:
    """Every printing of a card, newest first with playable printings ahead of variants.

    Each dict carries what the printing picker (``templates/reusables/printing_picker.html``)
    shows: ``scryfall_id``, ``set_code``, ``set_name``, ``collector_number``, ``playable``, plus
    ``name``, ``rarity`` (tints the Keyrune set symbol), ``released_at`` (ISO date) and
    ``image`` (cached path when the image is on disk, else the Scryfall CDN URL, else empty).
    """
    # Late import: src.card -> src.llm -> src.llm_card_analysis -> src.decks, so a module-level
    # import here would close the circle. By call time every module is loaded.
    from src.card import _image

    cards = (
        await session.execute(
            select(Card)
            .where(Card.oracle_id == oracle_id)
            .order_by(Card.released_at.desc().nulls_last())
        )
    ).scalars().all()
    out = [
        {
            "scryfall_id": str(c.scryfall_id), "set_code": c.set_code, "set_name": c.set_name,
            "name": c.name, "rarity": c.rarity, "collector_number": c.collector_number,
            "playable": _is_playable(c.legalities),
            "released_at": c.released_at.isoformat() if c.released_at else None,
            "image": _image(c),
        }
        for c in cards
    ]
    out.sort(key=lambda p: not p["playable"])  # stable: playable first, newest order kept within
    return out




@dataclass
class StackCoverage:
    """Detailed coverage information for a single stack in a deck."""
    scryfall_id: uuid.UUID
    quantity: int  # The quantity of this stack in the deck
    in_deck: int   # Quantity in the deck (already in this deck)
    owned: int     # Quantity owned but not in this deck (perfect match)
    swappable: int # Quantity eligible for substitution by name match

    def __init__(self,
                 scryfall_id: uuid.UUID,
                 quantity: int,
                 in_deck: int = 0,
                 owned: int = 0,
                 swappable: int = 0,
                ):
        self.scryfall_id = scryfall_id
        self.quantity = quantity
        self.in_deck = in_deck
        self.owned = owned
        self.swappable = swappable

    @property
    def total_available(self) -> int:
        """Total quantity available to build this stack."""
        return self.in_deck + self.owned + self.swappable

    @property
    def is_complete(self) -> bool:
        """True if all quantity of this stack is available."""
        return self.quantity <= self.total_available

    def __str__(self) -> str:
        """String representation for display."""
        if self.in_deck > 0:
            return f"✓ {self.in_deck} in deck, {self.owned} owned, {self.swappable} swappable"
        elif self.owned > 0:
            return f"✓ {self.owned} owned, {self.swappable} swappable"
        else:
            return f"{self.swappable} swappable"



@dataclass
class DeckCoverage:
    deck: Deck
    main: list[CardRow] = field(default_factory=list)
    side: list[CardRow] = field(default_factory=list)
    main_combined: list[CardRow] = field(default_factory=list)
    side_combined: list[CardRow] = field(default_factory=list)
    # Statistics for deck coverage
    total_owned: int = 0
    pct_own: float = 0.0
    total_in_deck: int = 0          # total quantity of cards located in this deck
    pct_in_deck: float = 0.0        # percentage of cards located in this deck
    total_needed: int = 0
    missing_count: int = 0          # total physical cards still needed
    unique_missing: int = 0         # distinct cards (oracle / unmatched line) not fully owned
    missing_cost: float = 0.0
    unmatched: int = 0              # lines whose name didn't resolve to a card
    fmt: str | None = None          # selected legality format, if any
    illegal_count: int = 0          # distinct cards not legal in the selected format
    # Legalities for all formats (pre-calculated for display)
    all_legalities: dict[str, bool] = field(default_factory=dict)
    # Detailed breakdown of why a deck is illegal or incomplete for each format
    # Maps format -> {"illegal_cards": [names], "unmatched": [names]}
    legality_details: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    # Stack coverage
    stack_coverage: dict[uuid.UUID, StackCoverage] = field(default_factory=dict)
    combined_stack_coverage: dict[uuid.UUID, StackCoverage] = field(default_factory=dict)

    @property
    def is_legal(self) -> bool:
        return bool(self.fmt) and self.illegal_count == 0 and self.unmatched == 0


# Proxy print sheets (#161): which cards to lay out, and basics we skip by default
# (nobody needs to proxy a Plains). Snow-Covered basics count as basics too.
_BASICS = ("Plains", "Island", "Swamp", "Mountain", "Forest", "Wastes")
BASIC_LAND_NAMES = frozenset([*_BASICS, *(f"Snow-Covered {b}" for b in _BASICS)])
PROXY_SOURCES = ("proxy", "not in deck", "not in collection", "all")


@dataclass
class ProxyCard:
    name: str
    scryfall_id: str | None
    special: bool = False


def proxy_cards(
    cov: DeckCoverage,
    source: str = "proxy",
    include_lands: bool = False,
    force_proxies: bool = True
) -> list[ProxyCard]:
    """Flat, quantity-expanded list of cards to print as proxies for a deck (#161).

    source:
        'proxy'|default = only lines flagged Proxy;
        'not in deck' = copies not in deck;
        'not in collection' = copies not in collection;
        'all' = the whole deck

    Basic lands are skipped unless ``include_lands`` or explicitly declared.
    Main + sideboard are both considered so you can proxy a missing sideboard card too.
    """
    if source not in PROXY_SOURCES:
        source = "proxy"
    proxies: list[ProxyCard] = []
    for row in [*cov.main, *cov.side]:
        if force_proxies and row.proxy:
            copies = row.quantity
        elif (not include_lands and row.name in BASIC_LAND_NAMES) or not row.stack_coverage:
            continue
        elif source == "not in deck":
            copies = max(0, row.quantity - row.stack_coverage.in_deck)
        elif source == "not in collection":
            copies = max(0, row.quantity
                         - row.stack_coverage.in_deck
                         - row.stack_coverage.owned
                         - row.stack_coverage.swappable)
        elif source == "all":
            copies = row.quantity
        else:
            continue
        proxies.extend(
            ProxyCard(row.name, str(getattr(row.scryfall_card,'scryfall_id', '')), row.special)
            for _ in range(copies)
        )
    return proxies


def _card_legality(c, fmt: str | None, legal_by_oracle: dict, illegal_oracles: set) -> str | None:
    """Format legality for a card's oracle; records illegal oracles as a side effect."""
    if not (fmt and c.oracle_id):
        return None
    legality = legal_by_oracle.get(c.oracle_id, {}).get(fmt, "not_legal")
    if legality not in _ALLOWED_LEGALITIES:
        illegal_oracles.add(c.oracle_id)
    return legality


def _tally_missing(cov, deck, needed_by_oracle, owned, price_by_sid, oracle_sid, currency) -> None:
    """Missing counts/cost: once per oracle for matched cards, per line for unmatched.

    Each oracle is costed at the finish the deck runs it in, so a foil deck quotes foil prices.
    """
    finish_by_oracle = {c.oracle_id: c.finish for c in deck.cards if c.oracle_id}
    for oracle, needed in needed_by_oracle.items():
        miss = max(0, needed - owned.get(oracle, 0))
        if miss:
            cov.missing_count += miss
            cov.unique_missing += 1
            cov.missing_cost += miss * unit_price(
                price_by_sid.get(oracle_sid.get(oracle, ""), {}),
                finish_by_oracle.get(oracle, "normal"), currency,
            )
    for c in deck.cards:
        if not c.oracle_id:
            cov.missing_count += c.quantity
            cov.unique_missing += 1
            cov.unmatched += 1


def _combine_by_name(rows: list[CardRow]) -> list[CardRow]:
    """One row per card *name*, merging the group's quantity and stack coverage (deep-copied —
    the input rows are untouched).

    If any row in the group has no stack coverage (an unmatched line), the combined row has none
    either and keeps the first row's quantity, since the group's true totals are unknowable.
    """
    name_groups: dict[str, list[CardRow]] = {}
    for row in rows:
        name_groups.setdefault(row.name, []).append(row)

    combined: list[CardRow] = []
    for group in name_groups.values():
        # Start from a deep copy of the first card in the group.
        combined.append(copy.deepcopy(group[0]))
        # The combined row stands for every line in the group (bulk selection).
        combined[-1].card_ids = [r.card_id for r in group]
        if not combined[-1].stack_coverage or any(r.stack_coverage is None for r in group):
            combined[-1].stack_coverage = None
            continue

        # Initialize stack coverage values for this combined card
        combined[-1].stack_coverage.in_deck = 0
        combined[-1].stack_coverage.owned = 0
        combined[-1].stack_coverage.swappable = 0

        # Store all individual scryfall cards for comparison in UI
        combined[-1].sibling_scryfall_cards = [r.scryfall_card for r in group if r.scryfall_card]

        # Total quantity by summing all copies; in_deck accumulates across the printings
        combined_quantity = 0
        for r in group:
            combined_quantity += r.quantity
            combined[-1].stack_coverage.in_deck += r.stack_coverage.in_deck

        # For owned, we sum all owned quantities across copies (since they are different
        # printings)
        combined[-1].stack_coverage.owned = sum(r.stack_coverage.owned for r in group)

        # For swappable, we sum the owned + swappable of each stack and then take the
        # maximum — the total potential substitute cards available for this card name
        max_total_potential = max(
            r.stack_coverage.owned + r.stack_coverage.swappable for r in group
        )
        combined[-1].stack_coverage.swappable = (
            max_total_potential - combined[-1].stack_coverage.owned
        )
        # Set the final quantity for this combined card
        combined[-1].quantity = combined_quantity

    return combined


def _coverage_totals(combined_boards: list[list[CardRow]]) -> tuple[int, int]:
    """(total_owned, total_in_deck) across name-combined rows, each capped at its own quantity.
    Rows without stack coverage (unmatched lines) contribute nothing."""
    total_owned = 0
    total_in_deck = 0
    for rows in combined_boards:
        for card_row in rows:
            if card_row.stack_coverage is not None:
                total_in_deck += min(card_row.quantity, card_row.stack_coverage.in_deck)
                total_owned += min(
                    card_row.quantity,
                    card_row.stack_coverage.in_deck
                    + card_row.stack_coverage.owned
                    + card_row.stack_coverage.swappable,
                )
    return total_owned, total_in_deck


async def deck_coverage(
    session: AsyncSession, deck: Deck, fmt: str | None = None, currency: str = "usd",
    source: str = "tcgplayer",
) -> DeckCoverage:

    owned = await _owned_by_oracle(session)
    fmt = fmt if fmt in LEGALITY_FORMATS else None

    cov = DeckCoverage(deck=deck, fmt=fmt)

    # Load card data
    cards = (
            await session.execute(
                select(Card).where(
                    Card.scryfall_id.in_([c.scryfall_id for c in deck.cards if c.scryfall_id])
                )
            )
        ).all()
    cards = {card[0].scryfall_id: card[0] for card in cards}

    price_by_sid: dict[str, dict] = {}
    oracle_sid: dict = {}

    for scryfall_id, card in cards.items():
        price_by_sid[str(scryfall_id)] = resolve_prices(
            card.prices, card.market_prices, source
        ) or {}

        oracle_sid[card.oracle_id] = str(scryfall_id)

    # Legality is judged per oracle from a playable printing, independent of the line's printing.
    legal_by_oracle = await _legalities_by_oracle(
        session, {c.oracle_id for c in deck.cards if c.oracle_id}
    ) if fmt else {}

    # Needed totals per oracle across both boards (ownership is shared between main + side).
    needed_by_oracle: dict = {}
    for c in deck.cards:
        if c.oracle_id:
            needed_by_oracle[c.oracle_id] = needed_by_oracle.get(c.oracle_id, 0) + c.quantity

    # Calculate deck legalit: this is done for all formats, but the primary fmt will be reiterated
    # in the coverage object
    all_legalities, legality_details, illegal_oracles  = await deck_legality(session, deck)
    cov.all_legalities = all_legalities
    cov.legality_details = legality_details
    # When no format is specified, we don't perform legality checking so illegal_count should be 0
    if fmt is None:
        cov.illegal_count = 0
    else:
        cov.illegal_count = len(legality_details[fmt]['illegal_cards'])


    # Calculate stack coverage
    stack_coverages = await deck_stack_coverages(session, deck)


    ## Generate details for each deck card
    for c in deck.cards:
        # For cards without scryfall_id (unmatched), we can't compute stack coverage
        if c.scryfall_id is None:
            stack_coverage = None
        else:
            stack_coverage = stack_coverages.get(c.id)

        if(not c.scryfall_id):
            scryfall_card = None
        else:
            scryfall_card = cards[
                uuid.UUID(c.scryfall_id)
                if type(c.scryfall_id) is str
                else c.scryfall_id
            ]

        row = CardRow(
            name=c.name,
            card_id=c.id,
            scryfall_card=scryfall_card,
            board=c.board,
            quantity=c.quantity,
            stack_coverage=stack_coverage,
            matched=c.oracle_id is not None,
            legality=_card_legality(c, fmt, legal_by_oracle, illegal_oracles),
            proxy=c.proxy,
            special=c.special,
            language=c.language,
            finish=c.finish,
            card_ids=[c.id],
        )
        (cov.main if c.board == "main" else cov.side).append(row)
        cov.total_needed += c.quantity

    # Add a second coverage by combining CardRow by name
    cov.main_combined = _combine_by_name(cov.main)
    cov.side_combined = _combine_by_name(cov.side)

    # Count total cards in deck location (those that are not in a deck location or are in this deck)
    cov.total_owned, cov.total_in_deck = _coverage_totals([cov.main_combined, cov.side_combined])
    cov.pct_own = round(100 * cov.total_owned / cov.total_needed) if cov.total_needed else 0
    cov.pct_in_deck = round(100 * cov.total_in_deck / cov.total_needed) if cov.total_needed else 0

    # Missing math, counted once per oracle (and per unmatched line).
    _tally_missing(cov, deck, needed_by_oracle, owned, price_by_sid, oracle_sid, currency)

    return cov


@dataclass
class MissingEntry:
    name: str
    scryfall_id: str
    missing: int


async def deck_missing(session: AsyncSession, deck: Deck) -> list[MissingEntry]:
    """Matched cards the deck still needs, one entry per oracle (for adding to the wishlist).

    Ownership is shared across both boards and counted by oracle id; unmatched lines (no resolved
    printing) are skipped since the wishlist is keyed by ``scryfall_id``.
    """
    owned = await _owned_by_oracle(session)
    needed_by_oracle: dict = {}
    name_by_oracle: dict = {}
    sid_by_oracle: dict = {}
    for c in deck.cards:
        if not c.oracle_id:
            continue
        needed_by_oracle[c.oracle_id] = needed_by_oracle.get(c.oracle_id, 0) + c.quantity
        name_by_oracle.setdefault(c.oracle_id, c.name)
        if c.scryfall_id:
            sid_by_oracle.setdefault(c.oracle_id, str(c.scryfall_id))

    out: list[MissingEntry] = []
    for oracle, needed in needed_by_oracle.items():
        miss = max(0, needed - owned.get(oracle, 0))
        sid = sid_by_oracle.get(oracle)
        if miss and sid:
            out.append(MissingEntry(name=name_by_oracle[oracle], scryfall_id=sid, missing=miss))
    return out


_MAX_MV_BUCKET = 7  # 7+ collapses into one bucket
_CURVE_ORDER = [str(i) for i in range(_MAX_MV_BUCKET)] + [f"{_MAX_MV_BUCKET}+"]


@dataclass
class DeckStats:
    mana_curve: list[Bar] = field(default_factory=list)   # nonland spells by mana value (mainboard)
    by_color: list[Bar] = field(default_factory=list)     # mainboard cards by color identity
    by_type: list[Bar] = field(default_factory=list)        # mainboard cards by type
    type_counts: dict[str, int] = field(default_factory=dict) # mainboard cards by type (raw)
    mana_cost_distribution: dict[str, int] = field(default_factory=dict)
    mana_cost_distribution_less_colorless: dict[str, int] = field(default_factory=dict)
    mana_sources_distribution: dict[str, int] = field(default_factory=dict)
    mana_sources_distribution_comb: dict[str, int] = field(default_factory=dict)
    total_value: float = 0.0                              # qty * USD across the whole deck

    @property
    def has_data(self) -> bool:
        return bool(self.mana_curve or self.by_color or self.total_value)



async def deck_stats(
    session: AsyncSession, deck: Deck, currency: str = "usd", source: str = "tcgplayer"
) -> DeckStats:
    """Mana curve (nonland mainboard spells), color breakdown, and total USD value."""
    sids = [c.scryfall_id for c in deck.cards if c.scryfall_id]
    cards: dict = {}
    if sids:
        _cards = (
            await session.execute(
                select(Card).where(Card.scryfall_id.in_(sids))
            )
        ).scalars().all()
        cards = {
            str(card.scryfall_id): (card, resolve_prices(card.prices, card.market_prices, source))
                for card in _cards}

    curve: dict[str, int] = {}
    colors: dict[str, int] = {}
    types: dict[str, int] = {}
    mana_cost_distribution: dict[str, int] = {}
    mana_sources_distribution: dict[str, int] = {}
    mana_sources_distribution_comb: dict[str, int] = {}
    total = 0.0
    for c in deck.cards:
        card, prices = cards.get(str(c.scryfall_id), (None, None))
        total += c.quantity * unit_price(prices, c.finish, currency)

        # Stats are only counted for  mainboard cards with scryfall stats
        if c.board != "main" or not c.scryfall_id or not card:
            continue

        types[_primary_type(card.type_line)] = types.get(
            _primary_type(card.type_line), 0) + c.quantity

        # Curve and costs only cover nonland spells
        if not (card.type_line and "Land" in card.type_line):
            colors[_color_bucket(card.color_identity)] = colors.get(
                _color_bucket(card.color_identity), 0) + c.quantity
            if (card.cmc or 0) >= _MAX_MV_BUCKET:
                bucket = f"{_MAX_MV_BUCKET}+"
            else:
                bucket = str(int(card.cmc or 0))
            curve[bucket] = curve.get(bucket, 0) + c.quantity

            # Calculate mana source distribution from mana cost
            if not card.mana_cost:
                continue

            # Parse mana cost to extract color symbols
            for mana_type, amount in card.parse_mana_cost().items():
                if(mana_type in mana_cost_distribution):
                    mana_cost_distribution[mana_type] += amount*c.quantity
                else:
                    mana_cost_distribution[mana_type] = amount*c.quantity


        # mana_sources_distribution: maximizes the production of a specific colour
        # For each mana production outcome find the quantity that produces the largest
        # amount of that color
        for mana_type, amount in card.get_mana_sources().items():
            if(mana_type in mana_sources_distribution):
                mana_sources_distribution[mana_type] += amount*c.quantity
            elif(amount > 0):
                mana_sources_distribution[mana_type] = amount*c.quantity

        # Mana_sources_distribution_comb: maximize the production of the total quantity of mana
        # For each mana production outcome find the total quantity that produces the most mana.
        # It takes the iendty "M" if more than one colour is produced.
        for mana_type, amount in card.get_combined_mana_sources().items():
            if(mana_type in mana_sources_distribution_comb):
                mana_sources_distribution_comb[mana_type] += amount*c.quantity
            else:
                mana_sources_distribution_comb[mana_type] = amount*c.quantity

    return DeckStats(
        mana_curve=_bars(curve, order=_CURVE_ORDER),
        by_color=_bars(colors),
        by_type=_bars(types),
        type_counts=types,
        mana_cost_distribution=mana_cost_distribution,
        mana_cost_distribution_less_colorless={
            k: v for k, v in mana_cost_distribution.items() if k != "C"},
        mana_sources_distribution=mana_sources_distribution,
        mana_sources_distribution_comb=mana_sources_distribution_comb,
        total_value=round(total, 2),
    )


@dataclass
class MinConstructionCost:
    """What this deck costs to build from scratch at the cheapest printing of every card.

    Collectability and printing specificity are cast aside: for each DeckCard we take the lowest
    price at which any printing sharing its oracle id can be bought — any set, any finish — and
    multiply by the quantity. It answers "what would this deck cost a player who only wants to
    play it", and serves as a coarse, approximate proxy for power level. The deck's displayed
    value stays the collection-focused one (chosen printings and finishes); this rides beside it.
    """
    mainboard: float = 0.0
    sideboard: float = 0.0
    has_sideboard: bool = False        # the deck lists sideboard lines at all

    @property
    def total(self) -> float:
        return round(self.mainboard + self.sideboard, 2)


def _cheapest_finish_price(
    prices: dict | None, market_prices: dict | None, source: str, currency: str
) -> float:
    """The lowest price at which one printing can be bought, in ``currency``, finish aside.

    Base and foil prices are both candidates — a printing priced only in foil still counts at its
    foil price — and the preferred-marketplace overlay applies first, as it does everywhere. A
    printing with no price at all (a basic land) prices at zero.
    """
    resolved = resolve_prices(prices, market_prices, source)
    candidates = [
        p for p in (unit_price(resolved, "normal", currency),
                    unit_price(resolved, "foil", currency))
        if p > 0
    ]
    return min(candidates) if candidates else 0.0


async def cheapest_by_oracle(
    session: AsyncSession, oracle_ids: set, currency: str = "usd", source: str = "tcgplayer",
) -> dict:
    """``oracle_id -> lowest per-card price`` across every printing that shares the oracle.

    Keys are stringified oracle ids — the column yields ``uuid.UUID`` objects while callers
    (deck lines, JSON payloads) hold strings, and both must meet in the middle. One query prices
    any number of oracles, so a page listing many decks can batch them. Cards whose oracle has no
    printing in the database are absent from the result.
    """
    oracle_ids = {o for o in oracle_ids if o}
    if not oracle_ids:
        return {}
    rows = (await session.execute(
        select(Card.oracle_id, Card.prices, Card.market_prices)
        .where(Card.oracle_id.in_(oracle_ids))
    )).all()
    cheapest: dict = {}
    for oracle_id, prices, market_prices in rows:
        price = _cheapest_finish_price(prices, market_prices, source, currency)
        key = str(oracle_id)
        if key not in cheapest or price < cheapest[key]:
            cheapest[key] = price
    return cheapest


def min_cost_by_boards(
    boards: list[tuple[str, str | uuid.UUID | None, int]], cheapest: dict
) -> MinConstructionCost:
    """Sum ``(board, oracle_id, quantity)`` lines against a cheapest-by-oracle map.

    Oracle ids are stringified for the lookup: deck lines carry ``uuid.UUID`` objects while the
    map's keys are strings (see :func:`cheapest_by_oracle`).

    Lines without an oracle id — or whose oracle has no printing in the database — contribute
    nothing: there is no cheaper swappable printing to find for them. They still count toward
    ``has_sideboard``, though, so the breakdown shows a board the deck lists.
    """
    main = side = 0.0
    has_side = False
    for board, oracle_id, quantity in boards:
        if board == "side":
            has_side = True
        price = cheapest.get(str(oracle_id)) if oracle_id else None
        if price is None:
            continue
        if board == "side":
            side += quantity * price
        else:
            main += quantity * price
    return MinConstructionCost(
        mainboard=round(main, 2), sideboard=round(side, 2), has_sideboard=has_side)


async def min_construction_cost(
    session: AsyncSession, deck: Deck, currency: str = "usd", source: str = "tcgplayer",
) -> MinConstructionCost:
    """Minimum deck construction cost for one deck, broken down by board."""
    boards = [(c.board, c.oracle_id, c.quantity) for c in deck.cards]
    cheapest = await cheapest_by_oracle(
        session, {o for _, o, _ in boards if o}, currency, source)
    return min_cost_by_boards(boards, cheapest)


async def deck_legality(
    session: AsyncSession, deck: Deck) -> tuple[dict[str, bool], dict[str, dict], set[uuid.UUID]]:
    """Calculate legality of deck."""

    illegal_oracles: set = set()

    # Pre-calculate legality for all formats
    all_legalities: dict[str, bool] = {}
    legality_details: dict[str, dict[str, list[str]]] = {}

    if {c.oracle_id for c in deck.cards if c.oracle_id}:
        # First we get the legalities for all oracle IDs for all formats
        legal_by_oracle_all = await _legalities_by_oracle(
            session, {c.oracle_id for c in deck.cards if c.oracle_id}
        )

        # For each format, determine if the deck is legal
        for f in LEGALITY_FORMATS:
            illegal_oracles_for_format: set = set()

            # Check each card in the deck
            for c in deck.cards:
                _card_legality(c, f, legal_by_oracle_all, illegal_oracles_for_format)

            # Format-specific validation rules
            is_legal_for_format = (len(illegal_oracles_for_format) == 0
                                  and sum(1 for c in deck.cards if not c.oracle_id) == 0)

            # Validate deck size requirements by format - only mainboard cards count toward minimum
            # requirements
            total_mainboard_cards = sum(c.quantity for c in deck.cards if c.board == "main")

            # Track format-specific violations separately
            format_violations = []

            # Check deck size is greater or equal to the format's minimum decksize (only mainboard)
            if total_mainboard_cards < (100 if f == "commander" else 60):
                is_legal_for_format = False
                format_violations.append(
                    f"{f.title()} format requires at least "
                    f"{(100 if f == "commander" else 60)} mainboard cards "
                    f"({total_mainboard_cards} found)"
                )

            # Other formats: maximum 4 copies of each card name
            regular_card_counts = {}
            for c in deck.cards:
                if c.board == "main":  # Only check mainboard
                    regular_card_counts[c.name] = regular_card_counts.get(c.name, 0) + c.quantity

            # Check for any non-basic land card with more than specified number of copies copies
            for name, count in regular_card_counts.items():
                # Basic lands are allowed to have multiple copies
                if name not in BASIC_LAND_NAMES and count > (1 if f == "commander" else 4):
                    is_legal_for_format = False
                    format_violations.append(
                        f"{f.title()} format allows at most "
                        f"{('1 copy' if f == "commander" else '4 copies')} of each non-basic "
                        f"land card ({name} has {count})"
                    )

            all_legalities[f] = is_legal_for_format

            # Build the details for each format - separate card-specific violations from format
            # violations
            illegal_cards = []
            unmatched_cards = []
            for c in deck.cards:
                if not c.oracle_id:
                    unmatched_cards.append(c.name)
                elif c.oracle_id in illegal_oracles_for_format:
                    illegal_cards.append(c.name)

            legality_details[f] = {
                "illegal_cards": list(set(illegal_cards)),
                "unmatched": list(set(unmatched_cards)),
                "format_violations": format_violations  # Separate field for format-specific issues
            }

            # Collect all illegal oracles across formats
            illegal_oracles.update(illegal_oracles_for_format)

    return all_legalities, legality_details, illegal_oracles




def _allocate_stack_coverages(
    deck_cards: list[DeckCard],
    deck_collection_cards: dict[str, int],
    unreserved_collection_cards: dict[str, int],
    swappable_by_oracle: dict,
) -> dict[int, StackCoverage]:
    """Share collection copies out to a deck's lines: ``{deck_card.id: StackCoverage}``.

    Pure in-memory allocation — the caller supplies the three pools keyed by stack key
    (printing + finish + language): what's filed in this deck's location, what sits outside every
    deck location, and the total owned quantity per oracle id (the substitution pool).

    Two lines for the same printing (say main and side) draw on the same copies, so the copies
    are shared out between them rather than counted once per line (#490). Every line but the
    last takes only what it needs; the last keeps the remainder, so surplus copies still show.

    The pools are copied, not mutated: one unreserved pool can be shared across decks.
    """
    deck_collection_cards = dict(deck_collection_cards)
    unreserved_collection_cards = dict(unreserved_collection_cards)

    lines_left: dict[str, int] = {}
    for dc in deck_cards:
        if dc.scryfall_id is not None:
            key = dc.get_unique_stack_key()
            lines_left[key] = lines_left.get(key, 0) + 1

    # Calculate coverage for each deck card stack
    stack_coverage: dict[int, StackCoverage] = {}
    for dc in deck_cards:
        if dc.scryfall_id is None:
            continue
        # Create StackCoverage object
        sc = StackCoverage(scryfall_id=dc.scryfall_id, quantity=dc.quantity)
        match_id = dc.get_unique_stack_key()
        lines_left[match_id] -= 1
        last = lines_left[match_id] == 0

        # Count cards already in this deck (matching the exact same scryfall_id, finish, and
        # location)
        if match_id in deck_collection_cards:
            available = deck_collection_cards[match_id]
            sc.in_deck = available if last else min(available, dc.quantity)
            deck_collection_cards[match_id] = available - sc.in_deck

        # Count cards available but not in any deck location (matching by scryfall_id, with exact
        # match)
        if match_id in unreserved_collection_cards:
            available = unreserved_collection_cards[match_id]
            sc.owned = available if last else min(available, max(0, dc.quantity - sc.in_deck))
            unreserved_collection_cards[match_id] = available - sc.owned

        # Swappable: all other cards in the collection (outside decks) with the same oracle ID
        swappable_total = swappable_by_oracle.get(dc.oracle_id, 0) if dc.oracle_id else 0
        if swappable_total:
            sc.swappable = max(0, swappable_total - sc.owned)

        ## We use dc.id and not dc.scryfall_id because a deck could specify multiple different
        ## stacks with the same scryfall_id, for example one normal copy and one foil copy
        stack_coverage[dc.id] = sc

    return stack_coverage


async def deck_stack_coverages(
    session: AsyncSession, deck: Deck) -> dict[int, StackCoverage]:
    """Calculate detailed coverage for each stack in the deck."""
    await session.refresh(deck, ["location"])
    # Get all collection cards that are located in this deck (already in the deck)
    deck_collection_cards = {}
    if deck.location and deck.location.id is not None:
        result = (await session.execute(
            select(
                CollectionCard.scryfall_id, CollectionCard.finish, CollectionCard.language,
                func.sum(CollectionCard.quantity).label('quantity')
            )
            .where(CollectionCard.location == deck.location.id)
            .group_by(*CollectionCard.get_group_by_unique_columns())
        )).all()
        deck_collection_cards = {
            CollectionCard._get_unique_stack_key(*row[:3]): row.quantity for row in result
        }
    # Get all collection cards that might match which are not in any deck location (available for
    # building the deck)
    result = (await session.execute(
        select(
            CollectionCard.scryfall_id, CollectionCard.finish, CollectionCard.language,
            func.sum(CollectionCard.quantity).label('quantity')
        )
        .outerjoin(Location, CollectionCard.location == Location.id)
        .where((Location.type != "deck") | (Location.id.is_(None)))
        .group_by(*CollectionCard.get_group_by_unique_columns())
    )).all()
    unreserved_collection_cards = {
        CollectionCard._get_unique_stack_key(*row[:3]): row.quantity for row in result
    }
    # One grouped query serves every line's substitution pool (was one query per line).
    swappable_by_oracle = await _swappable_by_oracle(
        session, {dc.oracle_id for dc in deck.cards if dc.oracle_id})
    return _allocate_stack_coverages(
        deck.cards, deck_collection_cards, unreserved_collection_cards, swappable_by_oracle
    )


async def deck_summaries(
    session: AsyncSession, decks: list[Deck], currency: str = "usd", source: str = "tcgplayer",
) -> dict[int, DeckCoverage]:
    """The deck page's summary figures for many decks in one pass: ``{deck_id: DeckCoverage}``
    with only the summary stats filled (owned / in-deck totals and percentages, missing counts
    and cost) — no card rows, no legality.

    /collection/locations reports the same owned-vs-constructed figures as /decks/{id}, so both
    pages must agree to the card. Running ``deck_coverage`` per deck there meant a handful of
    queries per deck line; this batches the collection pools into four queries for the whole page
    and shares the allocation, combining and missing-count helpers with ``deck_coverage``, so the
    two pages cannot drift apart. Decks must arrive with ``cards`` (and their ``card``) loaded —
    ``all_decks`` does.
    """
    owned = await _owned_by_oracle(session)

    # What's filed in each deck's location, per deck.
    filed_rows = await session.execute(
        select(
            Location.foreign_id, CollectionCard.scryfall_id, CollectionCard.finish,
            CollectionCard.language, func.sum(CollectionCard.quantity),
        )
        .join(Location, CollectionCard.location == Location.id)
        .where(Location.type == "deck")
        .group_by(Location.foreign_id, *CollectionCard.get_group_by_unique_columns())
    )
    in_deck_by_loc: dict[int, dict[str, int]] = {}
    for foreign_id, scryfall_id, finish, language, quantity in filed_rows.all():
        pool = in_deck_by_loc.setdefault(foreign_id, {})
        pool[CollectionCard._get_unique_stack_key(scryfall_id, finish, language)] = int(quantity)

    # Everything sitting outside deck locations — one pool every deck draws on.
    unreserved_rows = await session.execute(
        select(
            CollectionCard.scryfall_id, CollectionCard.finish, CollectionCard.language,
            func.sum(CollectionCard.quantity).label('quantity')
        )
        .outerjoin(Location, CollectionCard.location == Location.id)
        .where((Location.type != "deck") | (Location.id.is_(None)))
        .group_by(*CollectionCard.get_group_by_unique_columns())
    )
    unreserved = {
        CollectionCard._get_unique_stack_key(*row[:3]): int(row.quantity)
        for row in unreserved_rows.all()
    }

    swappable_by_oracle = await _swappable_by_oracle(
        session, {c.oracle_id for d in decks for c in d.cards if c.oracle_id})

    summaries: dict[int, DeckCoverage] = {}
    for deck in decks:
        cov = DeckCoverage(deck=deck)
        needed_by_oracle: dict = {}
        price_by_sid: dict[str, dict] = {}
        oracle_sid: dict = {}
        main_rows: list[CardRow] = []
        side_rows: list[CardRow] = []
        stack_coverages = _allocate_stack_coverages(
            deck.cards, in_deck_by_loc.get(deck.id, {}), unreserved, swappable_by_oracle)

        for c in deck.cards:
            cov.total_needed += c.quantity
            if c.oracle_id:
                needed_by_oracle[c.oracle_id] = needed_by_oracle.get(c.oracle_id, 0) + c.quantity
            # Prices ride along on the joined Card — no extra query per deck.
            if c.card is not None:
                price_by_sid[str(c.card.scryfall_id)] = resolve_prices(
                    c.card.prices, c.card.market_prices, source) or {}
                if c.card.oracle_id:
                    oracle_sid[c.card.oracle_id] = str(c.card.scryfall_id)
            row = CardRow(
                name=c.name,
                scryfall_card=None,
                board=c.board,
                quantity=c.quantity,
                stack_coverage=stack_coverages.get(c.id),
                matched=c.oracle_id is not None,
            )
            (main_rows if c.board == "main" else side_rows).append(row)

        cov.main_combined = _combine_by_name(main_rows)
        cov.side_combined = _combine_by_name(side_rows)
        cov.total_owned, cov.total_in_deck = _coverage_totals(
            [cov.main_combined, cov.side_combined])
        cov.pct_own = round(100 * cov.total_owned / cov.total_needed) if cov.total_needed else 0
        cov.pct_in_deck = (
            round(100 * cov.total_in_deck / cov.total_needed) if cov.total_needed else 0)

        # Missing math, counted once per oracle (and per unmatched line).
        _tally_missing(cov, deck, needed_by_oracle, owned, price_by_sid, oracle_sid, currency)
        summaries[deck.id] = cov

    return summaries


async def match_deck_cards_in_deck_collection_cards(
    session: AsyncSession, source_cards: list[DeckCard], source_location: int | None
) -> dict[str, list[CollectionCard]]:
    """Find CollectionCards matching DeckCards, in source_location. (Custom wrapper for
    match_deck_cards_in_collection_cards)

    Returns a dict mapping each DeckCard's scryfall_id to a list of matching CollectionCards.
    """

    # Get all the unique scryfall_ids we're looking for
    scryfall_ids = [card.scryfall_id for card in source_cards if card.scryfall_id]
    # Get all CollectionCards with matching scryfall_ids and not in a deck location
    custom_collection_cards = list(
        (
            await session.execute(
                select(CollectionCard).where(
                    CollectionCard.scryfall_id.in_(scryfall_ids),
                    (CollectionCard.location == source_location),
                )
            )
        ).scalars().all()
    )

    return await match_deck_cards_in_collection_cards(
        session, source_cards=source_cards, custom_collection_cards=custom_collection_cards
    )



async def match_deck_cards_in_unreserved_collection_cards(
    session: AsyncSession, source_cards: list[DeckCard]
) -> dict[str, list[CollectionCard]]:
    """Find CollectionCards matching DeckCards, excluding those in deck locations. (Custom wrapper
    for match_deck_cards_in_collection_cards)

    Returns a dict mapping each DeckCard's scryfall_id to a list of matching CollectionCards.
    """

    # Get all the unique scryfall_ids we're looking for
    scryfall_ids = [card.scryfall_id for card in source_cards if card.scryfall_id]
    # Get all CollectionCards with matching scryfall_ids and not in a deck location
    custom_collection_cards = list(
        (
            await session.execute(
                select(CollectionCard)
                .outerjoin(Location, CollectionCard.location == Location.id)
                .where(
                    CollectionCard.scryfall_id.in_(scryfall_ids),
                    (Location.type != "deck") | (Location.id.is_(None)),
                )
            )
        ).scalars().all()
    )

    return await match_deck_cards_in_collection_cards(
        session, source_cards=source_cards, custom_collection_cards=custom_collection_cards
    )


async def match_deck_cards_in_collection_cards(
    session: AsyncSession, source_cards: list[DeckCard],
    custom_collection_cards: list[CollectionCard] | None = None
) -> dict[str, list[CollectionCard]]:
    """Find CollectionCards matching DeckCards.

    Returns a dict mapping each DeckCard's scryfall_id to a list of matching CollectionCards.
    """

    # Construct base output
    matching_cards = {
        unique_stack_key: []
        for unique_stack_key in [
            card.get_unique_stack_key() for card in source_cards if card.scryfall_id
        ]
    }

    # Get all CollectionCards with matching scryfall_ids and not in a deck location
    if(custom_collection_cards is not None):
        collection_cards = custom_collection_cards
    else:
        collection_cards = (
            await session.execute(
                select(CollectionCard).where(
                    CollectionCard.scryfall_id.in_(
                        [card.scryfall_id for card in source_cards if card.scryfall_id]
                    )
                )
            )
        ).scalars().all()

    # Filter cards based on exact matching properties
    for source_card in source_cards:
        for collection_card in (
            obj for obj in collection_cards if obj.scryfall_id == source_card.scryfall_id
        ):

            if(source_card.language!=collection_card.language):
                continue
            if(source_card.finish!=collection_card.finish):
                continue

            # Add to the result list for this scryfall_id
            if source_card.scryfall_id is not None:
                matching_cards[source_card.get_unique_stack_key()].append(collection_card)

    return matching_cards


async def checkout_deck(
    session: AsyncSession, deck: Deck, mainboard: bool = True, sideboard: bool = False,
    only_ids: set[int] | None = None,
) -> bool:
    """ Move cards in the collection (other than decks) to this deck's location.
    deck_card are filed by multiple matching collection_card if necessary

    For each deck_card stack and for each matching collection_card:
    1. If there is no matching unreserved collection_card, do nothing
    2. If there are more than 0 but insufficient cards (quantity), move existing cards to the deck
       and try next stack if available
    3. If there are exactly matching card stack quanities in collection simply move them and stop
    4. If there are more cards than needed (quantity), splitting by quantity and then move them

    ``only_ids`` restricts the run to the given deck_card ids (bulk construction); None means all.
    """
    await session.refresh(deck, ["location"])

    # Get cards to checkout based on parameters
    deck_cards = []
    if mainboard:
        deck_cards += [c for c in deck.cards if c.board == "main"]
    if sideboard:
        deck_cards += [c for c in deck.cards if c.board == "side"]
    if only_ids is not None:
        deck_cards = [c for c in deck_cards if c.id in only_ids]

    unreserved_matching_stacks = await match_deck_cards_in_unreserved_collection_cards(
        session, deck_cards
    )
    deck_matching_stacks = await match_deck_cards_in_deck_collection_cards(
        session, deck_cards, source_location=deck.location.id
    )

    # For each card to checkout:
    for deck_card in deck_cards:

        if deck_card.scryfall_id is None:
            continue  # unmatched lines have no printing to construct from
        unique_stack_key = deck_card.get_unique_stack_key()
        available_cards = sum([c.quantity for c in unreserved_matching_stacks[unique_stack_key]])
        existing_cards = sum([c.quantity for c in deck_matching_stacks[unique_stack_key]])
        quantity_to_checkout = deck_card.quantity-existing_cards

        # Look through available stacks as long as not all cards are checked out and there are still
        # cards to checkout
        while quantity_to_checkout > 0 and available_cards > 0:

            # Find largest matching stack
            stack_to_move_ix = max(
                range(len(unreserved_matching_stacks[unique_stack_key])),
                key=lambda i: unreserved_matching_stacks[unique_stack_key][i].quantity
            )

            moved_cards_count = await move_qty_from_existing_stack(
                session,
                collection_card=unreserved_matching_stacks[unique_stack_key][stack_to_move_ix],
                quantity=quantity_to_checkout, new_location_id=deck.location.id,
                deck_card_creation_check=False,
            )
            quantity_to_checkout -= moved_cards_count
            available_cards -= moved_cards_count

            # If the stack was insufficient to fill the need, and more stacks exist, we will pop
            # this stack out of the candidates so that we can move to the next biggest stack.
            if(quantity_to_checkout > 0 and available_cards > 0):
                unreserved_matching_stacks[unique_stack_key].pop(stack_to_move_ix)

    await session.commit()
    return True


async def deconstruct_deck(
    session: AsyncSession, deck: Deck, location: int | None = None,
    only_ids: set[int] | None = None,
) -> bool:
    """ Move cards in a deck to the specified location.

    ``only_ids`` restricts the run to the given deck_card ids (bulk deconstruction); None means all.
    """

    # For each deck card, find all matching collection cards and move them to the location
    for deck_card in deck.cards:
        if only_ids is not None and deck_card.id not in only_ids:
            continue
        if deck_card.scryfall_id is not None:
            # Find all collection cards that match this scryfall_id (regardless of their current
            # location)
            result = await session.execute(
                select(CollectionCard).where(
                    CollectionCard.scryfall_id == deck_card.scryfall_id
                )
            )
            collection_cards = result.scalars().all()

            # Move each matching collection card to the specified location
            for collection_card in collection_cards:
                await move_stack_location(
                    session,
                    stack_id=collection_card.id,
                    location_id=location,
                    deck_card_creation_check=False
                )

    await session.commit()
    return True


async def checkout_deck_version(
    session: AsyncSession,
    deck: Deck,
    version: DeckVersion
) -> bool:

    # Deconstruct the current deck (move all cards back to unfiled)
    await deconstruct_deck(session, deck)

    # Clear existing deck cards
    for card in deck.cards:
        await session.delete(card)
    await session.flush()

    # Add cards from the version
    from src.decks import (
        _merge_lines,
        _printing_for,
        _resolve_exact,
        _resolve_names,
        parse_decklist,
    )

    # Convert version cards to a decklist format for parsing
    decklist_text = ""
    for card in version.cards:
        if card.get('board') == 'side':
            decklist_text += "SB: "
        decklist_text += f"{card['quantity']} {card['name']}\n"

    parsed = _merge_lines(parse_decklist(decklist_text))
    owned_sids = set(await session.scalars(select(CollectionCard.scryfall_id)))
    resolved = await _resolve_names(session, [p.name for p in parsed], owned_sids)
    exact = await _resolve_exact(session, {(p.set_code, p.collector_number) for p in parsed})

    # Add new cards from the version
    for i, p in enumerate(parsed):
        oracle, sid = _printing_for(p, exact, resolved)
        # Use finish and language from the version snapshot if available,
        # otherwise use default from parsing
        finish = version.cards[i].get('finish', 'normal') if i < len(version.cards) else p.finish
        language = version.cards[i].get('language', 'en') if i < len(version.cards) else 'en'
        proxy = version.cards[i].get('proxy', False) if i < len(version.cards) else False
        special = version.cards[i].get('special', False) if i < len(version.cards) else False
        deck.cards.append(
            DeckCard(name=p.name, quantity=p.quantity, board=p.board,
                      oracle_id=oracle, scryfall_id=sid, finish=finish, language=language,
                      proxy=proxy, special=special)
        )

    # Manually update the updated_at timestamp
    deck.updated_at = datetime.datetime.now(datetime.UTC)

    await session.commit()

    return True
