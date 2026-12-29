"""Coverage for src/search/compiler.py — field handlers, exercised through run_search
against a seeded card set (plus a couple direct-call edge cases the parser can't produce)."""

import uuid

import pytest
import pytest_asyncio
from src.models import Binder, Box, Card, CollectionCard, Deck, Location
from src.scryfall.mapping import card_to_columns
from src.search import SearchCombination, SearchError, SearchScope
from src.search.ast import Term
from src.search.compiler import compile_term
from src.search.engine import run_search

# ids for cards we attach collection stacks to
BOLT = str(uuid.uuid4())
NIV = str(uuid.uuid4())

_RAW = [
    {"id": str(uuid.uuid4()), "name": "Black Lotus", "set": "LEA", "collector_number": "232",
     "rarity": "rare", "cmc": 0, "type_line": "Artifact", "colors": [], "color_identity": [],
     "mana_cost": "{0}", "oracle_text": "Add three mana.", "released_at": "1993-08-05",
     "lang": "en", "layout": "normal", "artist": "Christopher Rush", "watermark": "set",
     "border_color": "black", "frame": "1993", "set_type": "core", "security_stamp": "oval",
     "games": ["paper"], "prices": {"usd": "9999.99"}, "promo": True, "game_changer": True,
     "legalities": {"vintage": "restricted"}},
    {"id": BOLT, "name": "Lightning Bolt", "set": "MH2", "collector_number": "122",
     "rarity": "uncommon", "cmc": 1, "type_line": "Instant", "colors": ["R"],
     "color_identity": ["R"], "mana_cost": "{R}", "oracle_text": "Deal 3 damage.",
     "released_at": "2021-06-18", "lang": "en", "layout": "normal", "artist": "Christopher Moeller",
     "games": ["paper", "mtgo"], "prices": {"usd": "2.50"},
     "legalities": {"modern": "legal"}},
    {"id": NIV, "name": "Niv-Mizzet, Parun", "set": "GRN", "collector_number": "192",
     "rarity": "mythic", "cmc": 6, "type_line": "Legendary Creature — Dragon Wizard",
     "colors": ["U", "R"], "color_identity": ["U", "R"], "mana_cost": "{U}{U}{R}{R}",
     "power": "5", "toughness": "5", "oracle_text": "Whenever a player draws a card...",
     "released_at": "2018-10-05", "lang": "en", "layout": "normal", "prices": {"usd": "5.00"},
     "legalities": {"modern": "legal"}},
    {"id": str(uuid.uuid4()), "name": "Llanowar Elves", "set": "M19", "collector_number": "314",
     "rarity": "common", "cmc": 1, "type_line": "Creature — Elf Druid", "colors": ["G"],
     "color_identity": ["G"], "mana_cost": "{G}", "power": "1", "toughness": "1",
     "oracle_text": "{T}: Add {G}.", "released_at": "2018-07-13", "lang": "ja",
     "layout": "normal", "prices": {"usd": "0.20"}},
    {"id": str(uuid.uuid4()), "name": "Nissa, Who Shakes the World", "set": "WAR",
     "collector_number": "169", "rarity": "mythic", "cmc": 5,
     "type_line": "Legendary Planeswalker — Nissa", "colors": ["G"], "color_identity": ["G"],
     "mana_cost": "{3}{G}{G}", "loyalty": "5", "oracle_text": "Whenever a Forest...",
     "released_at": "2019-05-03", "lang": "en", "layout": "normal", "prices": {}},
    {"id": str(uuid.uuid4()), "name": "Fire // Ice", "set": "APC", "collector_number": "128",
     "rarity": "uncommon", "cmc": 2, "type_line": "Instant // Instant", "colors": ["R", "U"],
     "color_identity": ["R", "U"], "layout": "split", "oracle_text": "Fire ... // Ice ...",
     "released_at": "2001-06-04", "lang": "en", "prices": {"usd": "1.00"}},
]

