# Decks

Decks are named lists of cards you compare against your collection to answer **"what am I
missing?"** — and to check **format legality**.

Open **Decks** from the header (or `/decks`).

## Creating a deck

Click **+ New deck**, give it a name, and paste a plain decklist:

```
4 Lightning Bolt
4 Monastery Swiftspear
20 Mountain

Sideboard
2 Smash to Smithereens
```

- One card per line: `4 Lightning Bolt` (or `4x Lightning Bolt`).
- A `Sideboard` line starts the sideboard; an `SB:` prefix marks a single sideboard line.
- A trailing printing hint like `(MH2) 122` selects that **exact printing**, and a trailing
  `*F*` / `*E*` marks the copy **foil** / **etched**.
- `#` / `//` lines are treated as comments.

Each line is resolved to a card — preferring a printing you **own** (so the image and price match
your copy), then a **tournament-legal** printing, then the most recent. That ordering keeps a line
from silently landing on an art-series or oversized variant. Lines that don't match a known card
are kept and flagged as **unrecognized**. You can change the printing per card afterward — see
[Printings, language & proxies](#printings-language-proxies).

### Do you own these cards?

Both the paste and URL import forms ask whether you own the deck:

- **Not owned** (default) — just create the deck; your collection is untouched.
- **Fully owned** — every matched card is added to your collection at the deck's quantity, so
  coverage reads complete right away.
- **Partially owned** — you get a checklist of the deck's cards (all ticked by default); untick the
  ones you don't have, and only the ticked cards are added to your collection.

Unrecognized lines can't be added (there's no card to add), and adding is disabled on the read-only
demo.

### Import a whole profile

Got a lot of decks on Moxfield or Archidekt? Use **Import from a profile** on the New deck page
instead of pasting one link at a time:

1. Pick the site, then enter a **username** (or paste a profile URL like
   `moxfield.com/users/yourname` — the URL wins over the dropdown).
