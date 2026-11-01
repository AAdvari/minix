"""Shared OIDC test fixtures: a fake IdP served through ``httpx.MockTransport``.

Import the fixtures into a test module (``from tests.oidc_fakes import ...``)
so pytest discovers them there. ``FakeIdp.handlers`` is keyed by the request
path relative to the issuer (``/token``, ``/jwks``, ...) and may be overridden
per test.
"""
import time
from typing import Callable
from urllib.parse import urlparse

import httpx
import pytest
from authlib.jose import JsonWebKey, jwt

from minix.core.modules.oidc.config import OidcConfig
from minix.core.modules.oidc.services.oidc_discovery_service import OidcDiscovery
from minix.core.modules.oidc.services.oidc_user_service import OidcUserService
from minix.core.registry import Registry

ISSUER = "https://idp.example/realms/test"
CLIENT_ID = "kinetix"
SESSION_SECRET = "unit-test-secret"
KID = "test-key"
_MISSING = object()


class FakeIdp:
    def __init__(self, signing_key) -> None:
        self.handlers: dict[str, Callable[[httpx.Request], httpx.Response]] = {}
        self.requests: list[httpx.Request] = []
        self._issuer_path = urlparse(ISSUER).path
        public = {"keys": [signing_key.as_dict(is_private=False)]}
        self.handlers["/.well-known/openid-configuration"] = lambda r: httpx.Response(200, json={
            "issuer": ISSUER,
            "authorization_endpoint": f"{ISSUER}/auth",
            "token_endpoint": f"{ISSUER}/token",
            "jwks_uri": f"{ISSUER}/jwks",
            "end_session_endpoint": f"{ISSUER}/logout",
            "revocation_endpoint": f"{ISSUER}/revoke",
        })
        self.handlers["/jwks"] = lambda r: httpx.Response(200, json=public)

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            path = request.url.path.removeprefix(self._issuer_path)
            handler = self.handlers.get(path)
            if handler is None:
                return httpx.Response(404, json={"error": "not_found"})
            return handler(request)

        return httpx.MockTransport(handle)


@pytest.fixture()
def signing_key():
    return JsonWebKey.generate_key("RSA", 2048, options={"kid": KID}, is_private=True)


@pytest.fixture()
def fake_idp(signing_key):
    return FakeIdp(signing_key)


@pytest.fixture()
def discovery(fake_idp):
    config = OidcConfig(
        issuer=ISSUER,
        client_id=CLIENT_ID,
        audience=CLIENT_ID,
        session_secret=SESSION_SECRET,
        role_claim="realm_access.roles",
        cookie_secure=False,
    )
    disc = OidcDiscovery()
    disc.set_config(config)
    disc.set_transport(fake_idp.transport())
    registry = Registry()
    keys = (OidcDiscovery, OidcUserService)
    saved = {
        k: (registry.registry.get(k, _MISSING), registry._factories.get(k, _MISSING))
        for k in keys
    }
    registry.register(OidcDiscovery, disc)
    registry.register(OidcUserService, None)  # skip DB upsert
    yield disc
    # Restore whatever was registered before so tests do not leak global state.
    for key, (value, factory) in saved.items():
        registry.registry.pop(key, None)
        registry._factories.pop(key, None)
        if value is not _MISSING:
            registry.registry[key] = value
        if factory is not _MISSING:
            registry._factories[key] = factory


def make_token(signing_key, **overrides) -> str:
    now = int(time.time())
    payload = {
        "iss": ISSUER,
        "aud": CLIENT_ID,
        "sub": "user-123",
        "email": "u@example.com",
        "name": "Test User",
        "exp": now + 3600,
        "iat": now,
        "realm_access": {"roles": ["admin"]},
    }
    payload.update(overrides)
    header = {"alg": "RS256", "kid": KID}
    return jwt.encode(header, payload, signing_key).decode("utf-8")
