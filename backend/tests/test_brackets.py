"""Commander bracket estimator tests (#159)."""

import uuid

import pytest
from src.brackets import (
    BRACKET_LABELS,
    BracketEstimate,
    Signal,
    _CardInfo,
    estimate_bracket,
    normalize_bracket,
    score_bracket,
)
from src.config import get_settings
from src.decks import create_deck
from src.models import Card, CollectionCard
from src.scryfall.mapping import card_to_columns


def _ci(name, type_line="Creature", oracle_text="", game_changer=False):
    return _CardInfo(name=name, type_line=type_line, oracle_text=oracle_text,
                     game_changer=game_changer)


def _commander(cards):
    """Prepend a legendary creature so the estimate registers as a Commander deck."""
    return [_ci("Some General", "Legendary Creature — Human", "")] + list(cards)


def test_vanilla_precon_is_bracket_2():
    est = score_bracket(_commander([_ci("Grizzly Bears"),
                                    _ci("Divination", oracle_text="Draw two cards.")]))
    assert est.is_commander is True
    assert est.bracket == 2
    assert est.label == BRACKET_LABELS[2]
    assert est.signals == []


def test_game_changers_set_the_floor():
    one = score_bracket(_commander([_ci("Rhystic Study", game_changer=True)]))
    assert one.bracket == 3  # Clash allows up to three
    three = score_bracket(_commander([_ci(f"GC {i}", game_changer=True) for i in range(3)]))
    assert three.bracket == 3
    four = score_bracket(_commander([_ci(f"GC {i}", game_changer=True) for i in range(4)]))
    assert four.bracket == 4  # more than three needs High-Power
    six = score_bracket(_commander([_ci(f"GC {i}", game_changer=True) for i in range(6)]))
    assert six.bracket == 4  # High-Power allows up to six
    seven = score_bracket(_commander([_ci(f"GC {i}", game_changer=True) for i in range(7)]))
    assert seven.bracket == 5  # beyond six only Unlimited is left
    assert "Game Changers" in [s.label for s in seven.signals]


def test_a_fast_mana_game_changer_is_not_allowed_in_clash():
    est = score_bracket(_commander([_ci("Mana Vault", "Artifact", game_changer=True)]))
    assert est.bracket == 4
    fast = next(s for s in est.signals if s.label == "Fast-mana Game Changers")
    assert fast.detail == "1: Mana Vault"
    # The category is known by name, so it counts even if the card data predates its listing.
    stale = score_bracket(_commander([_ci("Mox Opal", "Artifact")]))
    assert stale.bracket == 4
    assert any(s.label == "Game Changers" and "Mox Opal" in s.detail for s in stale.signals)


def test_high_power_allows_three_fast_mana_game_changers():
    names = ["Mana Vault", "Chrome Mox", "Mox Diamond", "Ancient Tomb"]
    three = score_bracket(_commander([_ci(n, game_changer=True) for n in names[:3]]))
    assert three.bracket == 4
    four = score_bracket(_commander([_ci(n, game_changer=True) for n in names]))
    assert four.bracket == 5
    # Three fast plus three others is exactly High-Power's limit.
    full = score_bracket(_commander(
        [_ci(n, game_changer=True) for n in names[:3]]
        + [_ci(f"GC {i}", game_changer=True) for i in range(3)]))
    assert full.bracket == 4


def test_mass_land_denial_means_unlimited():
    est = score_bracket(_commander([_ci("Armageddon", "Sorcery", "Destroy all lands.")]))
    assert est.bracket == 5  # no bracket below Unlimited allows it
    assert any(s.label == "Mass land denial" for s in est.signals)
    # Text signal alone also trips it (unknown name, MLD wording).
    text_only = score_bracket(_commander([_ci("Homebrew Wrath", "Sorcery", "Destroy all lands.")]))
    assert text_only.bracket == 5


def test_more_than_one_extra_turn_card_means_high_power():
    single = score_bracket(_commander([_ci("Time Warp", "Sorcery",
                                            "Take an extra turn after this one.")]))
    assert single.bracket == 2  # one extra-turn card is fine in any bracket
    assert any(s.label == "Extra turns" for s in single.signals)
    chain = score_bracket(_commander([
        _ci("Time Warp", "Sorcery", "Take an extra turn after this one."),
        _ci("Temporal Manipulation", "Sorcery", "Take an extra turn after this one."),
    ]))
    assert chain.bracket == 4
    assert any(s.label == "Multiple extra turns" for s in chain.signals)


