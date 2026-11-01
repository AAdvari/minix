import asyncio
from dataclasses import replace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from minix.core.modules.oidc.controllers.oidc_controller import FLOW_COOKIE, OidcController
from minix.core.modules.oidc.dependencies import resolve_oidc_context
from minix.core.modules.oidc.session import decode_session
from tests.oidc_fakes import SESSION_SECRET, discovery, fake_idp, make_token, signing_key  # noqa: F401


@pytest.fixture()
def client(discovery):
    app = FastAPI()
    app.include_router(OidcController().get_router)
    return TestClient(app, follow_redirects=False)


def _login(client, **params):
    resp = client.get("/auth/oidc/login", params=params)
    assert resp.status_code == 302
    state = parse_qs(urlparse(resp.headers["location"]).query)["state"][0]
    return state, resp.cookies[FLOW_COOKIE]


def _token_ok(fake_idp, signing_key):
    fake_idp.handlers["/token"] = lambda r: httpx.Response(200, json={
        "id_token": make_token(signing_key), "access_token": "a", "refresh_token": "r",
    })


def test_callback_issues_session_cookie(client, fake_idp, signing_key):
    _token_ok(fake_idp, signing_key)
    state, flow = _login(client)
    client.cookies.set(FLOW_COOKIE, flow)
    resp = client.get("/auth/oidc/callback", params={"code": "c", "state": state})
    assert resp.status_code == 302
    session = decode_session(SESSION_SECRET, resp.cookies["minix_session"])
    assert session["minix_role"] == "admin"


def test_callback_state_mismatch_400(client, fake_idp, signing_key):
    _token_ok(fake_idp, signing_key)
    _, flow = _login(client)
    client.cookies.set(FLOW_COOKIE, flow)
    resp = client.get("/auth/oidc/callback", params={"code": "c", "state": "wrong"})
    assert resp.status_code == 400


def test_callback_missing_code_400(client):
    _, flow = _login(client)
    client.cookies.set(FLOW_COOKIE, flow)
    assert client.get("/auth/oidc/callback", params={"state": "x"}).status_code == 400


def test_callback_without_id_token_400(client, fake_idp):
    fake_idp.handlers["/token"] = lambda r: httpx.Response(200, json={"access_token": "a"})
    state, flow = _login(client)
    client.cookies.set(FLOW_COOKIE, flow)
    resp = client.get("/auth/oidc/callback", params={"code": "c", "state": state})
    assert resp.status_code == 400


@pytest.mark.parametrize("given,expected", [
    ("/dashboard", "/dashboard"),
    ("//evil.com", "/"),
    ("/\\evil.com", "/"),
    ("https://evil.com/x", "/"),
    ("https:evil.com", "/"),
    ("/%2F%2Fevil.com", "/"),
    ("\\\\evil.com", "/"),
    (None, "/"),
])
def test_login_redirect_param_validated(client, given, expected):
    params = {} if given is None else {"redirect": given}
    _, flow = _login(client, **params)
    assert decode_session(SESSION_SECRET, flow)["rd"] == expected


def test_absolute_redirect_allowed_for_listed_host(client, discovery):
    discovery.set_config(replace(discovery.config, allowed_redirect_hosts=("app.example",)))
    _, flow = _login(client, redirect="https://app.example/x")
    assert decode_session(SESSION_SECRET, flow)["rd"] == "https://app.example/x"


def test_logout_redirect_validated(client):
    resp = client.get("/auth/oidc/logout", params={"redirect": "https://evil.com"})
    query = parse_qs(urlparse(resp.headers["location"]).query)
    assert query["post_logout_redirect_uri"] == ["/"]


@pytest.mark.parametrize("given,expected", [
    ("https://app.example%2F@evil.com", "/"),
    ("https://user@app.example/x", "/"),
    ("https://evil.com/x", "/"),
    ("https://APP.example/x", "https://APP.example/x"),
])
def test_absolute_redirect_allow_list_is_strict(client, discovery, given, expected):
    discovery.set_config(replace(discovery.config, allowed_redirect_hosts=("app.example",)))
    _, flow = _login(client, redirect=given)
    assert decode_session(SESSION_SECRET, flow)["rd"] == expected


# --- I1: ID tokens are checked against client_id, not the API audiences ----

def test_callback_accepts_id_token_when_api_audiences_exclude_client_id(client, discovery, fake_idp, signing_key):
    discovery.set_config(replace(discovery.config, audience="kinetix-api,ragix"))
    _token_ok(fake_idp, signing_key)
    state, flow = _login(client)
    client.cookies.set(FLOW_COOKIE, flow)
    resp = client.get("/auth/oidc/callback", params={"code": "c", "state": state})
    assert resp.status_code == 302
    assert "minix_session" in resp.cookies


def test_callback_rejects_id_token_for_other_client(client, fake_idp, signing_key):
    fake_idp.handlers["/token"] = lambda r: httpx.Response(200, json={
        "id_token": make_token(signing_key, aud="someone-else"), "access_token": "a",
    })
    state, flow = _login(client)
    client.cookies.set(FLOW_COOKIE, flow)
    with pytest.raises(ValueError):
        client.get("/auth/oidc/callback", params={"code": "c", "state": state})


def test_bearer_with_client_id_audience_rejected_under_api_audiences(discovery, signing_key):
    discovery.set_config(replace(discovery.config, audience="kinetix-api,ragix"))
    token = make_token(signing_key, aud="kinetix")
    request = Request({"type": "http", "headers": [(b"authorization", f"Bearer {token}".encode())]})
    assert asyncio.run(resolve_oidc_context(request)) is None
    ok = make_token(signing_key, aud="ragix")
    request = Request({"type": "http", "headers": [(b"authorization", f"Bearer {ok}".encode())]})
    assert asyncio.run(resolve_oidc_context(request)) is not None
