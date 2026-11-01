import asyncio
import time

import pytest
from authlib.jose import JsonWebKey, jwt
from fastapi import HTTPException

from minix.core.modules.oidc.config import OidcConfig
from minix.core.modules.oidc.dependencies import (
    OidcContext,
    get_oidc_user,
    resolve_oidc_context,
)
from minix.core.modules.oidc.session import encode_session
from minix.core.modules.oidc.services.oidc_discovery_service import OidcDiscovery
from minix.core.modules.oidc.services.oidc_user_service import OidcUserService
from minix.core.registry import Registry

ISSUER = "https://idp.example/realms/test"
AUDIENCE = "kinetix"
SESSION_SECRET = "unit-test-secret"


class _Req:
    def __init__(self, headers=None, cookies=None):
        self.headers = headers or {}
        self.cookies = cookies or {}


@pytest.fixture()
def signing_key():
    return JsonWebKey.generate_key("RSA", 2048, options={"kid": "test-key"}, is_private=True)


@pytest.fixture()
def discovery(signing_key):
    config = OidcConfig(
        issuer=ISSUER,
        client_id=AUDIENCE,
        audience=AUDIENCE,
        session_secret=SESSION_SECRET,
        role_claim="realm_access.roles",
    )
    disc = OidcDiscovery()
    disc.set_config(config)
    public_jwks = JsonWebKey.import_key_set({"keys": [signing_key.as_dict(is_private=False)]})
    disc.set_jwks(public_jwks)
    Registry().register(OidcDiscovery, disc)
    Registry().register(OidcUserService, None)  # skip DB upsert in unit test
    return disc


def _make_token(signing_key, **overrides):
    now = int(time.time())
    payload = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "user-123",
        "email": "u@example.com",
        "name": "Test User",
        "exp": now + 3600,
        "iat": now,
        "realm_access": {"roles": ["admin"]},
    }
    payload.update(overrides)
    header = {"alg": "RS256", "kid": "test-key"}
    return jwt.encode(header, payload, signing_key).decode("utf-8")


def test_valid_bearer_token_resolves_context(discovery, signing_key):
    token = _make_token(signing_key)
    ctx = asyncio.run(resolve_oidc_context(_Req({"Authorization": f"Bearer {token}"})))
    assert isinstance(ctx, OidcContext)
    assert ctx.user_id == "user-123"
    assert ctx.email == "u@example.com"
    assert ctx.role == "admin"
    assert ctx.is_admin()


def test_wrong_audience_rejected(discovery, signing_key):
    token = _make_token(signing_key, aud="someone-else")
    assert asyncio.run(resolve_oidc_context(_Req({"Authorization": f"Bearer {token}"}))) is None


def test_wrong_issuer_rejected(discovery, signing_key):
    token = _make_token(signing_key, iss="https://evil/realms/test")
    assert asyncio.run(resolve_oidc_context(_Req({"Authorization": f"Bearer {token}"}))) is None


def test_expired_token_rejected(discovery, signing_key):
    token = _make_token(signing_key, exp=int(time.time()) - 10)
    assert asyncio.run(resolve_oidc_context(_Req({"Authorization": f"Bearer {token}"}))) is None


def test_session_cookie_resolves_context(discovery):
    cookie = encode_session(
        SESSION_SECRET,
        {"sub": "user-9", "email": "s@example.com", "name": "S", "minix_role": "user"},
        ttl_seconds=600,
    )
    ctx = asyncio.run(resolve_oidc_context(_Req(cookies={"minix_session": cookie})))
    assert ctx is not None
    assert ctx.user_id == "user-9"
    assert ctx.role == "user"


def test_get_oidc_user_requires_credentials(discovery):
    assert asyncio.run(resolve_oidc_context(_Req())) is None
    with pytest.raises(HTTPException) as exc:
        asyncio.run(get_oidc_user(_Req()))
    assert exc.value.status_code == 401
