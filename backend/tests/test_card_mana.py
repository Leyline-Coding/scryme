"""Card helpers behind the deck mana charts: cost parsing and mana-source detection."""

import pytest
from src.models import Card
from src.scryfall.mapping import card_to_columns

from tests.newcode_helpers import raw_card


def _card(**over) -> Card:
    return Card(**card_to_columns(raw_card(**over)))


@pytest.mark.parametrize(("cost", "expected"), [
    ("{2}{G}{G}", {"C": 2, "G": 2}),
    ("{X}{R}", {"R": 1}),                     # X is ignored
    ("{G/U}{2/W}", {"G": 1, "U": 1, "C": 2, "W": 1}),   # hybrid and twobrid
    ("", {}),
])
def test_parse_mana_cost(cost, expected):
    assert _card(mana_cost=cost).parse_mana_cost() == expected


def test_simple_price_prefers_the_matching_finish():
    card = _card(prices={"usd": "1.50", "usd_foil": "4.00"})
    assert card.simple_price() == 1.5
    assert card.simple_price("foil") == 4.0
    assert _card(prices={"usd": None, "usd_foil": None}).simple_price() is None


def test_a_card_without_rules_text_makes_no_mana():
    card = _card(oracle_text="")
    assert card.parse_mana_sources() == []
    assert card.get_mana_sources() == {}
    assert card.get_combined_mana_sources() == {}


def test_a_basic_style_source_makes_one_colour():
    card = _card(type_line="Land", oracle_text="{T}: Add {G}.")
    assert card.parse_mana_sources() == [{"G": 1}]
    assert card.get_mana_sources() == {"W": 0, "U": 0, "B": 0, "R": 0, "G": 1, "C": 0}
    assert card.get_combined_mana_sources() == {"G": 1}


def test_a_colourless_source_falls_back_to_c():
    card = _card(oracle_text="{T}: Add {C}{C}.")
    assert card.get_mana_sources()["C"] == 2
    assert card.get_combined_mana_sources() == {"C": 2}


def test_a_choice_of_colours_is_shared_mana_plus_any_surplus():
    card = _card(type_line="Land", oracle_text="{T}: Add {R}{R} or {G}.")
    assert card.parse_mana_sources() == [{"R": 2}, {"G": 1}]
    sources = card.get_mana_sources()
    assert (sources["R"], sources["G"], sources["U"]) == (2, 1, 0)
    assert card.get_combined_mana_sources() == {"M": 1, "R": 1}


@pytest.mark.parametrize(("text", "amount"), [
    ("{T}: Add one mana of any color.", 1),
    ("{T}: Add two mana of any one color.", 2),
    ("{T}: Add 3 mana of any color.", 3),
    ("{T}: Add X mana of any color.", 1),     # an unknown amount counts as one
])
def test_any_colour_mana_counts_towards_every_colour(text, amount):
    card = _card(oracle_text=text)
    assert card.parse_mana_sources() == [{"M": amount}]
    sources = card.get_mana_sources()
    assert sources["W"] == sources["G"] == amount
    assert sources["C"] == 0
    assert card.get_combined_mana_sources() == {"M": amount}


def test_a_repeated_clause_is_reported_once():
    card = _card(oracle_text="{T}: Add {G}.\n{T}: Add {G}.\n"
                             "{T}: Add one mana of any color.\n{T}: Add one mana of any color.")
    assert card.parse_mana_sources() == [{"M": 1}, {"G": 1}] or \
        card.parse_mana_sources() == [{"G": 1}, {"M": 1}]


def test_spell_mana_is_counted_only_on_request():
    ritual = _card(type_line="Instant", oracle_text="Add {B}{B}{B}.")
    assert ritual.parse_mana_sources() == []
    assert ritual.parse_mana_sources(include_mana_generated_by_spells=True) == [{"B": 3}]


def test_scryfall_produced_mana_fills_in_what_the_text_does_not_say():
    card = _card(type_line="Land", oracle_text="{T}: Add {G}{G}.", produced_mana=["G", "W"])
    assert card.parse_mana_sources() == [{"G": 2}, {"W": 1}]
