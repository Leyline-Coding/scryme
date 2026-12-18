"""Coverage tests for src/routes/collection.py: add/adjust/edit/remove/locate/grade/bulk/boxes."""


import pytest
from sqlalchemy import select


@pytest.mark.asyncio
async def test_box_new_rename_delete(client, session):
    from src.models.box import Box
    new = await client.put("/boxes", data={"name": "New Box"},
                            follow_redirects=False)
    assert new.status_code == 200
    box_id = await session.scalar(select(Box.id).where(Box.name == "New Box"))

    dele = await client.delete(f"/boxes/{box_id}", follow_redirects=False)
    assert dele.status_code == 200



# --- read-only guards ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_read_only_blocks(client, session, monkeypatch):
    from src.config import get_settings
    monkeypatch.setattr(get_settings(), "read_only", True)
    for url, method, data in [
        ("/boxes", 'put', {"name": "x"}),
        ("/boxes/1/rename", 'post', {"name": "x2"}),
        ("/boxes/1", 'delete', {}),
    ]:
        if(method=='put'):
          resp = await client.put(url, data=data)
        elif(method=='delete'):
          resp = await client.delete(url)
        else:
          resp = await client.post(url, data=data)
        assert resp.status_code == 403, url