def test_combo_pair_needs_both_halves():
    one = score_bracket(_commander([_ci("Thassa's Oracle")]))
    assert one.bracket == 2  # only one combo piece present
    both = score_bracket(_commander([_ci("Thassa's Oracle"),
                                     _ci("Demonic Consultation", oracle_text="")]))
    assert both.bracket == 4  # two-card combos are not allowed in brackets 1-3
    combo_sig = next(s for s in both.signals if s.label == "Possible two-card combo")
    assert "Thassa's Oracle + Demonic Consultation" in combo_sig.detail


def test_other_fast_mana_and_tutors_bump_to_three():
    fast = score_bracket(_commander([_ci("Dark Ritual"), _ci("Lotus Petal")]))
    assert fast.bracket == 3  # >=2 unlisted fast-mana cards nudge a baseline deck up
    assert any(s.label == "Other fast mana" for s in fast.signals)
    tutors = score_bracket(_commander([
        _ci(f"Tutor {i}", "Sorcery", "Search your library for a card, then shuffle.")
        for i in range(3)
    ]))
    assert tutors.bracket == 3  # >=3 tutors nudges up
    assert any(s.label == "Tutors" for s in tutors.signals)
    # Sol Ring is intentionally not fast mana, and a lone tutor doesn't bump.
    lone = score_bracket(_commander([
        _ci("Sol Ring", "Artifact", "Add {C}{C}."),
        _ci("Demonic Tutor", "Sorcery", "Search your library for a card, then shuffle."),
    ]))
    assert lone.bracket == 2


def test_land_fetch_is_not_a_tutor():
    est = score_bracket(_commander([
        _ci("Evolving Wilds", "Land", "Search your library for a basic land card."),
        _ci("Farseek", "Sorcery", "Search your library for a Plains or Island card."),
    ]))
    assert not any(s.label == "Tutors" for s in est.signals)
    assert est.bracket == 2


def test_non_commander_deck_is_flagged():
    est = score_bracket([_ci("Lightning Bolt", "Instant", "Deal 3 damage.")])
    assert est.is_commander is False


def test_planeswalker_commander_detected_via_text():
    est = score_bracket([
        _ci("The Wandering Emperor", "Legendary Planeswalker — The Wandering Emperor",
            "The Wandering Emperor can be your commander."),
    ])
    assert est.is_commander is True


def test_the_strictest_signal_wins():
    loaded = score_bracket(_commander(
        [_ci(f"GC {i}", game_changer=True) for i in range(2)]
        + [_ci("Armageddon", "Sorcery", "Destroy all lands.")]
        + [_ci("Dark Ritual")]
    ))
    assert loaded.bracket == 5
    assert loaded.label == "Unlimited"


def test_bracket_names_follow_the_december_2026_update():
    assert BRACKET_LABELS == {1: "Exhibition", 2: "Battlecruiser", 3: "Clash",
                              4: "High-Power", 5: "Unlimited"}


def test_signal_is_a_dataclass_with_weight():
    s = Signal("Game Changers", "1: Rhystic Study", 2)
    assert (s.label, s.detail, s.weight) == ("Game Changers", "1: Rhystic Study", 2)


async def _seed(session, raw_overrides):
    """Insert cards from raw dicts and own one copy of each; return them by name."""
    cards = {}
    for raw in raw_overrides:
        c = Card(**card_to_columns(raw))
        session.add(c)
        cards[raw["name"]] = c
    await session.flush()
    for c in cards.values():
        session.add(CollectionCard(scryfall_id=c.scryfall_id, quantity=1))
    await session.commit()
    return cards


def _raw(name, type_line, oracle_text="", game_changer=False, **extra):
    base = {"id": str(uuid.uuid4()), "oracle_id": str(uuid.uuid4()), "name": name,
            "set": "TST", "collector_number": "1", "type_line": type_line,
            "oracle_text": oracle_text, "color_identity": ["U"], "cmc": 2,
            "legalities": {"commander": "legal"}}
    if game_changer:
        base["game_changer"] = True
    base.update(extra)
    return base


@pytest.mark.asyncio
async def test_estimate_bracket_reads_game_changer_from_raw(session):
    await _seed(session, [
        _raw("Some General", "Legendary Creature — Merfolk"),
        _raw("Rhystic Study", "Enchantment", "Whenever an opponent casts a spell...",
             game_changer=True),
    ])
    deck = await create_deck(session, "EDH", "1 Some General\n1 Rhystic Study")
    est = await estimate_bracket(session, deck)
    assert est.is_commander is True
    assert est.bracket == 3
    assert any(s.label == "Game Changers" for s in est.signals)


@pytest.mark.asyncio
async def test_estimate_bracket_empty_deck(session):
    deck = await create_deck(session, "Empty", "")
    est = await estimate_bracket(session, deck)
    assert est.is_commander is False
    assert est.bracket == 2


