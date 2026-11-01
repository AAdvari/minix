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
