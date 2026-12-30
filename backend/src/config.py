"""Application settings, loaded from environment variables.

Single-user deployment: there is one implicit collection per running instance, so
there is no authentication or per-user configuration here.
"""

from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from src import __version__


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SCRYME_", env_file=".env", extra="ignore")

    environment: str = "development"
    debug: bool = False

    # PostgreSQL (async driver). Set SCRYME_DATABASE_URL directly, or provide the parts below and
    # the URL is assembled with the password URL-encoded (so passwords may contain @ : / etc.).
    database_url: str = ""
    db_host: str = "localhost"
    db_port: int = 5432
    db_user: str = "scryme"
    db_password: str = "scryme"
    db_name: str = "scryme"

    @model_validator(mode="after")
    def _assemble_database_url(self) -> "Settings":
        if not self.database_url:
            password = quote(self.db_password, safe="")
            self.database_url = (
                f"postgresql+asyncpg://{self.db_user}:{password}"
                f"@{self.db_host}:{self.db_port}/{self.db_name}"
            )
        return self

    # Where downloaded Scryfall bulk files and cached card images live on disk.
    data_dir: Path = Path("/data")
    image_cache_dir: Path = Path("/data/images")

    # Scryfall good-citizenship settings (see https://scryfall.com/docs/api).
    # User-Agent MUST identify this app; Accept MUST be set. Keep < 10 req/s.
    scryfall_api_base: str = "https://api.scryfall.com"
    scryfall_user_agent: str = f"scryme/{__version__} (+https://github.com/Leyline-Coding/scryme)"
    scryfall_accept: str = "application/json;q=0.9,*/*;q=0.8"
    scryfall_min_request_interval: float = 0.1  # seconds between requests (<= 10/s)
    # Don't re-download bulk data more often than this many hours (Scryfall asks >= 24h cache).
    bulk_refresh_min_hours: int = 24
    # Don't re-fetch FX rates (for converted display currencies, #232) more often than this.
    fx_refresh_min_hours: int = 24

    # Web card scanner (/scan). Its models and card catalog are downloaded into ``data_dir`` the
    # first time someone asks for them, then refreshed no more often than this many hours.
    # ``scanner_enabled=false`` removes the page and never downloads anything.
    scanner_enabled: bool = True
    scanner_refresh_min_hours: int = 24

    # Read-only demo mode disables uploads/mutations (used by the public sandbox).
    read_only: bool = False

    # Update notice (#520): once a day, ask GitHub for the latest release and say so on the
    # Settings and Status pages when it is newer. ``update_check=false`` never makes the request.
    # Also off in read-only mode and in the desktop app (which has its own updater).
    update_check: bool = True

    # Default display currency for current-value prices (usd | eur native; gbp | cad | aud | jpy
    # converted from USD via FX). Per-visitor override via the `scryme_currency` cookie.
    default_currency: str = "usd"

    # Preferred price source / marketplace (#231): tcgplayer | cardkingdom | manapool. TCGplayer is
    # Scryfall's `usd`; Card Kingdom is synced from MTGJSON; ManaPool from its public prices API —
    # both cached in cards.market_prices by the market-price sync. Per-visitor override via the
    # `scryme_price_source` cookie.
    default_price_source: str = "tcgplayer"

    # On-disk backups. Point `backup_dir` at a folder (e.g. a Dropbox/Drive-synced one) to enable
    # "Back up now", scheduled backups, and restore from disk. `backup_keep` bounds retention;
    # `backup_interval_hours` > 0 enables a scheduled backup (0 disables it).
    backup_dir: Path | None = None
    backup_keep: int = 14
    backup_interval_hours: int = 0
    # If set, on-disk/scheduled backups are encrypted with this passphrase (restore needs it too).
    backup_passphrase: str = ""

    # Access token. When set it protects the whole app: /api/* requests must send it
    # (Authorization: Bearer <token> or X-API-Key), and the web UI asks for it once at /login and
    # then keeps a session cookie. Public share links, /health and static assets stay open.
    # Empty = open (fine for a single-user instance nobody else can reach).
    api_token: str = ""

    # Hostnames this instance answers to, comma-separated (``scryme.example.com,*.home.lan``).
    # IP addresses, ``localhost`` and ``*.local`` are always accepted. Leave empty to accept any
    # hostname; set it when the instance has a DNS name, to stop DNS-rebinding attacks. The desktop
    # build always enforces it.
    allowed_hosts: str = ""

    # Rate limits, in requests per minute per client address (0 disables that limit). "Heavy"
    # covers AI calls, backups, exports, uploads and bulk imports. Loopback clients are exempt
    # unless ``client_ip_header`` is set.
    rate_limit_enabled: bool = True
    rate_limit_default: int = 600
    rate_limit_heavy: int = 30
    rate_limit_login: int = 10
    # Longest a single SQL statement may run inside a web request, in milliseconds (0 = no limit).
    # A search with a pathological regex would otherwise occupy a database backend until it
    # finished, long after the client gave up. Background jobs (ingest, backups) are not limited.
    statement_timeout_ms: int = 30000

    # Header carrying the real client address when a trusted proxy sits in front and cannot be
    # handled by uvicorn's --forwarded-allow-ips (e.g. ``CF-Connecting-IP`` behind Cloudflare).
    # Only set this when every request really comes through that proxy.
    client_ip_header: str = ""

    # Desktop LAN sharing. When true (the desktop app sets SCRYME_LAN_GUARD=1 and binds 0.0.0.0),
    # non-loopback requests are blocked unless LAN sharing is enabled — and then optionally gated by
    # an access code. Off by default, so the Docker/self-host deployment is unaffected.
    lan_guard: bool = False

    # AI features: point at any OpenAI-API-compatible endpoint — OpenAI, OpenRouter, or a local
    # Ollama / LM Studio server (e.g. http://localhost:11434/v1). Empty base URL disables AI. The
    # embed model is used for semantic card similarity (#176). #163 layers in-app config on top.
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_chat_model: str = "llama3.1"
    llm_embed_model: str = "nomic-embed-text"
    # How long to wait for one chat answer. Local models on modest hardware can take minutes over
    # a whole deck plus a collection, and the old fixed 120 s cut them off mid-answer (#470).
    llm_timeout_seconds: int = 300


@lru_cache
def get_settings() -> Settings:
    return Settings()
