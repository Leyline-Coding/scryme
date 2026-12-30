"""Update notice for self-hosted installs (#520). No network — the GitHub API is mocked."""

from __future__ import annotations

import httpx
import pytest
import src.scheduler as scheduler
from src import update_check
from src.config import get_settings


def _html_answer() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, text="<html>"))
    )


def _github(payload=None, *, status: int = 200, seen: list | None = None) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, json=payload if payload is not None else {})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "update_check", True)
    monkeypatch.setattr(settings, "read_only", False)
    monkeypatch.setattr(settings, "lan_guard", False)
    monkeypatch.setattr(update_check, "__version__", "0.31.2")
    update_check.reset()
    yield
    update_check.reset()
    scheduler.shutdown_scheduler()


def test_versions_are_plain_x_y_z():
    assert update_check.parse_version("v0.32.0") == (0, 32, 0)
    assert update_check.parse_version("0.32.0") == (0, 32, 0)
    for junk in ["0.32", "v0.32.0-beta.1", "0.32.0\n", "latest", "", None, 32, "1.2.3.4", "V1.2.3"]:
        assert update_check.parse_version(junk) is None, junk
    assert update_check.is_newer("0.31.10", "0.31.9")  # numeric, not lexical
    assert update_check.is_newer("1.0.0", "0.99.99")
    assert not update_check.is_newer("0.31.2", "0.31.2")
    assert not update_check.is_newer("0.31.1", "0.31.2")
    assert not update_check.is_newer("junk", "0.31.2")
    assert not update_check.is_newer("0.32.0", "0.31.2.dev0")


@pytest.mark.asyncio
async def test_newer_release_produces_a_notice():
    seen: list[httpx.Request] = []
    client = _github({"tag_name": "v0.32.0", "html_url": "https://evil.example/x"}, seen=seen)
    assert await update_check.refresh(client) == "0.32.0"

    assert str(seen[0].url) == update_check.LATEST_RELEASE_API
    assert seen[0].headers["accept"] == "application/vnd.github+json"
    notice = update_check.available_update()
    assert notice is not None
    assert (notice.version, notice.current) == ("0.32.0", "0.31.2")
    # Built from the version alone; the URL in the response is never used.
    assert notice.release_url == "https://github.com/Leyline-Coding/scryme/releases/tag/v0.32.0"
    assert notice.guide_url.startswith("https://docs.scryme.app/")


@pytest.mark.asyncio
@pytest.mark.parametrize("tag", ["v0.31.2", "v0.31.1", "v0.30.9"])
async def test_same_or_older_release_shows_nothing(tag):
    await update_check.refresh(_github({"tag_name": tag}))
    assert update_check.available_update() is None


def test_nothing_is_shown_before_the_first_check():
    assert update_check.available_update() is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "client",
    [
        _github(status=500),
        _github(status=403),  # rate-limited
        _github({"tag_name": "nightly"}),
        _github({"tag_name": "v0.33.0-rc.1"}),
        _github({"name": "no tag"}),
        _github(["not", "an", "object"]),
        _html_answer(),
    ],
)
async def test_a_failed_or_unreadable_check_keeps_the_previous_answer(client):
    await update_check.refresh(_github({"tag_name": "v0.32.0"}))
    assert await update_check.refresh(client) == "0.32.0"
    assert update_check.available_update().version == "0.32.0"


@pytest.mark.asyncio
async def test_a_network_error_is_swallowed():
    def boom(request):
        raise httpx.ConnectError("no route", request=request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(boom))
    assert await update_check.refresh(client) is None
    assert update_check.available_update() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("setting", ["read_only", "lan_guard"])
async def test_never_asks_in_read_only_mode_or_the_desktop_app(monkeypatch, setting):
    await update_check.refresh(_github({"tag_name": "v0.32.0"}))
    monkeypatch.setattr(get_settings(), setting, True)
    assert update_check.enabled() is False
    assert update_check.available_update() is None  # an answer learned earlier is not shown either

    seen: list[httpx.Request] = []
    assert await update_check.refresh(_github({"tag_name": "v0.33.0"}, seen=seen)) is None
    assert seen == []


@pytest.mark.asyncio
async def test_opt_out_makes_no_request(monkeypatch):
    monkeypatch.setattr(get_settings(), "update_check", False)
    seen: list[httpx.Request] = []
    assert await update_check.refresh(_github({"tag_name": "v0.32.0"}, seen=seen)) is None
    assert seen == []
    assert update_check.available_update() is None


@pytest.mark.asyncio
async def test_refresh_without_a_client_uses_httpx_with_the_app_user_agent(monkeypatch):
    seen: list[httpx.Request] = []
    real_client = httpx.AsyncClient

    def fake_client(**kwargs):
        def handler(request):
            seen.append(request)
            return httpx.Response(200, json={"tag_name": "v0.32.0"})

        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(update_check.httpx, "AsyncClient", fake_client)
    assert await update_check.refresh() == "0.32.0"
    assert seen[0].headers["user-agent"].startswith("scryme/")


@pytest.mark.asyncio
async def test_scheduler_registers_the_check_only_when_enabled(monkeypatch):
    sched = scheduler.start_scheduler(refresh_hours=24)
    assert sched.get_job("update_check") is not None
    scheduler.shutdown_scheduler()

    monkeypatch.setattr(get_settings(), "update_check", False)
    sched = scheduler.start_scheduler(refresh_hours=24)
    assert sched.get_job("update_check") is None


@pytest.mark.asyncio
async def test_scheduled_job_refreshes_and_never_raises(monkeypatch):
    calls = []

    async def ok():
        calls.append("refresh")

    monkeypatch.setattr(update_check, "refresh", ok)
    await scheduler._update_check_job()
    assert calls == ["refresh"]

    async def boom():
        raise RuntimeError("unexpected")

    monkeypatch.setattr(update_check, "refresh", boom)
    await scheduler._update_check_job()  # logged, not raised


@pytest.mark.asyncio
async def test_notice_appears_on_settings_and_status_pages(client):
    for path in ("/settings?tab=instance", "/admin"):
        assert "is available" not in (await client.get(path)).text

    await update_check.refresh(_github({"tag_name": "v0.32.0"}))
    for path in ("/settings?tab=instance", "/admin"):
        page = (await client.get(path)).text
        assert "scryme 0.32.0 is available" in page, path
        assert "This instance runs 0.31.2" in page
        assert 'href="https://github.com/Leyline-Coding/scryme/releases/tag/v0.32.0"' in page
        assert 'href="https://docs.scryme.app/getting-started/self-hosting/#upgrading"' in page


@pytest.mark.asyncio
async def test_settings_lists_whether_the_check_is_on(client, monkeypatch):
    page = (await client.get("/settings?tab=instance")).text
    assert "Update check" in page
    monkeypatch.setattr(get_settings(), "update_check", False)
    assert update_check.enabled() is False
    assert (await client.get("/settings?tab=instance")).status_code == 200
