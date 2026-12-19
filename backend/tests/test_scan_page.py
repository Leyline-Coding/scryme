"""The web scanner's routes (web scanner): the page, its runtime files, lookups and the commit.

Recognition itself runs in the browser and is not exercised here. What these pin is the server's
side of the bargain: the runtime prefix serves the scanner and nothing else, a recognised id is
described from the local card data, and a tray is added exactly once.
"""

import pytest
from sqlalchemy import select
from src import scanner_assets as sa
from src.config import get_settings
from src.models import Box, Card, CollectionCard, ScanBatch
from src.scryfall.mapping import card_to_columns

BOLT = "00000000-0000-0000-0000-00000000cb01"
BOLT_OLD = "00000000-0000-0000-0000-00000000cb02"
ELVES = "00000000-0000-0000-0000-00000000cb03"
ORACLE_BOLT = "00000000-0000-0000-0000-0000000000b0"

_CARDS = [
    {"id": BOLT, "oracle_id": ORACLE_BOLT, "name": "Lightning Bolt", "set": "mh2",
     "set_name": "Modern Horizons 2", "collector_number": "122", "released_at": "2021-06-18",
     "finishes": ["nonfoil", "foil", "etched"],
     "image_uris": {"normal": "https://cards.scryfall.io/normal/bolt.jpg"}},
    {"id": BOLT_OLD, "oracle_id": ORACLE_BOLT, "name": "Lightning Bolt", "set": "lea",
     "set_name": "Limited Edition Alpha", "collector_number": "161", "released_at": "1993-08-05",
     "finishes": ["nonfoil"]},
    {"id": ELVES, "name": "Llanowar Elves", "set": "m19", "collector_number": "314",
     "released_at": "2018-07-13", "finishes": ["nonfoil", "foil"]},
]


async def _seed(session):
    for raw in _CARDS:
        session.add(Card(**card_to_columns(raw)))
    await session.commit()


async def _stacks(session):
    return list((await session.execute(select(CollectionCard))).scalars().all())


@pytest.fixture
def mirror(tmp_path, monkeypatch):
    """A data directory holding a (tiny) complete mirror."""
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    monkeypatch.setattr(sa, "_progress", {"state": "idle", "message": "", "done": 0, "total": 0})
    base = sa.root()
    for asset in sa.PINNED_ASSETS:
        (base / asset.path).parent.mkdir(parents=True, exist_ok=True)
        with (base / asset.path).open("wb") as handle:
            handle.truncate(asset.size)  # sparse: the right length without writing 27 MB
    (base / "catalog").mkdir(parents=True, exist_ok=True)
    (base / sa.FEED_PATH).write_text('{"families": {}}')
    (base / sa.MANIFEST_PATH).write_text('{"version": "test"}')
    (base / sa.STATE_PATH).write_text('{"catalog_version": 7, "catalog_rows": 42}')
    return base


# --- the page ------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_page_offers_the_download_before_the_scanner_is_set_up(client, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    resp = await client.get("/scan")
    assert resp.status_code == 200
    assert "Download scanner data" in resp.text
    assert '"ready": false' in resp.text


@pytest.mark.asyncio
async def test_page_script_url_changes_with_the_script(client, tmp_path, monkeypatch):
    """Static files are cached for a day, so the page's script URL has to change when it does."""
    from src.routes import scan as scan_routes

    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    monkeypatch.setattr(scan_routes, "_script_version", lambda: "abc123")
    resp = await client.get("/scan")
    assert '/static/scan.js?v=abc123"' in resp.text
    monkeypatch.undo()
    assert scan_routes._script_version() not in ("", "0")


@pytest.mark.asyncio
async def test_page_reports_a_ready_mirror_and_existing_locations(client, session, mirror):
    session.add(Box(name="Box <A>"))
    await session.commit()
    resp = await client.get("/scan")
    assert '"ready": true' in resp.text
    # Offered as a suggestion, and escaped: a location name is user text.
    assert 'value="Box &lt;A&gt;"' in resp.text
    assert "Box <A>" not in resp.text


