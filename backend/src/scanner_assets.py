"""Mirror of the web scanner's models and card catalog (web scanner).

The ``/scan`` page recognises cards in the browser with CollectorVision
(https://github.com/HanClinto/CollectorVision): two small ONNX models find and embed the card, and
the embedding is matched against a catalog of reference embeddings keyed by Scryfall id. The code
that does this is vendored under ``static/vendor/collectorvision``; the *data* it needs is not in
the repository, because it is large (about 70 MB) and the catalog is republished as sets release.

So this module does for the scanner what :mod:`src.scryfall.ingest` does for card data: download
once into the data directory, verify, and serve from the app itself. That keeps the
Content-Security-Policy at ``connect-src 'self'``, keeps the scanner working offline after the
first sync, and means no visitor's browser talks to a third-party host.

Three decisions worth stating:

**Everything is checked against a hash before it is served.** The models and the ONNX Runtime
binary are pinned here by sha256, so a changed upstream file is refused rather than executed. The
catalog cannot be pinned — it moves — so its files are checked against the sizes and hashes in the
feed that names them, which is the same check the browser client repeats on its side.

**The catalog must match the pinned embedder.** A catalog built with a retrained model looks valid
and matches nothing. The feed names the model its embeddings came from; a feed that names a
different one is refused, and the existing mirror keeps working until the pins here are updated.

**A sync never leaves a half-written mirror.** Files are downloaded to a temporary name and
renamed, and the feed — the only file that tells the browser what to load — is written last, after
every file it references is in place. An interrupted sync leaves the previous feed pointing at
files that are still there; old files are only pruned once the new feed is down.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import json
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import httpx
import structlog

from src.config import get_settings

log = structlog.get_logger()

# URL prefix the page loads the mirror from (see ``routes/scan.py``).
RUNTIME_URL = "/scan/rt"

FEED_URL = "https://hanclinto.github.io/CollectorVisionCatalog/catalog-v2/catalog-feed-v2.json"
# Every catalog file must live under this prefix: the feed is remote input, and a URL it names
# decides both what this process fetches and where the result is written.
CATALOG_URL_PREFIX = "https://hanclinto.github.io/CollectorVisionCatalog/catalog-v2/"
CATALOG_FAMILY = "milo1"
CATALOG_KEY = "scryfall/mtg"
FEED_PATH = "catalog/catalog-feed-v2.json"
MANIFEST_PATH = "assets/manifest.json"
STATE_PATH = "state.json"

# A feed is a few tens of kilobytes; this only stops a wrong URL from being read into memory.
MAX_FEED_BYTES = 4 * 1024 * 1024
# A catalog file is at most a few tens of megabytes. The feed declares each size and the download
# is cut off there, so this bounds what a feed is allowed to declare.
MAX_CATALOG_FILE_BYTES = 256 * 1024 * 1024

EMBEDDING_DIMENSIONS = 128
DETECTOR_SHA256 = "650da3cc3e9ac778c6951de631f824ec1e63bdabf3aaa39a35d7435af625612e"
MILO_SHA256 = "bd13d8d60383c69da04dce261f32e93fdaeaa8fd618fbc991e7385f71b3d45df"
ORT_VERSION = "1.24.3"


@dataclass(frozen=True)
class Asset:
    """One file of the mirror: where it lands, where it comes from, and what it must be."""

    path: str
    url: str
    sha256: str
    size: int


# Pinned files. The model revisions and hashes are the ones CollectorVision's own
# ``model_registry.json`` publishes for its stable channel; the ONNX Runtime binary is the one the
# vendored ``ort.webgpu.min.mjs`` loads (same package version), kept out of git for its size.
PINNED_ASSETS: tuple[Asset, ...] = (
    Asset(
        "assets/models/detector.onnx",
        "https://huggingface.co/HanClinto/cornelius/resolve/"
        "9280009f5a66f75f952820d9dadb894909b759b7/cornelius-2.12.onnx",
        DETECTOR_SHA256,
        4_407_545,
    ),
    Asset(
        "assets/models/milo.onnx",
        "https://huggingface.co/HanClinto/milo/resolve/"
        "9bcc5e809e936b8c5630d1e7101aae1de1e76621/model.onnx",
        MILO_SHA256,
        5_191_100,
    ),
    Asset(
        "vendor/onnxruntime-web/ort-wasm-simd-threaded.asyncify.wasm",
        f"https://cdn.jsdelivr.net/npm/onnxruntime-web@{ORT_VERSION}"
        "/dist/ort-wasm-simd-threaded.asyncify.wasm",
        "f33595b9f7ea51aa6f646dd5a2bde6fbb1c7bcde0b9d2b5f240011a09c1830d0",
        27_190_919,
    ),
)

# What the scanner worker is told about the models. The shape is the one CollectorVision's
# ``export_web_scanner_assets.py`` writes; model paths are relative to ``<RUNTIME_URL>/assets``.
MANIFEST = {
    "version": "cornelius-2.12+milo-1.0.0",
    "models": {"detector": "models/detector.onnx", "milo": "models/milo.onnx"},
    "model_sizes": {"detector": 4_407_545, "milo": 5_191_100},
    "model_hashes": {
        "detector": f"sha256:{DETECTOR_SHA256}",
        "milo": f"sha256:{MILO_SHA256}",
    },
    "model_versions": {"detector": "2.12", "milo": "1.0.0"},
    "detector": {
        "family": "cornelius",
        "architecture": "mobilevit-xxs-global-token-simcc",
        "input_size": 384,
        "preprocess": "imagenet-rgb",
        "outputs": {"corners": "corners", "presence": "presence", "sharpness": "sharpness"},
    },
    "catalog": {"dims": EMBEDDING_DIMENSIONS},
}


# Said wherever the feed's structure is not what this code was written against.
_BAD_FEED = "the catalog feed is not in the expected shape"
# The log event for a sync that did not finish, whichever layer noticed.
_FAILED_EVENT = "scanner.assets.failed"


class ScannerAssetError(RuntimeError):
    """The mirror could not be brought up to date; whatever was there before is untouched."""


# --- paths and state ------------------------------------------------------------------------------

def root() -> Path:
    return get_settings().data_dir / "scanner"


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_atomic(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(payload)
    os.replace(tmp, path)


def _write_json(path: Path, data: dict) -> None:
    _write_atomic(path, json.dumps(data, separators=(",", ":")).encode("utf-8"))


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def _missing_pinned(base: Path) -> list[str]:
    """Pinned files that are absent or the wrong length. Hashes were checked when they were
    written, so a sync that has nothing to do does not re-read 27 MB to say so."""
    missing = []
    for asset in PINNED_ASSETS:
        target = base / asset.path
        if not target.is_file() or target.stat().st_size != asset.size:
            missing.append(asset.path)
    return missing


def is_ready() -> bool:
    """True when the page can load a working scanner from the mirror."""
    base = root()
    return (
        not _missing_pinned(base)
        and (base / FEED_PATH).is_file()
        and (base / MANIFEST_PATH).is_file()
    )


# --- progress -------------------------------------------------------------------------------------

# One sync at a time per process; the page polls this while its first-run download runs.
_progress: dict = {"state": "idle", "message": "", "done": 0, "total": 0}
_lock = asyncio.Lock()


def _set_progress(**changes) -> None:
    _progress.update(changes)


def status() -> dict:
    """What the page and ``/scan/assets/status`` report: is it usable, how fresh, and is a sync
    running right now."""
    state = _read_json(root() / STATE_PATH)
    return {
        "ready": is_ready(),
        "catalog_version": state.get("catalog_version"),
        "catalog_rows": state.get("catalog_rows"),
        "catalog_updated_at": state.get("catalog_updated_at"),
        "synced_at": state.get("synced_at"),
        "progress": dict(_progress),
    }


# --- download -------------------------------------------------------------------------------------

async def _download(client: httpx.AsyncClient, asset: Asset, base: Path) -> None:
    """Fetch one file to its place, refusing anything that is not exactly what was promised.

    The body is cut off at the declared size rather than trusted to end there, so a host that
    serves something else cannot fill the data volume before the hash is ever compared.
    """
    target = base / asset.path
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".part")
    digest = hashlib.sha256()
    received = 0
    try:
        async with client.stream("GET", asset.url, follow_redirects=True) as response:
            if response.status_code != 200:
                raise ScannerAssetError(f"{asset.url} answered HTTP {response.status_code}")
            with tmp.open("wb") as handle:
                async for chunk in response.aiter_bytes():
                    received += len(chunk)
                    if received > asset.size:
                        raise ScannerAssetError(f"{asset.path} is larger than expected")
                    digest.update(chunk)
                    handle.write(chunk)
                    _set_progress(done=_progress["done"] + len(chunk))
        if received != asset.size:
            raise ScannerAssetError(
                f"{asset.path} is {received} bytes, expected {asset.size}"
            )
        if digest.hexdigest() != asset.sha256:
            raise ScannerAssetError(f"{asset.path} does not match its expected sha256")
        os.replace(tmp, target)
    except httpx.HTTPError as exc:
        raise ScannerAssetError(f"could not download {asset.path}: {exc}") from exc
    finally:
        tmp.unlink(missing_ok=True)


# --- catalog feed ---------------------------------------------------------------------------------

def _catalog_path(url: object) -> str:
    """The mirror-relative path for one catalog file URL from the feed.

    Refuses anything outside the published catalog tree, and anything whose path would not stay
    inside ``catalog/`` once written — the feed is remote input and this string becomes a filename.
    """
    if not isinstance(url, str) or not url.startswith(CATALOG_URL_PREFIX):
        raise ScannerAssetError("the catalog feed names a file outside the catalog host")
    relative = PurePosixPath(url[len(CATALOG_URL_PREFIX):])
    parts = relative.parts
    if not parts or relative.is_absolute() or any(
        part in ("", ".", "..") or "\\" in part or "?" in part or "#" in part for part in parts
    ):
        raise ScannerAssetError("the catalog feed names an unusable file path")
    return str(PurePosixPath("catalog", *parts))


def _feed_references(entry: dict) -> Iterator[dict]:
    """Every ``{url, size, sha256}`` reference in one catalog entry: the base, then each update."""
    blocks = [entry.get("base")]
    updates = entry.get("updates") or {}
    if isinstance(updates, dict):
        blocks.extend(updates.values())
    for block in blocks:
        assets = block.get("assets") if isinstance(block, dict) else None
        if not isinstance(assets, dict):
            raise ScannerAssetError(_BAD_FEED)
        for reference in assets.values():
            if not isinstance(reference, dict):
                raise ScannerAssetError(_BAD_FEED)
            yield reference


def _is_sha256(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(
        c in "0123456789abcdef" for c in value
    )


def plan_catalog(feed: dict) -> tuple[dict, list[Asset]]:
    """Turn the upstream feed into the feed this instance serves, plus the files it needs.

    The served feed keeps only the MTG catalog and is otherwise the upstream entry verbatim, with
    each file URL replaced by its same-origin path. Sizes and hashes are left alone on purpose: the
    browser client re-verifies every file against them.
    """
    family = (feed.get("families") or {}).get(CATALOG_FAMILY)
    if not isinstance(family, dict):
        raise ScannerAssetError(f"the catalog feed has no '{CATALOG_FAMILY}' family")
    embedding = family.get("embedding")
    if not isinstance(embedding, dict):
        raise ScannerAssetError("the catalog feed does not describe its embeddings")
    if (MILO_SHA256 not in str(embedding.get("model", ""))
            or embedding.get("dimensions") != EMBEDDING_DIMENSIONS):
        raise ScannerAssetError(
            "the published catalog was built with a different embedding model than this version "
            "of scryme ships; update scryme to refresh the scanner catalog"
        )
    entry = (family.get("catalogs") or {}).get(CATALOG_KEY)
    if not isinstance(entry, dict):
        raise ScannerAssetError(f"the catalog feed has no '{CATALOG_KEY}' catalog")

    entry = json.loads(json.dumps(entry))  # a private copy; the URLs are rewritten in place
    assets: list[Asset] = []
    for reference in _feed_references(entry):
        path = _catalog_path(reference.get("url"))
        size, sha256 = reference.get("size"), reference.get("sha256")
        if (not isinstance(size, int) or isinstance(size, bool)
                or not 0 <= size <= MAX_CATALOG_FILE_BYTES or not _is_sha256(sha256)):
            raise ScannerAssetError("the catalog feed has a file with an invalid size or hash")
        assets.append(Asset(path, reference["url"], sha256, size))
        reference["url"] = f"{RUNTIME_URL}/{path}"

    served = {
        "checked_at": feed.get("checked_at"),
        "families": {
            CATALOG_FAMILY: {**family, "catalogs": {CATALOG_KEY: entry}},
        },
    }
    return served, assets


async def _fetch_feed(client: httpx.AsyncClient) -> dict:
    try:
        response = await client.get(FEED_URL, follow_redirects=True)
    except httpx.HTTPError as exc:
        raise ScannerAssetError(f"could not reach the catalog feed: {exc}") from exc
    if response.status_code != 200:
        raise ScannerAssetError(f"the catalog feed answered HTTP {response.status_code}")
    if len(response.content) > MAX_FEED_BYTES:
        raise ScannerAssetError("the catalog feed is implausibly large")
    try:
        feed = response.json()
    except ValueError as exc:
        raise ScannerAssetError("the catalog feed is not valid JSON") from exc
    if not isinstance(feed, dict):
        raise ScannerAssetError(_BAD_FEED)
    return feed


def _prune_catalog(base: Path, keep: set[str]) -> None:
    """Drop catalog files the current feed no longer references, then any emptied directories."""
    catalog = base / "catalog"
    if not catalog.is_dir():
        return
    for path in sorted(catalog.rglob("*"), reverse=True):
        if path.is_file():
            if path.relative_to(base).as_posix() not in keep:
                path.unlink(missing_ok=True)
        elif path.is_dir() and not any(path.iterdir()):
            path.rmdir()


# --- sync -----------------------------------------------------------------------------------------

def _recently_checked(base: Path) -> bool:
    checked = _read_json(base / STATE_PATH).get("checked_at")
    try:
        when = datetime.datetime.fromisoformat(checked)
    except (TypeError, ValueError):
        return False
    age = _now() - when
    return age < datetime.timedelta(hours=get_settings().scanner_refresh_min_hours)


def _present(base: Path, asset: Asset) -> bool:
    target = base / asset.path
    return target.is_file() and target.stat().st_size == asset.size


async def _sync(client: httpx.AsyncClient, base: Path) -> dict:
    _set_progress(state="running", message="Checking the card catalog", done=0, total=0)
    served, catalog_assets = plan_catalog(await _fetch_feed(client))

    wanted = [a for a in (*PINNED_ASSETS, *catalog_assets) if not _present(base, a)]
    _set_progress(message="Downloading scanner data", total=sum(a.size for a in wanted))
    for asset in wanted:
        await _download(client, asset, base)

    # Only now does the browser get told about the new files; pruning follows the same rule in
    # reverse, so nothing the served feed names is ever missing.
    _write_json(base / MANIFEST_PATH, MANIFEST)
    _write_json(base / FEED_PATH, served)
    _prune_catalog(base, {a.path for a in catalog_assets} | {FEED_PATH})

    entry = served["families"][CATALOG_FAMILY]["catalogs"][CATALOG_KEY]
    now = _now().isoformat()
    state = {
        "checked_at": now,
        "synced_at": now,
        "catalog_version": entry.get("current_version"),
        "catalog_rows": entry.get("rows"),
        "catalog_updated_at": entry.get("source_updated_at"),
    }
    _write_json(base / STATE_PATH, state)
    return {"downloaded": len(wanted), **state}


async def sync_scanner_assets(
    client: httpx.AsyncClient | None = None, *, force: bool = False
) -> dict:
    """Bring the mirror up to date. Returns what happened; raises :class:`ScannerAssetError` on
    failure, leaving the previous mirror in place.

    Unless ``force`` is set, a mirror that is complete and was checked recently is left alone, so a
    daily trigger costs one stat per file and no network at all on most runs.
    """
    base = root()
    if not force and is_ready() and _recently_checked(base):
        return {"downloaded": 0, "skipped": True}
    if _lock.locked():
        return {"downloaded": 0, "skipped": True, "running": True}

    async with _lock:
        owns_client = client is None
        if owns_client:
            client = httpx.AsyncClient(
                headers={"User-Agent": get_settings().scryfall_user_agent},
                timeout=httpx.Timeout(60.0, connect=15.0),
            )
        try:
            result = await _sync(client, base)
        except ScannerAssetError as exc:
            _set_progress(state="error", message=str(exc))
            log.error(_FAILED_EVENT, error=str(exc))
            raise
        except OSError as exc:
            _set_progress(state="error", message=f"could not write scanner data: {exc}")
            log.error(_FAILED_EVENT, error=str(exc))
            raise ScannerAssetError(f"could not write scanner data: {exc}") from exc
        finally:
            if owns_client:
                await client.aclose()
        _set_progress(state="idle", message="")
        log.info("scanner.assets.synced", **result)
        return result


# Keeps a background sync alive until it finishes: asyncio holds tasks only weakly.
_tasks: set[asyncio.Task] = set()


async def _background_sync() -> None:
    try:
        await sync_scanner_assets(force=True)
    except ScannerAssetError:
        pass  # logged, and recorded in the progress the page is polling
    except Exception as exc:  # noqa: BLE001 - a background task has nobody to raise to
        log.error(_FAILED_EVENT, error=str(exc))
        _set_progress(state="error", message="The download failed unexpectedly.")


def start_background_sync() -> bool:
    """Begin a sync without waiting for it. Returns False if one is already running."""
    if _progress["state"] == "running":
        return False
    # Marked running here, not when the task first gets to run, so two requests arriving together
    # cannot both start one.
    _set_progress(state="running", message="Starting", done=0, total=0)
    task = asyncio.create_task(_background_sync())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return True