# Real cards covering the is:hybrid / is:phyrexian shapes: hybrid in the mana cost, hybrid
# in oracle text only, Phyrexian in oracle text only (a plain {X/P} is Phyrexian but NOT
# hybrid), a hybrid symbol on a face mana cost (modal_dfc), and a Phyrexian hybrid {G/W/P}
# that counts as both.
_HYBRID_RAW = [
    {"id": str(uuid.uuid4()), "name": "Puresight Merrow", "set": "shm",
     "collector_number": "146", "rarity": "uncommon", "cmc": 2,
     "type_line": "Creature — Merfolk Wizard", "colors": ["U", "W"],
     "color_identity": ["U", "W"], "mana_cost": "{W/U}{W/U}", "power": "2", "toughness": "2",
     "oracle_text": "{W/U}, {Q}: Look at the top card of your library. ...",
     "released_at": "2008-05-02", "lang": "en", "layout": "normal"},
    {"id": str(uuid.uuid4()), "name": "Aisha of Sparks and Smoke", "set": "slx",
     "collector_number": "12", "rarity": "rare", "cmc": 3,
     "type_line": "Legendary Creature — Human Warrior", "colors": ["R"],
     "color_identity": ["R", "W"], "mana_cost": "{1}{R}{R}", "power": "4", "toughness": "2",
     "oracle_text": "Prowess (...)\n{R/W}: Aisha of Sparks and Smoke gains first strike "
                    "until end of turn.\n...",
     "released_at": "2023-02-10", "lang": "en", "layout": "normal", "keywords": ["Prowess"]},
    {"id": str(uuid.uuid4()), "name": "Blinding Souleater", "set": "mm2",
     "collector_number": "202", "rarity": "common", "cmc": 3,
     "type_line": "Artifact Creature — Phyrexian Cleric", "colors": [],
     "color_identity": ["W"], "mana_cost": "{3}", "power": "1", "toughness": "3",
     "oracle_text": "{W/P}, {T}: Tap target creature. ({W/P} can be paid with either {W} "
                    "or 2 life.)",
     "released_at": "2015-05-22", "lang": "en", "layout": "normal"},
    {"id": str(uuid.uuid4()), "name": "Drowner of Truth // Drowned Jungle", "set": "mh3",
     "collector_number": "253", "rarity": "uncommon", "cmc": 7,
     "type_line": "Creature — Eldrazi // Land", "color_identity": ["G", "U"],
     "released_at": "2024-06-14", "lang": "en", "layout": "modal_dfc",
     "card_faces": [
         {"name": "Drowner of Truth", "mana_cost": "{5}{G/U}{G/U}",
          "oracle_text": "Devoid (...)\nWhen you cast this spell, if {C} was spent to cast "
                         "it, ...",
          "type_line": "Creature — Eldrazi"},
         {"name": "Drowned Jungle", "oracle_text": "This land enters tapped.\n{T}: Add {G} "
                          "or {U}.",
          "type_line": "Land"},
     ]},
    {"id": str(uuid.uuid4()), "name": "Ajani, Sleeper Agent", "set": "dmu",
     "collector_number": "192", "rarity": "mythic", "cmc": 4,
     "type_line": "Legendary Planeswalker — Ajani", "colors": ["G", "W"],
     "color_identity": ["G", "W"], "mana_cost": "{1}{G}{G/W/P}{W}", "loyalty": "4",
     "oracle_text": "Compleated ({G/W/P} can be paid with {G}, {W}, or 2 life. ...)\n+1: ...",
     "released_at": "2022-09-09", "lang": "en", "layout": "normal",
     "keywords": ["Compleated"]},
]


async def _names(session, query, scope=SearchScope.ALL):
    result = await run_search(session, query, scope=scope, page_size=100)
    return {c.name for result in result.results for c,ccs in result}


@pytest_asyncio.fixture
async def seeded(session):
    b = Box(name="Box A")
    session.add(b)
    await session.flush()
    loc = Location(type='box', foreign_id=b.id)
    session.add(loc)
    await session.flush()
    for raw in _RAW:
        session.add(Card(**card_to_columns(raw)))
    # Owned stacks: a foil Bolt with a tag + location; a graded Niv.
    session.add(CollectionCard(scryfall_id=BOLT, quantity=1, finish="foil",
                               tags=["for-trade"], location=loc.id))
    session.add(CollectionCard(scryfall_id=NIV, quantity=1, finish="normal",
                               grade_company="PSA", grade="10"))
    await session.commit()
    return _RAW


@pytest_asyncio.fixture
async def hybrid_seeded(session):
    for raw in _HYBRID_RAW:
        session.add(Card(**card_to_columns(raw)))
    await session.commit()
    return _HYBRID_RAW


# --- raw-JSON string handlers ---------------------------------------------

@pytest.mark.asyncio
async def test_artist_and_watermark(seeded, session):
    assert await _names(session, "a:rush") == {"Black Lotus"}
    assert await _names(session, "wm:set") == {"Black Lotus"}


@pytest.mark.asyncio
async def test_border_frame_settype_stamp(seeded, session):
    assert await _names(session, "border:black") == {"Black Lotus"}
    assert await _names(session, "frame:1993") == {"Black Lotus"}
    assert await _names(session, "st:core") == {"Black Lotus"}
    assert await _names(session, "stamp:oval") == {"Black Lotus"}


@pytest.mark.asyncio
async def test_game_and_boolean_flag(seeded, session):
    assert await _names(session, "game:mtgo") == {"Lightning Bolt"}
    assert await _names(session, "is:promo") == {"Black Lotus"}
    # is:gamechanger is aliased to Scryfall's raw ``game_changer`` flag (#159).
    assert await _names(session, "is:gamechanger") == {"Black Lotus"}
    assert await _names(session, "is:game-changer") == {"Black Lotus"}


