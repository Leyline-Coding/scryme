"""Commander bracket estimator (#159).

WotC's Commander **bracket system** (1–5: Exhibition / Battlecruiser / Clash / High-Power /
Unlimited) is the common language for gauging a deck's power. This produces a transparent 1–5
*estimate* from signals that are all derivable from data scryme already stores (``cards.raw`` +
oracle text), plus the small curated lists below — no new data source.

The rules follow the Commander Brackets beta update of 14 December 2026, which renamed brackets
2–5, merged the old Optimized and cEDH brackets into Unlimited (5), and put a new High-Power
bracket (4) below it. Each bracket is defined by what it does not allow, so the estimate is the
lowest bracket whose limits the deck stays inside:

- **Game Changers** — read off Scryfall's ``game_changer`` boolean (in ``cards.raw``). None in
  brackets 1–2; up to three in bracket 3, none of them fast mana; up to six in bracket 4, at most
  three of them fast mana; no limit in bracket 5.
- **Two-card combos** and **multiple extra turns** — not in brackets 1–3, so either means 4.
- **Mass land denial** — not in brackets 1–4, so it means 5.
- **Other fast mana** and **tutors** — not restricted by the rules; kept as density signals that
  nudge an otherwise baseline deck up from 2 to 3.

Every contributing factor is returned as a :class:`Signal` so the deck page can show *why*, never a
black box. What the rules cannot see is intent: a deck inside bracket 4's limits may still be built
as an Unlimited deck, and telling Exhibition (1) from Battlecruiser (2) is a matter of theme, so the
estimate never goes below 2.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import Card, Deck

BRACKET_LABELS = {1: "Exhibition", 2: "Battlecruiser", 3: "Clash", 4: "High-Power", 5: "Unlimited"}
BRACKETS = list(BRACKET_LABELS)  # [1..5]


def normalize_bracket(value: str | int | None) -> int | None:
    """Coerce a form value to a valid bracket (1–5), or None to clear the override."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n in BRACKET_LABELS else None


_BASELINE = 2               # a typical, unoptimised deck sits at Battlecruiser (2).

# Game Changer limits per bracket (December 2026). Brackets 1–2 allow none, bracket 5 any number.
_GC_LIMIT_CLASH = 3              # bracket 3: up to three, none of them fast mana
_GC_LIMIT_HIGH_POWER = 6         # bracket 4: up to six...
_FAST_GC_LIMIT_HIGH_POWER = 3    # ...of which up to three may be fast mana

# The "Permanent Fast Mana" category of the Game Changers list. Scryfall's ``game_changer`` flag
# does not carry the category, and it is the one category the bracket rules treat differently, so
# it is listed here. These count as Game Changers by name even where the local card data predates
# their addition to the list.
_PERMANENT_FAST_MANA = {
    "ancient tomb", "chrome mox", "gaea's cradle", "gemstone caverns", "grim monolith",
    "lion's eye diamond", "mana vault", "mishra's workshop", "mox amber", "mox diamond",
    "mox opal", "serra's sanctum",
}

# Mass land denial — names + text signals. No bracket below Unlimited (5) allows it.
_MLD_NAMES = {
    "armageddon", "ravages of war", "catastrophe", "jokulhaups", "obliterate",
    "decree of annihilation", "winter orb", "static orb", "death cloud", "cataclysm",
    "impending disaster", "boiling seas", "sunder", "fall of the thran",
}
_MLD_TEXT = ("destroy all lands",)

# Fast mana that is not on the Game Changers list — explosive one-shots, used with the list above
# as a density signal. Sol Ring belongs in every Commander deck, so it is intentionally omitted.
_OTHER_FAST_MANA = {
    "mana crypt", "jeweled lotus", "lotus petal", "dark ritual", "cabal ritual",
}

# Well-known two-card infinite combos — both halves present flags a "possible infinite combo".
# Stored with display names; matched case-insensitively.
_COMBO_PAIRS = [
    ("Thassa's Oracle", "Demonic Consultation"),
    ("Thassa's Oracle", "Tainted Pact"),
    ("Laboratory Maniac", "Demonic Consultation"),
    ("Kiki-Jiki, Mirror Breaker", "Zealous Conscripts"),
    ("Kiki-Jiki, Mirror Breaker", "Restoration Angel"),
    ("Splinter Twin", "Deceiver Exarch"),
    ("Isochron Scepter", "Dramatic Reversal"),
    ("Mikaeus, the Unhallowed", "Triskelion"),
    ("Walking Ballista", "Heliod, Sun-Crowned"),
    ("Dockside Extortionist", "Temur Sabertooth"),
    ("Worldgorger Dragon", "Animate Dead"),
    ("Food Chain", "Eternal Scourge"),
]

# Density thresholds that bump a baseline deck from Battlecruiser (2) to Clash (3).
_FAST_MANA_BUMP = 2
_TUTOR_BUMP = 3


@dataclass
class Signal:
    """One factor contributing to the estimate. ``weight`` is a rough 1–3 severity for display."""
    label: str
    detail: str
    weight: int


@dataclass
class BracketEstimate:
    bracket: int                       # the computed estimate (2–5)
    label: str
    signals: list[Signal] = field(default_factory=list)
    is_commander: bool = False
    override: int | None = None        # manual override (1–5), or None to use the estimate

    @property
    def effective(self) -> int:
        """The bracket to display: the manual override when set, else the estimate."""
        return self.override if self.override else self.bracket

    @property
    def effective_label(self) -> str:
        return BRACKET_LABELS.get(self.effective, "")

    @property
    def is_overridden(self) -> bool:
        return self.override is not None


