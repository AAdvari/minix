import asyncio
import logging

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from minix.core.modules.oidc.controllers.oidc_controller import FLOW_COOKIE, OidcController
from minix.core.modules.oidc.dependencies import OidcContext, resolve_identity
from minix.core.modules.oidc.hooks import OidcLoginHook
from minix.core.modules.oidc.session import encode_session
from minix.core.registry import Registry
from tests.oidc_fakes import SESSION_SECRET, discovery, fake_idp, make_token, signing_key  # noqa: F401
from tests.test_oidc_controller import _login, _token_ok


@pytest.fixture()
def client(discovery):
    app = FastAPI()
    app.include_router(OidcController().get_router)
    yield TestClient(app, follow_redirects=False)
    Registry().register(OidcLoginHook, None)


class _Req:
    def __init__(self, headers=None, cookies=None):
        self.headers = headers or {}
        self.cookies = cookies or {}


def _callback(client, fake_idp, signing_key):
    _token_ok(fake_idp, signing_key)
    state, flow = _login(client)
    client.cookies.set(FLOW_COOKIE, flow)
    return client.get("/auth/oidc/callback", params={"code": "c", "state": state})


class _RecordingHook:
    def __init__(self):
        self.calls = []

    def on_login(self, claims, token_response):
        self.calls.append((claims, token_response))


class _FailingHook:
    def on_login(self, claims, token_response):
        raise RuntimeError("boom")


def test_login_hook_receives_tokens(client, fake_idp, signing_key):
    hook = _RecordingHook()
    Registry().register(OidcLoginHook, hook)
    resp = _callback(client, fake_idp, signing_key)
    assert resp.status_code == 302
    assert len(hook.calls) == 1
    claims, token_response = hook.calls[0]
    assert claims["sub"] == "user-123"
    assert token_response["refresh_token"] == "r"


def test_login_without_hook_succeeds(client, fake_idp, signing_key):
    Registry().register(OidcLoginHook, None)
    resp = _callback(client, fake_idp, signing_key)
    assert resp.status_code == 302
    assert "minix_session" in resp.cookies


def test_login_hook_failure_returns_500_without_session(client, fake_idp, signing_key, caplog):
    Registry().register(OidcLoginHook, _FailingHook())
    with caplog.at_level(logging.DEBUG):
        resp = _callback(client, fake_idp, signing_key)
    assert resp.status_code == 500
    assert "minix_session" not in resp.cookies
    assert "OIDC login hook failed" in caplog.text
    assert '"r"' not in caplog.text and "'r'" not in caplog.text
    assert "refresh_token" not in caplog.text


def _fallback(value, calls=None, name="f"):
    async def fb(request):
        if calls is not None:
            calls.append(name)
        return value
    return fb


def _bearer(token):
    return _Req({"Authorization": f"Bearer {token}"})


def test_identity_prefers_oidc_bearer(discovery, signing_key):
    calls = []
    ctx = asyncio.run(resolve_identity(
        _bearer(make_token(signing_key)), [_fallback("app-user", calls)]))
    assert isinstance(ctx, OidcContext) and ctx.user_id == "user-123"
    assert calls == []


def test_foreign_issuer_bearer_reaches_fallback(discovery, signing_key):
    token = make_token(signing_key, iss="https://app.example/own")
    assert asyncio.run(resolve_identity(_bearer(token), [_fallback("app-user")])) == "app-user"


def test_unparseable_bearer_reaches_fallback(discovery):
    assert asyncio.run(resolve_identity(_bearer("not-a-jwt"), [_fallback("app-user")])) == "app-user"


def test_invalid_own_issuer_bearer_returns_none_without_fallbacks(discovery, signing_key):
    calls = []
    token = make_token(signing_key, exp=1)
    assert asyncio.run(resolve_identity(_bearer(token), [_fallback("app-user", calls)])) is None
    assert calls == []


def test_cookie_before_fallbacks(discovery):
    calls = []
    cookie = encode_session(SESSION_SECRET, {"sub": "s1", "minix_role": "viewer"}, ttl_seconds=60)
    ctx = asyncio.run(resolve_identity(
        _Req(cookies={"minix_session": cookie}), [_fallback("app-user", calls)]))
    assert isinstance(ctx, OidcContext) and ctx.user_id == "s1"
    assert calls == []


def test_fallbacks_in_order(discovery):
    calls = []
    result = asyncio.run(resolve_identity(_Req(), [
        _fallback(None, calls, "a"), _fallback("second", calls, "b"), _fallback("third", calls, "c"),
    ]))
    assert result == "second"
    assert calls == ["a", "b"]


def test_nothing_returns_none(discovery):
    assert asyncio.run(resolve_identity(_Req())) is None
    assert asyncio.run(resolve_identity(_Req(), [_fallback(None)])) is None


# --- I4: async login hooks are awaited ----------------------------------------

class _AsyncRecordingHook:
    def __init__(self):
        self.calls = []

    async def on_login(self, claims, token_response):
        await asyncio.sleep(0)
        self.calls.append((claims, token_response))


class _AsyncFailingHook:
    async def on_login(self, claims, token_response):
        await asyncio.sleep(0)
        raise RuntimeError("boom")


def test_async_login_hook_receives_tokens(client, fake_idp, signing_key):
    hook = _AsyncRecordingHook()
    Registry().register(OidcLoginHook, hook)
    resp = _callback(client, fake_idp, signing_key)
    assert resp.status_code == 302
    assert "minix_session" in resp.cookies
    assert len(hook.calls) == 1
    claims, token_response = hook.calls[0]
    assert claims["sub"] == "user-123"
    assert token_response["refresh_token"] == "r"


def test_async_login_hook_failure_returns_500_without_session(client, fake_idp, signing_key, caplog):
    Registry().register(OidcLoginHook, _AsyncFailingHook())
    with caplog.at_level(logging.DEBUG):
        resp = _callback(client, fake_idp, signing_key)
    assert resp.status_code == 500
    assert "minix_session" not in resp.cookies
    assert "OIDC login hook failed" in caplog.text
    assert "refresh_token" not in caplog.text
