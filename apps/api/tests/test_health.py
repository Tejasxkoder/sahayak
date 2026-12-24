import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from sahayak import __version__
from sahayak.core.config import Settings
from sahayak.db.session import make_engine
from sahayak.main import create_app
from support import client_for


async def test_healthz(client: httpx.AsyncClient) -> None:
    response = await client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


async def test_readyz_when_the_database_answers(client: httpx.AsyncClient) -> None:
    response = await client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": "up"}


async def test_readyz_is_503_when_the_database_is_down(settings: Settings) -> None:
    engine: AsyncEngine = make_engine("sqlite+aiosqlite:////no-such-directory/sahayak.db")
    try:
        async with client_for(create_app(settings, engine=engine)) as client:
            readiness = await client.get("/readyz")
            liveness = await client.get("/healthz")
    finally:
        await engine.dispose()
    assert readiness.status_code == 503
    assert readiness.json()["database"] == "down"
    # Liveness must not depend on the database, or a database outage would restart every pod.
    assert liveness.status_code == 200