# --- mana / colors ---------------------------------------------------------

@pytest.mark.asyncio
async def test_mana_symbols(seeded, session):
    assert await _names(session, "m:{U}{R}") == {"Niv-Mizzet, Parun"}
    assert await _names(session, "m:R") == {"Lightning Bolt", "Niv-Mizzet, Parun"}


@pytest.mark.asyncio
async def test_color_operator_branches(seeded, session):
    assert await _names(session, "c=r") == {"Lightning Bolt"}
    assert "Lightning Bolt" not in await _names(session, "c!=r")
    # <= : subset of {R} -> colorless + mono-red
    assert await _names(session, "c<=r") == {"Black Lotus", "Lightning Bolt"}
    # > : contains R and more than 1 color
    assert await _names(session, "c>r") == {"Niv-Mizzet, Parun", "Fire // Ice"}
    # < : proper subset of {W,U,R}
    assert "Lightning Bolt" in await _names(session, "c<wur")
    assert await _names(session, "c:c") == {"Black Lotus"}  # colorless special
    assert "Niv-Mizzet, Parun" in await _names(session, "c:m")  # multicolor special


@pytest.mark.asyncio
async def test_bad_color_raises(seeded, session):
    with pytest.raises(SearchError):
        await run_search(session, "c:xyz", scope=SearchScope.ALL)


# --- numeric / rarity / set fields ----------------------------------------

@pytest.mark.asyncio
async def test_loyalty(seeded, session):
    assert await _names(session, "loy>=5") == {"Nissa, Who Shakes the World"}


@pytest.mark.asyncio
async def test_rarity_variants(seeded, session):
    with pytest.raises(SearchError):
        await run_search(session, "r:foobar", scope=SearchScope.ALL)
    assert "Llanowar Elves" not in await _names(session, "r!=common")


@pytest.mark.asyncio
async def test_cn_lang_layout(seeded, session):
    assert "Black Lotus" not in await _names(session, "cn!=232")
    assert await _names(session, "lang:ja") == {"Llanowar Elves"}
    assert await _names(session, "layout:split") == {"Fire // Ice"}


# --- collection-backed handlers -------------------------------------------

@pytest.mark.asyncio
async def test_tag_location_and_owned_finish(seeded, session):
    # An etched copy of Niv, to check the foil/etched relationship.
    session.add(CollectionCard(scryfall_id=NIV, quantity=1, finish="etched"))
    await session.commit()
    assert await _names(session, "tag:for-trade") == {"Lightning Bolt"}
    assert await _names(session, 'loc:"box:Box A"') == {"Lightning Bolt"}
    # Etched is a kind of foil: is:foil includes etched copies, is:etched stays strict.
    assert await _names(session, "is:foil") == {"Lightning Bolt", "Niv-Mizzet, Parun"}
    assert await _names(session, "is:etched") == {"Niv-Mizzet, Parun"}


@pytest_asyncio.fixture
async def filed_seeded(session):
    """A binder, a box and a deck, each holding one different owned card."""
    binder = Binder(name="Alpha Binders")
    box = Box(name="Bulk Box")
    deck = Deck(name="Explosive Goblins")
    session.add_all([binder, box, deck])
    await session.flush()
    loc_ids = {}
    for type_name, place in (("binder", binder), ("box", box), ("deck", deck)):
        loc = Location(type=type_name, foreign_id=place.id)
        session.add(loc)
        await session.flush()
        loc_ids[type_name] = loc.id
    for raw in _RAW[:3]:  # Black Lotus, Lightning Bolt, Niv-Mizzet, Parun
        session.add(Card(**card_to_columns(raw)))
    session.add(CollectionCard(scryfall_id=str(_RAW[0]["id"]), quantity=1,
                               location=loc_ids["box"]))
    session.add(CollectionCard(scryfall_id=BOLT, quantity=2, location=loc_ids["binder"]))
    session.add(CollectionCard(scryfall_id=NIV, quantity=1, location=loc_ids["deck"]))
    await session.commit()
    return loc_ids


