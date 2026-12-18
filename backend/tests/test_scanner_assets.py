"""The scanner's asset mirror (web scanner): what is fetched, what is refused, what is served.

Nothing here touches the network — every test drives the mirror through a fake transport. The
tests that matter most are the refusals: this code decides which remote bytes a browser will
execute as a model and which filenames a remote feed gets to write.
"""

import hashlib
import json

import httpx
import pytest
from src import scanner_assets as sa
from src.config import get_settings

PREFIX = sa.CATALOG_URL_PREFIX


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _ref(url: str, data: bytes) -> dict:
    return {"url": url, "size": len(data), "sha256": _sha(data)}


class Upstream:
    """A fake of everything the mirror downloads, with a request log."""

    def __init__(self):
        self.files: dict[str, bytes] = {}
        self.requests: list[str] = []
        self.model = f"collectorvision@abc:milo-1.0.0@sha256:{sa.MILO_SHA256}"
        self.pinned = []
        for name in ("assets/models/detector.onnx", "assets/models/milo.onnx", "vendor/ort.wasm"):
            body = f"bytes of {name}".encode()
            url = f"https://pinned.example/{name}"
            self.files[url] = body
            self.pinned.append(sa.Asset(name, url, _sha(body), len(body)))
        self.publish(version=3, updates=(2, 3))

    def publish(self, *, version: int, updates: tuple[int, ...]) -> None:
        def pair(folder: str) -> dict:
            out = {}
            for kind in ("embeddings.f16.gz", "records.jsonl.gz"):
                url = f"{PREFIX}scryfall-mtg/version/{folder}/{kind}"
                self.files[url] = f"{folder}/{kind}".encode()
                out[kind.split(".")[0]] = _ref(url, self.files[url])
            return out

        entry = {
            "public_name": "scryfall-mtg",
            "descriptor": {"game": "magic-the-gathering", "source": "scryfall"},
            "current_version": version,
            "rows": 1000 + version,
            "source_updated_at": "2026-11-28T22:06:22Z",
            "base": {"version": version, "assets": pair(f"{version}/base")},
            "updates": {
                str(v): {"from_version": v - 1, "to_version": v,
                         "assets": pair(f"{v}/delta-from-{v - 1}")}
                for v in updates
            },
        }
        self.feed = {
            "checked_at": "2026-11-30T00:00:00Z",
            "families": {
                "milo1": {
                    "embedding": {"model": self.model, "dimensions": 128, "dtype": "float16"},
                    "catalogs": {
                        "scryfall/mtg": entry,
                        "tcgplayer/pokemon": {"descriptor": {"game": "pokemon"}},
                    },
                }
            },
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append(url)
        if url == sa.FEED_URL:
            return httpx.Response(200, json=self.feed)
        if url in self.files:
            return httpx.Response(200, content=self.files[url])
        return httpx.Response(404)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


@pytest.fixture
def upstream(tmp_path, monkeypatch):
    up = Upstream()
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    monkeypatch.setattr(sa, "PINNED_ASSETS", tuple(up.pinned))
    monkeypatch.setattr(sa, "_progress", {"state": "idle", "message": "", "done": 0, "total": 0})
    return up


def _served_feed() -> dict:
    return json.loads((sa.root() / sa.FEED_PATH).read_text())


def _catalog_files() -> set[str]:
    base = sa.root()
    return {p.relative_to(base).as_posix() for p in (base / "catalog").rglob("*") if p.is_file()}


# --- a normal sync -------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_first_sync_downloads_everything_and_serves_it_same_origin(upstream):
    assert not sa.is_ready()
    async with upstream.client() as client:
        result = await sa.sync_scanner_assets(client)

    assert sa.is_ready()
    assert result["downloaded"] == 3 + 6  # three pinned files; base + two updates, two files each
    for asset in upstream.pinned:
        assert (sa.root() / asset.path).read_bytes() == upstream.files[asset.url]

    entry = _served_feed()["families"]["milo1"]["catalogs"]["scryfall/mtg"]
    reference = entry["base"]["assets"]["embeddings"]
    # Same-origin path the page can fetch under connect-src 'self'; size and hash untouched, since
    # the browser client re-verifies each file against them.
    assert reference["url"] == "/scan/rt/catalog/scryfall-mtg/version/3/base/embeddings.f16.gz"
    upstream_ref = upstream.feed["families"]["milo1"]["catalogs"]["scryfall/mtg"]
    assert reference["sha256"] == upstream_ref["base"]["assets"]["embeddings"]["sha256"]
    assert "http" not in json.dumps(entry)

    status = sa.status()
    assert (status["ready"], status["catalog_version"], status["catalog_rows"]) == (True, 3, 1003)


@pytest.mark.asyncio
async def test_only_the_mtg_catalog_is_mirrored(upstream):
    async with upstream.client() as client:
        await sa.sync_scanner_assets(client)
    assert list(_served_feed()["families"]["milo1"]["catalogs"]) == ["scryfall/mtg"]


@pytest.mark.asyncio
async def test_a_recent_sync_is_not_repeated_but_force_checks_again(upstream):
    async with upstream.client() as client:
        await sa.sync_scanner_assets(client)
        upstream.requests.clear()

        assert (await sa.sync_scanner_assets(client))["skipped"] is True
        assert upstream.requests == []

        result = await sa.sync_scanner_assets(client, force=True)
    # A forced check reads the feed and finds every file already in place.
    assert upstream.requests == [sa.FEED_URL]
    assert result["downloaded"] == 0


@pytest.mark.asyncio
async def test_a_new_catalog_version_is_fetched_and_the_old_one_pruned(upstream):
    async with upstream.client() as client:
        await sa.sync_scanner_assets(client)
        assert any("/version/2/" in path for path in _catalog_files())

        upstream.publish(version=5, updates=(5,))
        await sa.sync_scanner_assets(client, force=True)

    files = _catalog_files()
    assert "catalog/scryfall-mtg/version/5/base/embeddings.f16.gz" in files
    assert not any("/version/2/" in path or "/version/3/" in path for path in files)
    assert sa.status()["catalog_version"] == 5


@pytest.mark.asyncio
async def test_a_missing_pinned_file_is_restored(upstream):
    async with upstream.client() as client:
        await sa.sync_scanner_assets(client)
        (sa.root() / upstream.pinned[0].path).unlink()
        assert not sa.is_ready()
        # Not "recently checked, nothing to do": an incomplete mirror is always repaired.
        result = await sa.sync_scanner_assets(client)
    assert result["downloaded"] == 1 and sa.is_ready()


# --- refusals ------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_pinned_file_with_the_wrong_contents_is_refused(upstream):
    asset = upstream.pinned[1]
    upstream.files[asset.url] = b"x" * asset.size  # right length, wrong bytes
    async with upstream.client() as client:
        with pytest.raises(sa.ScannerAssetError, match="sha256"):
            await sa.sync_scanner_assets(client)
    assert not (sa.root() / asset.path).exists()
    assert not list(sa.root().rglob("*.part"))
    assert not sa.is_ready()
    assert sa.status()["progress"]["state"] == "error"


@pytest.mark.asyncio
async def test_a_download_larger_than_declared_is_cut_off(upstream):
    asset = upstream.pinned[0]
    upstream.files[asset.url] = upstream.files[asset.url] + b"and then a great deal more"
    async with upstream.client() as client:
        with pytest.raises(sa.ScannerAssetError, match="larger than expected"):
            await sa.sync_scanner_assets(client)
    assert not (sa.root() / asset.path).exists()


@pytest.mark.asyncio
async def test_a_failed_refresh_leaves_the_working_mirror_in_place(upstream):
    async with upstream.client() as client:
        await sa.sync_scanner_assets(client)
        before = _served_feed()

        upstream.publish(version=6, updates=())
        broken = f"{PREFIX}scryfall-mtg/version/6/base/records.jsonl.gz"
        upstream.files[broken] = b"corrupted in transit!!"[: len(upstream.files[broken])]
        with pytest.raises(sa.ScannerAssetError):
            await sa.sync_scanner_assets(client, force=True)

    # The feed is written last, so the browser is still pointed at files that are all present.
    assert _served_feed() == before
    assert sa.is_ready()
    assert "catalog/scryfall-mtg/version/3/base/embeddings.f16.gz" in _catalog_files()


@pytest.mark.asyncio
async def test_a_catalog_built_with_another_model_is_refused(upstream):
    upstream.feed["families"]["milo1"]["embedding"]["model"] = "milo-2.0.0@sha256:" + "0" * 64
    async with upstream.client() as client:
        with pytest.raises(sa.ScannerAssetError, match="different embedding model"):
            await sa.sync_scanner_assets(client)
    assert not (sa.root() / sa.FEED_PATH).exists()


@pytest.mark.parametrize("url", [
    "https://evil.example/catalog-v2/scryfall-mtg/version/1/base/embeddings.f16.gz",
    PREFIX + "../../../etc/passwd",
    PREFIX + "scryfall-mtg/../../state.json",
    PREFIX + "",
    PREFIX + "scryfall-mtg//embeddings.f16.gz?x=1",
    "/scan/rt/catalog/local.gz",
    None,
])
def test_feed_urls_outside_the_catalog_tree_are_refused(url):
    """The feed is remote input, and each URL in it becomes a request and a filename."""
    with pytest.raises(sa.ScannerAssetError):
        sa._catalog_path(url)


def test_a_feed_url_maps_into_the_catalog_directory():
    url = PREFIX + "scryfall-mtg/version/100/base/embeddings.f16.gz"
    assert sa._catalog_path(url) == "catalog/scryfall-mtg/version/100/base/embeddings.f16.gz"


@pytest.mark.parametrize("change", [
    {"size": -1}, {"size": "12"}, {"size": True}, {"size": sa.MAX_CATALOG_FILE_BYTES + 1},
    {"sha256": "abc"}, {"sha256": None}, {"sha256": "Z" * 64},
])
def test_feed_entries_with_a_bad_size_or_hash_are_refused(upstream, change):
    entry = upstream.feed["families"]["milo1"]["catalogs"]["scryfall/mtg"]
    entry["base"]["assets"]["records"].update(change)
    with pytest.raises(sa.ScannerAssetError, match="invalid size or hash"):
        sa.plan_catalog(upstream.feed)


@pytest.mark.parametrize("feed", [
    {}, {"families": {}}, {"families": {"milo1": {"embedding": None}}},
    {"families": {"milo1": {"embedding": {"model": sa.MILO_SHA256, "dimensions": 128},
                            "catalogs": {}}}},
    {"families": {"milo1": {"embedding": {"model": sa.MILO_SHA256, "dimensions": 128},
                            "catalogs": {"scryfall/mtg": {"base": {"assets": []}}}}}},
])
def test_a_feed_in_an_unexpected_shape_is_refused_not_crashed_on(feed):
    with pytest.raises(sa.ScannerAssetError):
        sa.plan_catalog(feed)


@pytest.mark.asyncio
async def test_an_unreachable_feed_is_reported_as_a_sync_failure(upstream):
    def down(request):
        raise httpx.ConnectError("no route", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(down)) as client:
        with pytest.raises(sa.ScannerAssetError, match="could not reach"):
            await sa.sync_scanner_assets(client)
    assert sa.status()["progress"]["state"] == "error"


def test_the_pins_agree_with_the_manifest_the_worker_reads():
    """The manifest tells the browser which model bytes to expect; it must describe the pins."""
    by_path = {a.path: a for a in sa.PINNED_ASSETS}
    for key in ("detector", "milo"):
        asset = by_path["assets/" + sa.MANIFEST["models"][key]]
        assert sa.MANIFEST["model_hashes"][key] == f"sha256:{asset.sha256}"
        assert sa.MANIFEST["model_sizes"][key] == asset.size
    assert all(a.url.startswith("https://") for a in sa.PINNED_ASSETS)
