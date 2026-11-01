import asyncio
import threading

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session
from starlette.requests import Request

from minix.core.conf import settings
from minix.core.modules.oidc import dependencies
from minix.core.modules.oidc.dependencies import resolve_oidc_context
from minix.core.modules.oidc.services.oidc_user_service import OidcUserService
from minix.core.registry import Registry
from tests.oidc_fakes import ISSUER, discovery, fake_idp, make_token, signing_key  # noqa: F401


def _request(token: str) -> Request:
    return Request({
        "type": "http",
        "headers": [(b"authorization", f"Bearer {token}".encode())],
    })


class FakeService:
    def __init__(self):
        self.upserts = []

    def upsert(self, **kwargs):
        self.upserts.append(kwargs)

    def ensure_table(self):
        raise AssertionError("ensure_table must not run on the request path")


@pytest.fixture()
def fake_service(discovery):  # noqa: F811
    service = FakeService()
    Registry().register(OidcUserService, service)
    dependencies._reset_upsert_cache()
    yield service
    dependencies._reset_upsert_cache()


def test_verify_runs_off_event_loop(discovery, signing_key, monkeypatch):  # noqa: F811
    seen = {}
    original = discovery.verify_jwt

    def spy(token):
        seen["verify"] = threading.get_ident()
        return original(token)

    monkeypatch.setattr(discovery, "verify_jwt", spy)

    async def run():
        seen["loop"] = threading.get_ident()
        return await resolve_oidc_context(_request(make_token(signing_key)))

    assert asyncio.run(run()) is not None
    assert seen["verify"] != seen["loop"]


def test_upsert_skipped_when_unchanged(fake_service, signing_key):
    token = make_token(signing_key)
    asyncio.run(resolve_oidc_context(_request(token)))
    asyncio.run(resolve_oidc_context(_request(token)))
    assert len(fake_service.upserts) == 1

    asyncio.run(resolve_oidc_context(_request(make_token(signing_key, email="new@example.com"))))
    assert len(fake_service.upserts) == 2


def test_upsert_cache_expires(fake_service, signing_key, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(dependencies.time, "monotonic", lambda: now[0])
    token = make_token(signing_key)
    asyncio.run(resolve_oidc_context(_request(token)))
    now[0] += 301
    asyncio.run(resolve_oidc_context(_request(token)))
    assert len(fake_service.upserts) == 2


def test_no_table_creation_on_request_path(fake_service, signing_key):
    # FakeService.ensure_table raises; a successful resolve proves it isn't called.
    assert asyncio.run(resolve_oidc_context(_request(make_token(signing_key)))) is not None


class _StubRepository:
    def __init__(self):
        self.engine = create_engine("sqlite://")

    def get_session(self):
        return Session(self.engine)


@pytest.mark.parametrize("enabled", [True, False])
def test_service_creates_table_only_when_enabled(monkeypatch, enabled):
    monkeypatch.setattr(settings, "OIDC_ISSUER", ISSUER)
    monkeypatch.setattr(settings, "OIDC_AUTO_CREATE_TABLE", enabled)
    repo = _StubRepository()
    OidcUserService(repo)
    assert inspect(repo.engine).has_table("oidc_users") is enabled


# --- I2: concurrent first upserts for the same sub must not 500 -------------

class _SqliteConnector:
    def __init__(self):
        from sqlalchemy.pool import StaticPool

        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )

    def get_session(self):
        return Session(self.engine)


@pytest.fixture()
def sqlite_user_service(monkeypatch):
    from minix.core.modules.oidc.entities import OidcUserEntity
    from minix.core.modules.oidc.repositories import OidcUserRepository

    monkeypatch.setattr(settings, "OIDC_ISSUER", ISSUER)
    monkeypatch.setattr(settings, "OIDC_AUTO_CREATE_TABLE", True)
    repo = OidcUserRepository(OidcUserEntity, _SqliteConnector())
    return OidcUserService(repo)


def test_upsert_survives_concurrent_insert(sqlite_user_service, monkeypatch):
    from minix.core.modules.oidc.entities import OidcUserEntity

    service = sqlite_user_service
    repo = service.repository
    original_get = repo.get_by_sub
    raced = {"done": False}

    def racing_get_by_sub(sub):
        found = original_get(sub)
        if found is None and not raced["done"]:
            # Another worker inserts the same sub between our read and write.
            raced["done"] = True
            with repo.get_session() as session:
                session.add(OidcUserEntity(sub=sub, email="old@example.com", role="user"))
                session.commit()
        return found

    monkeypatch.setattr(repo, "get_by_sub", racing_get_by_sub)
    user = service.upsert(sub="race-1", email="new@example.com", name="N", role="admin")
    assert raced["done"] is True
    assert user.sub == "race-1"
    assert user.email == "new@example.com"
    assert user.role == "admin"
    rows = repo.get_by(sub="race-1")
    assert len(rows) == 1 and rows[0].email == "new@example.com"