@pytest.mark.asyncio
async def test_location_kind_filter(filed_seeded, session):
    # A bare kind matches cards filed in *any* place of that kind — not a place named that kind.
    assert await _names(session, "loc:binder") == {"Lightning Bolt"}
    assert await _names(session, 'loc:"box"') == {"Black Lotus"}
    assert await _names(session, "loc:deck") == {"Niv-Mizzet, Parun"}
    assert await _names(session, "loc:BOX") == {"Black Lotus"}  # kinds are case-insensitive
    # The named forms still narrow within a kind, and stay kind-specific.
    assert await _names(session, 'loc:"binder:Alpha Binders"') == {"Lightning Bolt"}
    assert await _names(session, 'loc:"binder:Bulk Box"') == set()
    # Negation composes with the kind form.
    assert "Lightning Bolt" not in await _names(session, "-loc:binder")
    # Distinct mode compiles the term against the joined stack rows directly (pair_mode).
    result = await run_search(session, "loc:binder", scope=SearchScope.COLLECTION,
                              combined_by=SearchCombination.DISTINCT)
    assert {
        c.name for group in result.results for c, ccs in group for cc in ccs if cc is not None
    } == {"Lightning Bolt"}


@pytest.mark.asyncio
async def test_is_layout_and_graded(seeded, session):
    assert await _names(session, "is:split") == {"Fire // Ice"}
    assert await _names(session, "is:graded") == {"Niv-Mizzet, Parun"}


@pytest.mark.asyncio
async def test_is_hybrid_and_phyrexian(hybrid_seeded, session):
    # is:hybrid scans the mana cost AND the oracle text; face costs count too.
    assert await _names(session, "is:hybrid") == {
        "Puresight Merrow", "Aisha of Sparks and Smoke",
        "Drowner of Truth // Drowned Jungle", "Ajani, Sleeper Agent"}
    # A plain {X/P} is Phyrexian but NOT hybrid; a Phyrexian hybrid {G/W/P} is both.
    assert await _names(session, "is:phyrexian") == {
        "Blinding Souleater", "Ajani, Sleeper Agent"}


# --- year / date -----------------------------------------------------------

@pytest.mark.asyncio
async def test_date_filter_and_errors(seeded, session):
    assert await _names(session, "date>=2020-01-01") == {"Lightning Bolt"}
    with pytest.raises(SearchError):
        await run_search(session, "date:not-a-date", scope=SearchScope.ALL)
    with pytest.raises(SearchError):
        await run_search(session, "year:abcd", scope=SearchScope.ALL)


# --- text fields, numeric fields, boolean combination ---------------------

@pytest.mark.asyncio
async def test_name_oracle_type_and_regex(seeded, session):
    assert await _names(session, "goblin OR lotus") == {"Black Lotus"}  # bare name
    assert "Niv-Mizzet, Parun" in await _names(session, "o:draws")
    assert await _names(session, "t:planeswalker") == {"Nissa, Who Shakes the World"}
    assert "Black Lotus" in await _names(session, "o:/add three/")  # oracle regex


@pytest.mark.asyncio
async def test_identity_power_toughness(seeded, session):
    assert "Lightning Bolt" in await _names(session, "id:r")
    assert await _names(session, "pow>=5") == {"Niv-Mizzet, Parun"}
    assert await _names(session, "tou<=1") == {"Llanowar Elves"}


@pytest.mark.asyncio
async def test_color_ge_and_exact_colon(seeded, session):
    assert await _names(session, "c>=r") == {
        "Lightning Bolt", "Niv-Mizzet, Parun", "Fire // Ice"}


@pytest.mark.asyncio
async def test_rarity_set_keyword_format(seeded, session):
    assert await _names(session, "r:mythic") == {
        "Niv-Mizzet, Parun", "Nissa, Who Shakes the World"}
    assert "Black Lotus" in await _names(session, "r>=rare")
    assert await _names(session, "s:lea") == {"Black Lotus"}
    assert await _names(session, "kw:flying") == set()  # handler runs, no matches
    assert "Lightning Bolt" in await _names(session, "f:modern")


@pytest.mark.asyncio
async def test_price_year_and_bad_number(seeded, session):
    assert await _names(session, "usd>=9000") == {"Black Lotus"}
    assert await _names(session, "year>=2020") == {"Lightning Bolt"}
    with pytest.raises(SearchError):
        await run_search(session, "mv>=abc", scope=SearchScope.ALL)


@pytest.mark.asyncio
async def test_boolean_and_or_not(seeded, session):
    assert await _names(session, "t:instant OR t:artifact") == {
        "Black Lotus", "Lightning Bolt", "Fire // Ice"}
    assert await _names(session, "c:r t:creature") == {"Niv-Mizzet, Parun"}
    assert "Lightning Bolt" not in await _names(session, "-t:instant")


# --- compile_term guards (not reachable via the parser) --------------------

def test_regex_on_non_text_field_rejected():
    # "c:/r/" parses to a regex Term on the color field -> compile_term rejects it.
    with pytest.raises(SearchError):
        compile_term(Term(field="color", op="~", value="r", regex=True))


def test_comparator_rejects_unknown_operator():
    # A numeric field with a non-comparison operator hits _comparator's guard.
    with pytest.raises(SearchError):
        compile_term(Term(field="mv", op="~", value="3", regex=False))