@pytest.mark.asyncio
async def test_read_only_page_cannot_download_or_commit(client, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    monkeypatch.setattr(get_settings(), "read_only", True)
    resp = await client.get("/scan")
    assert resp.status_code == 200
    assert "Download scanner data" not in resp.text
    assert (await client.post("/scan/assets/sync")).status_code == 403
    body = {"rows": [{"scryfall_id": BOLT}]}
    assert (await client.post("/scan/commit", json=body)).status_code == 403


@pytest.mark.asyncio
async def test_every_scanner_route_is_gone_when_the_scanner_is_disabled(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "scanner_enabled", False)
    for path in ("/scan", "/scan/rt/scanner.worker.mjs", "/scan/assets/status",
                 f"/scan/lookup?id={BOLT}", f"/scan/printings/{BOLT}"):
        assert (await client.get(path)).status_code == 404, path
    assert (await client.post("/scan/assets/sync")).status_code == 404
    assert (await client.post("/scan/commit", json={"rows": []})).status_code == 404


# --- runtime files -------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_runtime_serves_vendored_code_and_mirrored_data_from_one_prefix(client, mirror):
    worker = await client.get("/scan/rt/scanner.worker.mjs")
    assert worker.status_code == 200
    assert worker.headers["content-type"].startswith("text/javascript")
    # The vendored worker carries scryme's change: it takes its catalog feed from the page.
    assert "catalogFeedUrl" in worker.text

    library = await client.get("/scan/rt/lib/collectorvision-catalog-v2.mjs")
    runtime = await client.get("/scan/rt/vendor/onnxruntime-web/ort.webgpu.min.mjs")
    assert library.status_code == runtime.status_code == 200

    # The binary sits beside the vendored loader, though it lives in the data directory.
    wasm = await client.get("/scan/rt/vendor/onnxruntime-web/ort-wasm-simd-threaded.asyncify.wasm")
    assert wasm.status_code == 200
    assert wasm.headers["content-type"] == "application/wasm"

    feed = await client.get("/scan/rt/catalog/catalog-feed-v2.json")
    assert feed.json() == {"families": {}}
    assert feed.headers["cache-control"] == "no-cache"


@pytest.mark.parametrize("path", [
    "state.json",                         # the mirror's own bookkeeping
    "LICENSE", "scryme.patch",            # not a served file type
    "assets/models/milo.onnx.part",       # a half-written download
    "../../templates/scan.html",
    "..%2f..%2fapp.css",
    "%2e%2e/%2e%2e/vendor/NOTICE.md",
    "assets/../../state.json",
    "/etc/hostname.json",
    "nothing/here.mjs",
    "",
])
@pytest.mark.asyncio
async def test_runtime_serves_nothing_else(client, mirror, path):
    (mirror / "assets/models/milo.onnx.part").write_bytes(b"partial")
    assert (await client.get(f"/scan/rt/{path}")).status_code == 404


@pytest.mark.asyncio
async def test_runtime_will_not_follow_a_link_out_of_the_data_directory(client, mirror, tmp_path):
    # This test needs to be run on a system that allows symlinks or we need to skip this
    try:
        secret = tmp_path / "outside.json"
        secret.write_text('{"secret": true}')
        (mirror / "assets" / "leak.json").symlink_to(secret)
        assert (await client.get("/scan/rt/assets/leak.json")).status_code == 404
    except OSError as e:
        # Skip test if symlinks are not supported on this platform (like Windows)
        if e.winerror == 1314:  # A required privilege is not held by the client
            pytest.skip("Symlinks not supported on this platform")
        raise


# --- the first-run download ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_sync_starts_in_the_background_and_reports_progress(client, mirror, monkeypatch):
    started = []
    monkeypatch.setattr(sa, "start_background_sync", lambda: started.append(True) or True)
    resp = await client.post("/scan/assets/sync")
    assert resp.status_code == 202 and started == [True]
    status = (await client.get("/scan/assets/status")).json()
    assert status["ready"] is True and status["catalog_version"] == 7


@pytest.mark.asyncio
async def test_a_second_sync_request_does_not_start_a_second_download(mirror, monkeypatch):
    calls = []

    async def fake_sync(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(sa, "sync_scanner_assets", fake_sync)
    assert sa.start_background_sync() is True
    assert sa.start_background_sync() is False
    for task in list(sa._tasks):
        await task
    assert calls == [{"force": True}]


# --- describing a recognised card ----------------------------------------------------------------

@pytest.mark.asyncio
async def test_lookup_describes_known_cards_and_names_the_unknown(client, session):
    await _seed(session)
    await client.post("/scan/commit", json={"rows": [{"scryfall_id": BOLT, "quantity": 3}]})
    stranger = "00000000-0000-0000-0000-0000000fffff"

    resp = await client.get("/scan/lookup", params={"id": [BOLT, stranger, "not-an-id"]})
    body = resp.json()
    assert body["unknown"] == [stranger, "not-an-id"]
    (card,) = body["cards"]
    assert card["name"] == "Lightning Bolt" and card["set"] == "mh2"
    assert card["collector_number"] == "122" and card["set_name"] == "Modern Horizons 2"
    assert card["finishes"] == ["normal", "foil", "etched"]  # scryme's words, not Scryfall's
    assert card["image"] == "https://cards.scryfall.io/normal/bolt.jpg"
    assert card["owned"] == 3


@pytest.mark.asyncio
async def test_lookup_is_bounded(client):
    ids = [f"00000000-0000-0000-0000-{n:012d}" for n in range(101)]
    assert (await client.get("/scan/lookup", params={"id": ids})).status_code == 422
    assert (await client.get("/scan/lookup")).json() == {"cards": [], "unknown": []}


@pytest.mark.asyncio
async def test_printings_lists_the_same_card_newest_first(client, session):
    await _seed(session)
    body = (await client.get(f"/scan/printings/{BOLT_OLD}")).json()
    assert [p["scryfall_id"] for p in body["printings"]] == [BOLT, BOLT_OLD]
    assert body["printings"][1]["finishes"] == ["normal"]

    assert (await client.get("/scan/printings/not-an-id")).status_code == 404
    assert (await client.get(f"/scan/printings/{ELVES[:-1]}9")).status_code == 404


# --- adding the tray -----------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_commit_adds_the_tray_at_its_location(client, session):
    await _seed(session)
    resp = await client.post("/scan/commit", json={
        "location": "  Box A ",
        "rows": [
            {"scryfall_id": BOLT, "quantity": 2, "finish": "foil", "condition": "near_mint"},
            {"scryfall_id": ELVES},
        ],
    })
    body = resp.json()
    assert resp.status_code == 200
    assert (body["matched"], body["total_quantity"], body["location"]) == (2, 3, "Box A")

    stacks = {str(s.scryfall_id): s for s in await _stacks(session)}
    assert (stacks[BOLT].quantity, stacks[BOLT].finish, stacks[BOLT].condition) == (
        2, "foil", "near_mint")
    assert stacks[ELVES].quantity == 1 and stacks[ELVES].finish == "normal"
    box = await session.scalar(select(Box).where(Box.name == "Box A"))
    assert box is not None and stacks[BOLT].location is not None


@pytest.mark.asyncio
async def test_a_repeated_commit_with_the_same_key_adds_the_cards_once(client, session):
    """A double tap, or a retry after the connection dropped, must not double the tray."""
    await _seed(session)
    send = {"json": {"rows": [{"scryfall_id": BOLT, "quantity": 4}]},
            "headers": {"Idempotency-Key": "tray-1"}}
    first = (await client.post("/scan/commit", **send)).json()
    second = (await client.post("/scan/commit", **send)).json()

    assert first["replayed"] is False and second["replayed"] is True
    assert second["total_quantity"] == 4
    assert [s.quantity for s in await _stacks(session)] == [4]
    assert len((await session.execute(select(ScanBatch))).scalars().all()) == 1


@pytest.mark.asyncio
async def test_commit_reports_cards_it_could_not_match(client, session):
    await _seed(session)
    resp = await client.post("/scan/commit", json={"rows": [
        {"scryfall_id": "00000000-0000-0000-0000-0000000fffff"}, {"scryfall_id": ELVES},
    ]})
    body = resp.json()
    assert (body["matched"], body["unmatched"]) == (1, 1)
    assert [s.quantity for s in await _stacks(session)] == [1]


@pytest.mark.asyncio
async def test_commit_refuses_an_empty_or_oversized_tray(client):
    assert (await client.post("/scan/commit", json={"rows": []})).status_code == 400
    rows = [{"scryfall_id": BOLT}] * 501
    assert (await client.post("/scan/commit", json={"rows": rows})).status_code == 413
    assert (await client.post("/scan/commit", json={"rows": [{"quantity": 1}]})).status_code == 422


# --- the request boundary still applies ----------------------------------------------------------

@pytest.mark.asyncio
async def test_scanner_is_behind_login_when_a_token_is_set(client, session, monkeypatch):
    """Unlike ``/api/v1/scan``, the page's routes use the browser session — and need one."""
    await _seed(session)
    monkeypatch.setattr(get_settings(), "api_token", "s3cret-token")
    body = {"rows": [{"scryfall_id": BOLT}]}

    assert (await client.get("/scan", follow_redirects=False)).status_code in (303, 401)
    assert (await client.get("/scan/rt/scanner.worker.mjs")).status_code == 401
    assert (await client.post("/scan/commit", json=body)).status_code == 401
    assert await _stacks(session) == []

    await client.post("/login", data={"token": "s3cret-token", "next": "/"})
    assert (await client.get("/scan/rt/scanner.worker.mjs")).status_code == 200
    assert (await client.post("/scan/commit", json=body)).status_code == 200
    assert len(await _stacks(session)) == 1


@pytest.mark.asyncio
async def test_a_cross_site_commit_is_refused(client, session):
    await _seed(session)
    resp = await client.post(
        "/scan/commit", json={"rows": [{"scryfall_id": BOLT}]},
        headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
    )
    assert resp.status_code == 403
    assert await _stacks(session) == []
