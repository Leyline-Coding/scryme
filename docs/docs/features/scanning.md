# Scanning Cards

Point a camera at a card and scryme works out which printing it is, so you can add cards without
typing them in or exporting a file from another app.

Open **Scan** from the search page, or **Settings → Scan cards**. The page lives at `/scan`.

## How it works

Recognition happens **on your device, in the browser**. Camera images are never uploaded — not to
scryme, and not to anyone else. scryme uses
[CollectorVision](https://github.com/HanClinto/CollectorVision), an open-source card recognition
project, which:

1. finds the four corners of the card in the picture,
2. flattens it to a straight-on crop, and
3. compares that crop with a catalog of every card's artwork to find the closest match.

The answer is a specific printing, which scryme then looks up in its own card data.

## First-time setup

The scanner needs about **75 MB** of data that isn't shipped with scryme: two small recognition
models, the runtime that runs them, and the artwork catalog. The first time you open the page it
offers to **Download scanner data**. scryme fetches the files once, checks each one against a known
checksum, stores them in its data folder and serves them itself from then on.

After that:

- the scanner works **offline**;
- scryme checks for a newer catalog about once a day, so newly released sets become scannable
  (nothing is downloaded until you have set the scanner up);
- each browser keeps its own copy of the catalog, so the *first* visit on a new device takes a
  little longer to start than later ones.

You can also do the download from the command line, which is how to prepare a read-only instance:

```bash
python -m src.cli sync-scanner-assets          # add --force to check again right away
```

## Scanning

1. **Say where the cards are going** (optional). Type a box or binder name; existing ones are
   suggested, and a new name creates a new [box](locations.md). Everything in the tray is filed
   there.
2. **Pick the finish** for the cards you are about to scan. The scanner recognises the artwork; it
   cannot tell a foil from a non-foil, so tell it which you are holding. You can change any card's
   finish afterwards in the tray.
3. **Start the camera** and hold a card in view. An outline appears around the card — amber while
   scryme is still deciding, green once it is sure — and the card lands in the tray.

A card is added **once** however long it stays in view. To scan a second copy, take the card out of
view and show the next one, or just raise the quantity in the tray.

### The tray

Scanned cards wait in a tray so you can check them before anything changes in your collection:

- change the **quantity** or **finish**,
- fix a **wrong printing** — the same artwork is often reprinted, so if the card is right but the
  set is wrong, *Wrong printing?* lists every printing to choose from,
- **remove** a card that shouldn't be there.

**Add to collection** files the whole tray at once. The tray is kept in your browser, so reloading
the page or losing your connection doesn't lose your scans, and pressing the button twice can't add
the cards twice.

### Tips for a good scan

- One card at a time, filling a good part of the frame.
- Even light, and tilt the card slightly if a sleeve or foil is throwing glare.
- Upside-down and angled cards are fine.
- If the picture is blurry, tap it where the card is to refocus. A browser has to allow a page to
  do this, and today only Chrome on Android does; elsewhere, hold the card a little further away
  or pick another camera from the menu.

## Phones and tablets: live camera needs HTTPS

Browsers only hand a web page a live camera on a **secure address**: `https://…`, or `localhost` on
the machine itself. That is a browser rule, not a scryme one. So:

| How you open scryme | Live camera | Photo mode |
| --- | --- | --- |
| The [desktop app](../getting-started/desktop.md) | ✅ | ✅ |
| `http://localhost:8080` on the machine running it | ✅ | ✅ |
| `https://…` (behind a reverse proxy with a certificate) | ✅ | ✅ |
| `http://192.168.x.x:8080` from a phone on your network | ❌ | ✅ |

In the last case scryme switches to **Photo** mode automatically: tap the box, take a picture with
the phone's camera app, and the card is recognised from that picture. It is one tap more per card
than the live view, and works everywhere.

To get the live view on a phone, put scryme behind HTTPS — for example a reverse proxy such as
Caddy or nginx with a certificate, or a private-network tool that provides HTTPS addresses.

## Cards it can't place

- **"Not in local card data"** — the scanner recognised a card that scryme's own card database
  doesn't have yet, usually from a set released since the last card-data refresh. It stays in the
  tray; refresh the card data (`python -m src.cli ingest`) and it will fill in.
- **Nothing is recognised** — try more light and less glare, or photo mode. Heavily altered cards,
  tokens from outside Scryfall's data, and non-English printings may not match: the catalog covers
  English-first paper printings.

## Read-only instances

On a read-only instance (such as the public demo) the scanner can still identify cards if an
operator has set it up, but there is no button to add them.

## Licensing

CollectorVision's code and models are licensed under the **AGPL-3.0**; scryme itself is GPL-3.0.
The two combine cleanly, with one consequence for operators: if you let other people use your
scryme instance over a network, the AGPL requires you to offer them the source of the scanner
component. An unmodified scryme does this already — the scanner page links to the source it serves.
If you would rather not carry that component, set `SCRYME_SCANNER_ENABLED=false`.

Exact versions and the small changes scryme makes to the vendored files are listed in
[`static/vendor/NOTICE.md`](https://github.com/Leyline-Coding/scryme/blob/main/backend/src/static/vendor/NOTICE.md).
