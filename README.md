<div align="center">
  <img src="Scryme.svg" width="200" alt="Scryme Logo">

  <h1>Scryme</h1>
  <p><strong>A self-hosted Scryfall-like search for your MTG collection.</strong></p>

  [![GitHub Release](https://img.shields.io/github/v/release/Leyline-Coding/scryme)](https://github.com/Leyline-Coding/scryme/releases)
  [![License](https://img.shields.io/github/license/Leyline-Coding/scryme)](https://github.com/Leyline-Coding/scryme/blob/main/LICENSE)
  [![GitHub Stars](https://img.shields.io/github/stars/Leyline-Coding/scryme)](https://github.com/Leyline-Coding/scryme/stargazers)
  [![GitHub Issues](https://img.shields.io/github/issues/Leyline-Coding/scryme)](https://github.com/Leyline-Coding/scryme/issues)
<br>
  [![Tests](https://img.shields.io/github/actions/workflow/status/Leyline-Coding/scryme/test.yml?branch=main&label=tests)](https://github.com/Leyline-Coding/scryme/actions/workflows/test.yml)
  [![CodeQL](https://img.shields.io/github/actions/workflow/status/Leyline-Coding/scryme/codeql.yml?branch=main&label=CodeQL)](https://github.com/Leyline-Coding/scryme/actions/workflows/codeql.yml)
  [![Image](https://img.shields.io/github/actions/workflow/status/Leyline-Coding/scryme/publish-image.yml?label=image)](https://github.com/Leyline-Coding/scryme/pkgs/container/scryme)
  [![Dependabot](https://img.shields.io/badge/Dependabot-enabled-025E8C?logo=dependabot&logoColor=white)](https://docs.scryme.app/development/quality-and-security/)
  [![Trivy](https://img.shields.io/badge/Trivy-image%20scanned-1904DA?logo=aquasecurity&logoColor=white)](https://docs.scryme.app/development/quality-and-security/)
  [![Secret scanning](https://img.shields.io/badge/secret%20scanning-enabled-2088FF?logo=github&logoColor=white)](https://docs.scryme.app/development/quality-and-security/)
  [![SonarQube](https://img.shields.io/badge/SonarQube-quality%20gate-4E9BCD?logo=sonarqube&logoColor=white)](https://docs.scryme.app/development/quality-and-security/)
<br>  [Public Demo](https://demo.scryme.app) · [Documentation](https://docs.scryme.app) · [Report Bug](https://github.com/Leyline-Coding/scryme/issues)
</div>

A localized, self-hostable implementation of [Scryfall](https://scryfall.com) for indexing and
searching **your own** Magic: The Gathering collection.

Import an export from **ManaBox**, **Dragon Shield**, **Delver Lens**, **Moxfield**, or
**Archidekt** (or any CSV, via a column-mapping wizard) and search it with a Scryfall-style
interface that understands [Scryfall search syntax](https://scryfall.com/docs/syntax) and
[regular expressions](https://scryfall.com/docs/regular-expressions).

**[Live demo](https://demo.scryme.app)** (read-only) · **[Documentation](https://docs.scryme.app)**

## Features

- 🔎 **Scryfall-compatible search** with regex, scoped to your collection or all cards — plus a
  grid/table toggle, clickable facets, "did you mean?" suggestions, saved searches (with **alerts**
  for cards that newly match after an update), and an advanced form builder.
- 📥 **Import** from ManaBox, Dragon Shield, Delver Lens, Moxfield, and Archidekt — or any CSV via
  the column-mapping wizard — with **replace / increment / per-card** merge on re-import and
  **one-click undo** of the last import.
- 🃏 **Rich card pages** — oracle text, prices, legalities, printings, rulings, real mana & set
  symbols, tags (`tag:` search), inline add/edit (plus bulk edit from results), and a **price
  watchlist** (alert when a card crosses a USD target).
- 🃏 **Decks** — coverage, format legality, stats, and export; **build a deck from your collection**
  (commander → owned-card suggestion) or **import one from a Moxfield / Archidekt / TappedOut URL**.
- 🧰 **Collection tools** — stats dashboard (value + growth over time), price history with
  acquisition profit/loss, set completion, custom checklists, a wishlist, and a trade/surplus binder.
- 💱 **USD / EUR** price display and a themeable UI (preset themes + custom accent).
- 💾 **Backup & restore** — a portable JSON dump of your data, with scheduled on-disk backups to a
  folder you choose (point it at a synced folder for cross-device backup).
- 🖼️ **Local card database + image cache** — works offline and respects Scryfall's API policy.
- 🐳 **Self-hostable via Docker**, with an optional read-only public demo.
- 🖥️ **Desktop app** (macOS / Windows / Linux) — an install-free build that bundles PostgreSQL and
  the backend, with drag-and-drop import, a global quick-search hotkey, LAN sharing, and
  verified in-app updates.

## Quick start (self-host)

Build and deploy a full stack with

```bash
docker compose up -d
```

or deploy a pre-built image, e.g.

```bash
ghcr.io/leyline-coding/scryme:latest
```

See [self-hosting docs](docs/docs/getting-started/self-hosting.md) for more details about self-hosting.

Open http://localhost:8080.


On first run the collection is empty, so the home page shows an upload prompt. After importing a
collection it becomes a Scryfall-style search bar.

After starting, ingest card data and (optionally) cache images:

```bash
docker compose exec backend python -m src.cli ingest          # ~550 MB Scryfall bulk file
docker compose exec backend python -m src.cli backfill-images # cache images for owned cards
```

### Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `POSTGRES_PASSWORD` | `scryme` | Database password |
| `SCRYME_PORT` | `8080` | Host port for the web UI |
| `SCRYME_READ_ONLY` | `false` | Demo mode — disables uploads/mutations and shows a banner |
| `SCRYME_DEFAULT_CURRENCY` | `usd` | Default display currency (`usd` or `eur`) |
| `SCRYME_BACKUP_DIR` | _(unset)_ | Folder for on-disk/scheduled backups (e.g. a synced folder) |
| `SCRYME_UPDATE_CHECK` | `true` | Daily check for a newer release, shown as a notice on Settings and Status |

See the [configuration docs](https://docs.scryme.app/getting-started/configuration/) for the full list.

### Public demo

Ingest cards, seed a sample collection, then run read-only:

```bash
docker compose exec backend python -m src.cli ingest
docker compose exec backend python -m src.cli seed-demo --limit 60
SCRYME_READ_ONLY=true docker compose up -d
```

## Desktop app

Prefer a native app to Docker? The **scryme desktop app** bundles its own PostgreSQL and the
backend — no Docker, no setup. Download the installer for your OS from the
[latest release](https://github.com/Leyline-Coding/scryme/releases/latest):

| OS | File | Arch |
| --- | --- | --- |
| **Linux** | `.AppImage` (portable), or `.deb` (x64) | x64 + arm64 |
| **Windows** | `.exe` installer | x64 (runs on ARM via emulation) |
| **macOS** | `.zip` or `.dmg` | Apple Silicon |

On first launch it downloads the card database (once), then it's the same app as the web version.
All data lives in one folder you can back up or point at a synced drive. Highlights:

- **Drag-and-drop import**, a **global quick-search hotkey** (`Ctrl/Cmd+Shift+S`), and **system
  notifications** for saved-search alerts.
- **LAN sharing** — browse your collection from your phone on the home network (with a QR code and
  optional access code).
- **Updates**: the app tells you when a new release is out. On Windows and the Linux AppImage it
  can download and install it once you agree, after checking the update's signature and backing up
  your collection; on macOS and the `.deb` it links to the download page. Nothing is ever
  installed in the background.

Installers are currently **unsigned**, so Windows SmartScreen / macOS Gatekeeper will warn on first
open (signing is on the roadmap). Build from source and details: [`desktop/`](desktop/).

## Development

```bash
docker compose -f docker-compose.dev.yml up   # hot reload, app on http://localhost:8000
cd backend && pytest tests/                   # tests (needs Postgres via SCRYME_DATABASE_URL)
ruff check src tests                          # lint
```

Feature branches → PRs into `main`, which is protected and requires green CI before merge. See
[CLAUDE.md](CLAUDE.md) for architecture and conventions, or the
[documentation](https://docs.scryme.app) for the full guide.

## Quality & security

Changes are validated for correctness, code quality, dependency health, and security before and
after they reach `main`:

- ✅ **CI on every PR** — `ruff` lint and the full `pytest` suite (400+ tests, with coverage) against
  a real PostgreSQL service.
- 🔒 **Dependency auditing** — `pip-audit` fails the build on a known-vulnerable dependency, and
  **Dependabot** keeps dependencies (pip / npm / GitHub Actions) patched with grouped and security
  updates.
- 🛡️ **Static analysis** — **CodeQL** (Python + JS/TS) on every PR plus a weekly scan, and a
  self-hosted **SonarQube** quality gate (`Jenkinsfile` + `sonar-project.properties`) that
  complements the GitHub Actions gate.
- 🐳 **Image scanning** — published container images are scanned with **Trivy** for OS/library
  vulnerabilities.
- 🔑 **Repository hardening** — secret scanning with push protection, plus Dependabot alerts and
  automated security fixes.

Full details: **[Quality & Security](https://docs.scryme.app/development/quality-and-security/)**.

## Tech stack

FastAPI · SQLAlchemy 2.0 (async) + asyncpg · PostgreSQL 16 · Alembic · Jinja2 + HTMX + Alpine.js +
Tailwind · APScheduler · Docker + nginx.

## License

scryme is licensed under the GNU General Public License v3.0 — see [LICENSE](LICENSE).

The card scanner (`/scan`) includes code from
[CollectorVision](https://github.com/HanClinto/CollectorVision), which is licensed under the GNU
Affero General Public License v3.0, and downloads CollectorVision's recognition models (also
AGPL-3.0) the first time it is used. GPLv3 permits this combination (section 13), but those files
stay under the AGPL: **if you let other people use a scryme instance over a network, the AGPL
requires you to offer them the source of that component**, including any changes you made to it.
An unmodified scryme already does — the scanner page links to the source it serves, and this
repository is the complete corresponding source. Set `SCRYME_SCANNER_ENABLED=false` to run without
the scanner. Details and exact versions:
[`backend/src/static/vendor/NOTICE.md`](backend/src/static/vendor/NOTICE.md).

## Disclaimer

Scryme is an unofficial Fan project permitted under the [Wizards of the Coast Fan Content
Policy](https://company.wizards.com/en/legal/fancontentpolicy). The literal information presented on
this site about Magic: The Gathering, including card images and mana symbols, is copyright of
Wizards of the Coast, LLC. Our card images are sourced through [Scryfall](https://scryfall.com/) as
an intermediary. (Also our source of inspiration!) Scryme is not endorsed by Wizards of the Coast.

Card prices and promotional offers represent daily estimates and/or market values provided by major
markets. Absolutely no guarantee is made for any price information. See stores for final prices and
details.
