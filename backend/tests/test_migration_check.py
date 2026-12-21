"""The startup check for pending database migrations, and the admin button that applies them."""

import pytest
import pytest_asyncio
from alembic.script import ScriptDirectory
from sqlalchemy import text
from src.db import engine
from src.main import _check_has_pending_migrations
from src.migrations import alembic_config


@pytest_asyncio.fixture
async def alembic_version():
    """An ``alembic_version`` table the test can stamp. The suite's schema is built from the ORM
    metadata, so it normally has none."""
    async def stamp(*revisions: str) -> None:
        async with engine.begin() as conn:
            await conn.execute(text(
                "CREATE TABLE IF NOT EXISTS alembic_version (version_num varchar(64) PRIMARY KEY)"))
            await conn.execute(text("DELETE FROM alembic_version"))
            for rev in revisions:
                await conn.execute(text("INSERT INTO alembic_version VALUES (:rev)"), {"rev": rev})

    yield stamp
    async with engine.begin() as conn:
        await conn.execute(text("DROP TABLE IF EXISTS alembic_version"))


def _heads() -> list[str]:
    return list(ScriptDirectory.from_config(alembic_config()).get_heads())


@pytest.mark.asyncio
async def test_a_database_alembic_never_touched_is_reported_empty():
    assert await _check_has_pending_migrations() == (True, "empty_db")


@pytest.mark.asyncio
async def test_a_database_at_head_has_nothing_pending(alembic_version):
    await alembic_version(*_heads())
    assert await _check_has_pending_migrations() == (False, "up_to_date")


@pytest.mark.asyncio
async def test_a_database_behind_head_is_reported_stale(alembic_version):
    script = ScriptDirectory.from_config(alembic_config())
    older = script.get_revision(_heads()[0]).down_revision
    older = older[0] if isinstance(older, tuple) else older
    await alembic_version(older)
    assert await _check_has_pending_migrations() == (True, "stale_version")


@pytest.mark.asyncio
async def test_an_unreachable_database_counts_as_pending(monkeypatch):
    def broken():
        raise ConnectionError("database is down")

    monkeypatch.setattr("src.db.SessionLocal", broken)
    assert await _check_has_pending_migrations() == (True, "check_failed")


@pytest.mark.asyncio
async def test_applying_migrations_rechecks_and_refreshes_the_page(client, monkeypatch):
    ran = []
    monkeypatch.setattr("src.routes.admin.execute_migrations", lambda: ran.append(True))

    async def recheck():
        return False, "up_to_date"

    monkeypatch.setattr("src.main._check_has_pending_migrations", recheck)
    from src.main import app
    app.state.pending_migrations = True

    resp = await client.post("/admin/migrations/apply")

    assert resp.status_code == 200
    assert resp.json()["status"] == "success"
    assert resp.headers["HX-Refresh"] == "true"
    assert ran == [True]
    assert app.state.pending_migrations is False
    assert app.state.migration_type == "up_to_date"


@pytest.mark.asyncio
async def test_a_failed_migration_is_reported(client, monkeypatch):
    def boom():
        raise RuntimeError("revision 0049 failed")

    monkeypatch.setattr("src.routes.admin.execute_migrations", boom)
    resp = await client.post("/admin/migrations/apply")
    assert resp.status_code == 500
    assert "revision 0049 failed" in resp.json()["detail"]