2. scryme lists that user's **public** decks — name, format, and card count.
3. Tick the ones you want (there's a select all / none), then **Import selected**.

Ownership applies to the whole batch — **Not owned** or **Fully owned**. (*Partially owned* is
per-deck, since it needs a per-card checklist, so it isn't offered for a bulk import.)

Private and unlisted decks are skipped, the list is capped at the first ~60 decks, and any deck that
can't be fetched is skipped rather than failing the whole batch.

## Ownership coverage

The deck page shows how complete the deck is against your collection:

- **% owned** and an owned / total card count.
- **Missing** cards (total and distinct) and an **estimated cost to complete** (USD).
- Per card: how many you own versus how many the deck needs. Ownership is matched by the card's
  oracle identity, so **any printing you own counts** — a deck calling for a new printing is
  satisfied by an old one you already have.

## Legality

Pick a format from the **Legality** dropdown (Standard, Pioneer, Modern, Legacy, Vintage,
Commander, Pauper, Brawl, Historic, Oathbreaker). scryme reports:

- **✓ Legal** in the chosen format, or
- the number of cards that are **not legal** (banned or not in the format), with each offending
  card badged, or
- **can't confirm** when the deck still has unrecognized lines.

`restricted` cards (e.g. in Vintage) count as legal.

## Commander bracket estimate

For **Commander** decks (any deck that runs a legendary creature that can be your commander), the
deck page shows an estimated **bracket** on WotC's 1–5 scale — **1 Exhibition · 2 Battlecruiser ·
3 Clash · 4 High-Power · 5 Unlimited** — so you can sanity-check "is my precon a 2 or a 3?". The
names and rules are those of the Commander Brackets beta update of 14 December 2026, which merged
the old Optimized and cEDH brackets into Unlimited and added High-Power below it.

It's a transparent **heuristic**, not an official rating. Each bracket is defined by what it does
not allow, so the estimate is the lowest bracket whose limits the deck stays inside, and every
signal that raised it is listed underneath:

- **Game Changers** — cards on Scryfall's official Game Changers list. Brackets 1 and 2 allow none.
  Clash (3) allows up to three, none of them fast mana. High-Power (4) allows up to six, at most
  three of them fast mana. More than that is Unlimited (5).
- **Fast-mana Game Changers** — the list's twelve "Permanent Fast Mana" cards (Ancient Tomb, Chrome
  Mox, Gaea's Cradle, Gemstone Caverns, Grim Monolith, Lion's Eye Diamond, Mana Vault, Mishra's
  Workshop, Mox Amber, Mox Diamond, Mox Opal, Serra's Sanctum). One is enough for High-Power (4).
- **Known two-card combos** and **more than one extra-turn card** each mean at least High-Power (4).
  A single extra-turn card is fine in any bracket.
- **Mass land denial** is not allowed below Unlimited (5).
- **Other fast mana** (rituals, Lotus Petal…) and **unconditional tutors** are not restricted by the
  rules; they are density signals that nudge a baseline deck up to Clash (3). Sol Ring belongs in
  every Commander deck, so it doesn't count.

The rules cannot see intent. A deck inside High-Power's limits may still be built to win at any
cost, so a 4 is shown as "4+"; and telling Exhibition (1) from Battlecruiser (2) is a matter of
theme, so the estimate never goes below 2. You can also search your collection for Game Changers
with **`is:gamechanger`**. The list itself comes from Scryfall, so it updates with your card data.

**Set it yourself.** If you disagree with the estimate, pick a bracket (1–5) from the **Set**
dropdown on the panel. A manual bracket is badged **manual** and still shows the computed estimate
underneath for reference; choose *— use estimate —* to clear it. A bracket you set before this
update keeps its number: an old 4 (Optimized) or 5 (cEDH) both correspond to Unlimited (5) now, so
review decks you had set to 4.

Legality is judged by the **card**, not the specific printing shown. Some printings — art-series
cards, tokens, gold-bordered World Championship / Collector's Edition cards, oversized and acorn
cards — are marked *not legal in every format* by Scryfall. scryme looks past those to a real
printing of the same card, so a legal staple is never flagged just because of the printing (or a
proxy) you're running.

## Printings, language & proxies

Each card line shows the printing it represents as **`SET·NUMBER·LANG`** (e.g. `CMM·942·EN`) —
the set code, collector number, and language. The printing follows what's in your collection when
you own the card, otherwise a tournament-legal one.

Click the **✎** on a line to change it (hidden on the read-only demo):

- **Printing** — pick any printing of that card. Non-standard variants are tagged *non-standard* in
  the list, but they're always available if that's what you run.
- **Language** — the language you play the card in, defaulting to **English**. Because scryme's card
  database is English-only per printing, the language is recorded on the deck line for reference
  (prices stay the English printing's).
- **Proxy** and **Special** — two independent markers. **Proxy** flags a printed proxy; **Special**
  flags a genuine but non-standard copy (art card, alter, misprint). Each shows its own badge on the
  card line and doesn't affect legality.

## Deck stats

Each deck page shows a quick profile:

- **Mana curve** — mainboard nonland spells bucketed by mana value (0–6 and 7+), so lands don't
  flatten the curve.
- **Colors** — the mainboard's color identity breakdown (also excluding lands).
- **Deck value** — the total USD value of every card in the deck at current Scryfall prices.

## Playtest (sample hand)

The **Playtest** panel goldfishes a deck right in the browser — no shuffling required — to get a
feel for its consistency. **Test hand** opens the table in a dialog, so the hand has the whole
screen on a phone; closing it keeps the hand in progress until you start a new one.

- **Test hand** shuffles the mainboard and draws an opening seven.
- **Mulligan (London)** reshuffles and draws seven again; then you click *N* cards to put on the
  bottom (one more each mulligan), matching the London rule.
- **Draw** takes the next card; **Scry 1** peeks at the top and lets you keep it or bottom it.
- **New hand** starts over.

It runs entirely client-side over the deck's cached card images (sideboard excluded); nothing is
saved.

## Upgrade from your collection

Click **Suggest owned cards** on the deck page for deterministic, offline upgrade ideas drawn from
cards **you already own** — no AI endpoint required.

scryme buckets the deck's mainboard into roles (**ramp**, **card draw**, **removal**), spots the ones
that are below a typical Commander count, and offers owned cards that fill them — restricted to the
deck's **colour identity** and **Commander-legal**, and never a card already in the deck.

Those rules only make a card *allowed*, though, not *good*. So the shortlist is ranked by **how well
each card fits this particular deck**:

- **Themes** — the keywords and rules-text patterns that recur across the deck (+1/+1 counters,
  tokens, sacrifice, lifegain, spellslinger, mill, graveyard recursion). A card carrying one of them
  ranks above one that doesn't.
- **Tribes** — creature types the deck cares about, read from the deck itself rather than a fixed
  list: types your commander names in its rules text, or that enough of your creatures already
  share. An Elf deck gets Elves offered first.

Whatever matched is shown next to the card ("matches your tokens, elf"), so you can disagree with a
pick instead of just trusting it. Mana curve and price remain the tie-breakers, so a deck with no
clear theme is ranked exactly as before. **+ Add** drops a copy straight into the deck and refreshes
the list. (Disabled on the read-only demo.)

For AI-powered suggestions and buy-to-upgrade plans, see the ✨ AI tools on the same page.

## Share a read-only link

**Share a read-only link** on a deck page (and on any [binder](binders.md)) creates a public URL —
`/share/<token>` — that shows just that one list. Send it to a friend without giving them anything
else: the shared page has no edit controls and no navigation into the rest of your collection.

- **Prices are off by default.** Tick *Include prices* when you create the link if you want the
  viewer to see card prices and the deck total. Sharing a list shouldn't also disclose what it's
  worth unless that's what you meant.
- **Revoke any time.** Links are listed on the page you shared from, with when each was last opened
  so you can spot the ones nobody is using. Revoking takes effect immediately.
- Deleting the deck or binder withdraws its links automatically.
- The link works even on an instance that's otherwise private, and viewing keeps working on a
  read-only demo — only *creating* and *revoking* are writes.

The token is long and random, and only a hash of it is stored, so links can't be guessed and a
database backup doesn't contain working ones. Treat the URL itself as the secret: anyone who has it
can view that list.

## Manage deck

The **Manage** button at the top of a deck opens its settings in a dialog, one tab per job:
**Source** (re-sync printings from the original Moxfield or Archidekt list, or replace the list),
**Export**, **Proxies**, **Upgrade** (owned cards that fill the deck's thin roles) and
**Versions**. The sections below describe each one.

## Versions & diff

Tuning a deck over time? Save named **versions** and compare them to answer "what changed since last
week?".

- **Save version** snapshots the deck's current card list (with an optional label; otherwise `v1`,
  `v2`, …). Snapshots are immutable — later edits don't change them.
- Each saved version has a **Diff vs current** link, or use the **Compare A → B** picker to diff any
  two versions (or a version against the live deck).
- The diff is split by board and shows what's **added** (`+`), **removed** (`−`), and **changed in
  quantity** (`Δ from → to`), plus an unchanged count — a simple line diff keyed by card name.

Saving and deleting versions is disabled on the read-only demo; deleting a deck removes its versions.

## Export

Use the **Export** buttons on the deck page to download the list:

- **Plain text** — `4 Lightning Bolt` lines with a `Sideboard` section. The most portable form.
- **Arena** — `4 Lightning Bolt (LEA) 161` annotated with set + collector number, for MTG Arena's
  import box.
- **Moxfield** — the same annotated lines with a `SIDEBOARD:` marker; pastes into Moxfield and
  Archidekt.
- **MTGO (.dek)** — an XML `.dek` file for Magic Online.

Cards scryme couldn't resolve are exported by name only (no set/number).

## Print proxies

The **Print proxies** buttons open a print-and-cut proxy sheet in a new tab — cards laid out
3×3 at true playing-card size (63 × 88 mm) with light cut guides, ready to print, cut, and sleeve
for playtesting. Pick what to include:

- **Flagged proxies** — only cards you've marked **Proxy** on the deck.
- **Missing cards** — the copies you don't own yet (proxy what you'd otherwise have to buy).
- **Whole deck** — a full proxy playtest set.

Images come from the local cache (falling back to Scryfall's CDN, or a plain text frame when a
card's image isn't available offline). Each line prints one card per copy, and a subtle **PROXY**
stamp keeps sheets clearly non-tournament. Basic lands are skipped by default — use the **Basics**
toggle in the sheet's toolbar to include them, and the **Cut lines** toggle to hide the guides.
Then just use your browser's Print (⌘/Ctrl-P).