@dataclass
class _CardInfo:
    name: str
    type_line: str
    oracle_text: str
    game_changer: bool


def _names(names: list[str], limit: int = 6) -> str:
    """Comma-joined names, capped with a '+N more' tail so a long list stays readable."""
    shown = names[:limit]
    extra = len(names) - len(shown)
    joined = ", ".join(shown)
    return f"{joined}, +{extra} more" if extra > 0 else joined


def _is_commander_card(c: _CardInfo) -> bool:
    t = c.type_line.lower()
    if "legendary" in t and "creature" in t:
        return True
    # Planeswalker / Background commanders and the like advertise it in their text.
    return "can be your commander" in c.oracle_text.lower()


def _is_mld(c: _CardInfo) -> bool:
    return c.name.lower() in _MLD_NAMES or any(sig in c.oracle_text.lower() for sig in _MLD_TEXT)


def _is_extra_turn(c: _CardInfo) -> bool:
    o = c.oracle_text.lower()
    return "take an extra turn" in o or "takes an extra turn" in o


def _is_tutor(c: _CardInfo) -> bool:
    # Unconditional tutors ("search your library for a card ..."); land fetches read "for a
    # <type> land card" / "for a basic land card" and are excluded.
    return "search your library for a card" in c.oracle_text.lower()


def _find_combos(cards: list[_CardInfo]) -> list[str]:
    names_lower = {c.name.lower() for c in cards}
    return [f"{a} + {b}" for a, b in _COMBO_PAIRS
            if a.lower() in names_lower and b.lower() in names_lower]


def _game_changer_floor(total: int, fast: int) -> int:
    """The lowest bracket that allows *total* Game Changers, *fast* of them fast mana."""
    if total == 0:
        return _BASELINE
    if total > _GC_LIMIT_HIGH_POWER or fast > _FAST_GC_LIMIT_HIGH_POWER:
        return 5
    if total > _GC_LIMIT_CLASH or fast:
        return 4
    return 3


def score_bracket(cards: list[_CardInfo]) -> BracketEstimate:
    """Pure scorer over resolved card info — the testable core of the estimator."""
    is_commander = any(_is_commander_card(c) for c in cards)
    signals: list[Signal] = []
    floor = _BASELINE

    fast_gc = [c.name for c in cards if c.name.lower() in _PERMANENT_FAST_MANA]
    game_changers = [c.name for c in cards
                     if c.game_changer or c.name.lower() in _PERMANENT_FAST_MANA]
    if game_changers:
        gc_floor = _game_changer_floor(len(game_changers), len(fast_gc))
        floor = max(floor, gc_floor)
        signals.append(Signal("Game Changers",
                              f"{len(game_changers)}: {_names(game_changers)}",
                              min(3, gc_floor - 1)))
    if fast_gc:
        signals.append(Signal("Fast-mana Game Changers",
                              f"{len(fast_gc)}: {_names(fast_gc)}",
                              3 if len(fast_gc) > _FAST_GC_LIMIT_HIGH_POWER else 2))

    mld = [c.name for c in cards if _is_mld(c)]
    if mld:
        floor = max(floor, 5)
        signals.append(Signal("Mass land denial", _names(mld), 3))

    extra_turns = [c.name for c in cards if _is_extra_turn(c)]
    if len(extra_turns) >= 2:
        floor = max(floor, 4)
        signals.append(Signal("Multiple extra turns", _names(extra_turns), 3))
    elif extra_turns:
        signals.append(Signal("Extra turns", extra_turns[0], 1))

    combos = _find_combos(cards)
    if combos:
        floor = max(floor, 4)
        signals.append(Signal("Possible two-card combo", "; ".join(combos), 3))

    other_fast = [c.name for c in cards if c.name.lower() in _OTHER_FAST_MANA]
    tutors = [c.name for c in cards if _is_tutor(c)]
    if other_fast:
        signals.append(Signal("Other fast mana", f"{len(other_fast)}: {_names(other_fast)}", 2))
    if tutors:
        signals.append(Signal("Tutors", f"{len(tutors)}: {_names(tutors)}", 1))

    # A deck inside Battlecruiser's limits but with a fast-mana/tutor package plays like Clash (3).
    if floor <= _BASELINE and (len(other_fast) >= _FAST_MANA_BUMP or len(tutors) >= _TUTOR_BUMP):
        floor = 3

    return BracketEstimate(bracket=floor, label=BRACKET_LABELS[floor],
                          signals=signals, is_commander=is_commander)


async def estimate_bracket(session: AsyncSession, deck: Deck) -> BracketEstimate:
    """Estimate a deck's Commander bracket from its resolved mainboard cards."""
    sids = [c.scryfall_id for c in deck.cards if c.board == "main" and c.scryfall_id]
    cards: list[_CardInfo] = []
    if sids:
        rows = (await session.execute(
            select(Card.name, Card.type_line, Card.oracle_text, Card.raw)
            .where(Card.scryfall_id.in_(sids))
        )).all()
        cards = [
            _CardInfo(name=name or "", type_line=type_line or "", oracle_text=oracle_text or "",
                      game_changer=bool((raw or {}).get("game_changer")))
            for name, type_line, oracle_text, raw in rows
        ]
    estimate = score_bracket(cards)
    estimate.override = deck.bracket_override
    return estimate