@pytest.mark.asyncio
async def test_deck_page_shows_bracket_for_commander(client, session):
    await _seed(session, [
        _raw("Kenrith, the Returned King", "Legendary Creature — Human Noble"),
        _raw("Armageddon", "Sorcery", "Destroy all lands.", color_identity=["W"]),
    ])
    deck = await create_deck(session, "EDH",
                             "1 Kenrith, the Returned King\n1 Armageddon")
    resp = await client.get(f"/decks/{deck.id}")
    assert resp.status_code == 200
    assert "Commander bracket" in resp.text
    assert "Mass land denial" in resp.text


# --- manual bracket override (#159) ------------------------------------------

def test_normalize_bracket():
    assert normalize_bracket("3") == 3
    assert normalize_bracket(5) == 5
    assert normalize_bracket("9") is None   # out of range
    assert normalize_bracket("") is None    # clear
    assert normalize_bracket("x") is None
    assert normalize_bracket(None) is None


def test_estimate_effective_and_labels():
    est = BracketEstimate(bracket=2, label="Battlecruiser")
    assert est.effective == 2 and est.effective_label == "Battlecruiser"
    assert est.is_overridden is False
    est.override = 5
    assert est.effective == 5 and est.effective_label == "Unlimited"
    assert est.is_overridden is True


@pytest.mark.asyncio
async def test_estimate_bracket_applies_override(session):
    await _seed(session, [_raw("Some General", "Legendary Creature — Merfolk")])
    deck = await create_deck(session, "EDH", "1 Some General")
    deck.bracket_override = 5
    await session.commit()
    est = await estimate_bracket(session, deck)
    assert est.bracket == 2 and est.override == 5 and est.effective == 5


@pytest.mark.asyncio
async def test_set_bracket_route_override_and_clear(client, session):
    await _seed(session, [_raw("Some General", "Legendary Creature — Merfolk")])
    deck = await create_deck(session, "EDH", "1 Some General")

    # Set a manual bracket -> panel shows it, marks it manual, and keeps the estimate for reference.
    resp = await client.post(f"/decks/{deck.id}/bracket", data={"bracket": "5"})
    assert resp.status_code == 200
    assert "Unlimited" in resp.text and ">manual</span>" in resp.text and "Estimated 2" in resp.text
    await session.refresh(deck)
    assert deck.bracket_override == 5

    # Clearing (blank) reverts to the estimate.
    resp = await client.post(f"/decks/{deck.id}/bracket", data={"bracket": ""})
    assert resp.status_code == 200
    assert ">manual</span>" not in resp.text
    await session.refresh(deck)
    assert deck.bracket_override is None

    # Out-of-range values clear rather than store garbage.
    await client.post(f"/decks/{deck.id}/bracket", data={"bracket": "9"})
    await session.refresh(deck)
    assert deck.bracket_override is None

    assert (await client.post("/decks/99999/bracket", data={"bracket": "3"})).status_code == 404


@pytest.mark.asyncio
async def test_set_bracket_read_only(client, session, monkeypatch):
    await _seed(session, [_raw("Some General", "Legendary Creature — Merfolk")])
    deck = await create_deck(session, "EDH", "1 Some General")
    monkeypatch.setattr(get_settings(), "read_only", True)
    assert (await client.post(f"/decks/{deck.id}/bracket",
                              data={"bracket": "3"})).status_code == 403


@pytest.mark.asyncio
async def test_deck_page_shows_override_control(client, session):
    await _seed(session, [_raw("Some General", "Legendary Creature — Merfolk")])
    deck = await create_deck(session, "EDH", "1 Some General")
    resp = await client.get(f"/decks/{deck.id}")
    assert 'id="br-set"' in resp.text  # the manual-set dropdown renders on the deck page


@pytest.mark.asyncio
async def test_deck_page_hides_bracket_for_non_commander(client, session):
    await _seed(session, [_raw("Lightning Bolt", "Instant", "Deal 3 damage.",
                               color_identity=["R"])])
    deck = await create_deck(session, "Burn", "1 Lightning Bolt")
    resp = await client.get(f"/decks/{deck.id}")
    assert resp.status_code == 200
    assert "Commander bracket" not in resp.text


@pytest.mark.asyncio
async def test_deck_page_shows_bracket_when_commander_format_selected(client, session):
    # No legendary creature, but the user asserts Commander via the legality dropdown.
    await _seed(session, [_raw("Sol Ring", "Artifact", "Add {C}{C}.", color_identity=[])])
    deck = await create_deck(session, "Pile", "1 Sol Ring")
    resp = await client.get(f"/decks/{deck.id}?format=commander")
    assert resp.status_code == 200
    assert "Commander bracket" in resp.text
