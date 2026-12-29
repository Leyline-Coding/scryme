"""Unit tests for the Mana/Keyrune symbol renderers."""

from src.symbols import mana_symbols, set_symbol


def test_mana_basic_cost():
    out = str(mana_symbols("{2}{W}{U}"))
    assert 'class="ms ms-2 ms-cost"' in out
    assert 'class="ms ms-w ms-cost"' in out
    assert 'class="ms ms-u ms-cost"' in out


def test_mana_hybrid_phyrexian_and_specials():
    assert "ms-wu" in str(mana_symbols("{W/U}"))
    assert "ms-2w" in str(mana_symbols("{2/W}"))
    assert "ms-gp" in str(mana_symbols("{G/P}"))
    assert "ms-tap" in str(mana_symbols("{T}"))
    assert "ms-untap" in str(mana_symbols("{Q}"))


def test_mana_tooltip_single_symbol_wording():
    for token, tip in (("{W}", "One white mana"), ("{U}", "One blue mana"),
                       ("{2}", "2 generic mana"), ("{X}", "X generic mana"),
                       ("{T}", "Tap this permanent")):
        assert f'role="tooltip">{tip}</span>' in str(mana_symbols(token)), token


def test_mana_tooltip_hybrid_and_phyrexian_wording():
    # Wording verified against Scryfall's own tooltips on their card pages.
    for token, tip in (
        ("{U/R}", "One blue or red mana"),  # e.g. Abandon Attachments
        ("{W/U}", "One white or blue mana"),
        ("{2/W}", "Two generic mana or one white mana"),  # e.g. Advice from the Fae
        ("{R/P}", "One red mana or two life"),  # e.g. Act of Aggression
        ("{G/W/P}", "One green mana, one white mana, or two life"),  # Ajani, Sleeper Agent
        ("{W/U/P}", "One white mana, one blue mana, or two life"),
        ("{P}", "Pay two life instead of one mana"),
    ):
        assert f'role="tooltip">{tip}</span>' in str(mana_symbols(token)), token


def test_mana_tooltip_unknown_shape_falls_back_to_raw_label():
    assert 'role="tooltip">{Q}</span>' in str(mana_symbols("{Q}"))


def test_mana_hostile_hybrid_token_stays_literal():
    hostile = '{W/U"><img src=x onerror=alert(1)>}'
    out = str(mana_symbols(hostile))
    assert "<img" not in out and 'class="' not in out
    assert out == "{W/U&#34;&gt;&lt;img src=x onerror=alert(1)&gt;}"


def test_mana_preserves_and_escapes_surrounding_text():
    out = str(mana_symbols("Add {G}."))
    assert out.startswith("Add ")
    assert out.endswith(".")
    # Non-symbol HTML is escaped, not emitted raw.
    assert "&lt;b&gt;" in str(mana_symbols("a <b> {R}"))
    assert "<b>" not in str(mana_symbols("a <b> {R}"))


def test_mana_empty_and_plain():
    assert str(mana_symbols("")) == ""
    assert str(mana_symbols(None)) == ""
    assert str(mana_symbols("no symbols here")) == "no symbols here"


def test_set_symbol_rarity_and_unknown():
    out = str(set_symbol("MH2", "rare"))
    assert 'class="ss ss-mh2 ss-rare"' in out
    # Unknown rarity -> no rarity modifier class.
    assert 'class="ss ss-mh2" role="img"' in str(set_symbol("MH2", "bogus"))
    assert "ss-bogus" not in str(set_symbol("MH2", "bogus"))


def test_mana_token_cannot_break_out_of_the_class_attribute():
    hostile = '{W"><img src=x onerror=alert(1)>}'
    out = str(mana_symbols(hostile))
    # No element is opened by the token, and the class attribute is never written for it…
    assert "<img" not in out and "<i " not in out and 'class="' not in out
    # …it is shown as the literal (escaped) text instead.
    assert out == "{W&#34;&gt;&lt;img src=x onerror=alert(1)&gt;}"


def test_mana_only_real_symbol_shapes_become_icons():
    for token, cls in (("{W/U/P}", "wup"), ("{1000000}", "1000000"), ("{CHAOS}", "chaos"),
                       ("{½}", "half"), ("{∞}", "infinity"), ("{ X }", "x")):
        assert f'class="ms ms-{cls} ms-cost"' in str(mana_symbols(token)), token
    for token in ("{not a symbol}", "{a b}", "{w onmouseover=x}", "{" + "w" * 40 + "}", "{-}"):
        assert str(mana_symbols(token)) == token, token


def test_set_symbol_empty():
    assert str(set_symbol("")) == ""
    assert str(set_symbol(None)) == ""
