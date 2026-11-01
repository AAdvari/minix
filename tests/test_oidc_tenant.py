import asyncio
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from minix.core.modules.oidc.controllers.oidc_controller import FLOW_COOKIE, OidcController
from minix.core.modules.oidc.dependencies import resolve_oidc_context
from minix.core.modules.oidc.session import encode_session
from minix.core.modules.oidc.tenant import Tenant, resolve_tenant
from tests.oidc_fakes import SESSION_SECRET, discovery, fake_idp, make_token, signing_key  # noqa: F401


def _resolve(orgs, selected=None, absent=False):
    claims = {} if absent else {"organization": orgs}
    return resolve_tenant(claims, claim="organization", selected=selected, sub="u1")


def test_list_claim():
    assert _resolve(["acme"]) == Tenant("acme", "acme", False)


def test_string_claim():
    assert _resolve("acme") == Tenant("acme", "acme", False)


def test_map_claim():
    assert _resolve({"acme": {"id": "9f1"}}) == Tenant("9f1", "acme", False)


def test_map_entry_without_id_uses_alias():
    assert _resolve({"acme": {}}) == Tenant("acme", "acme", False)


def test_empty_organization_list_is_personal():
    assert _resolve([]) == Tenant("user:u1", None, True)
    assert _resolve(None, absent=True) == Tenant("user:u1", None, True)


def test_unknown_shape_is_personal():
    assert _resolve(42).is_personal
    assert _resolve({"acme": "x"}).is_personal


def test_multiple_without_selection_400():
    with pytest.raises(HTTPException) as exc:
        _resolve(["acme", "globex"])
    assert exc.value.status_code == 400
    assert exc.value.detail["error"] == "organization_selection_required"
    assert exc.value.detail["organizations"] == ["acme", "globex"]


def test_multiple_map_lists_ids():
    with pytest.raises(HTTPException) as exc:
        _resolve({"acme": {"id": "1"}, "globex": {"id": "2"}})
    assert exc.value.detail["organizations"] == ["1", "2"]


def test_multiple_selected():
    assert _resolve(["acme", "globex"], selected="globex").id == "globex"


def test_map_selected_by_id_or_alias():
    orgs = {"acme": {"id": "1"}, "globex": {"id": "2"}}
    assert _resolve(orgs, selected="2") == Tenant("2", "globex", False)
    assert _resolve(orgs, selected="globex") == Tenant("2", "globex", False)


def test_selected_not_in_token_403():
    with pytest.raises(HTTPException) as exc:
        _resolve(["acme"], selected="evil")
    assert exc.value.status_code == 403
    assert exc.value.detail == {"error": "organization_not_in_token"}


def test_selected_with_no_orgs_403():
    with pytest.raises(HTTPException) as exc:
        _resolve([], selected="acme")
    assert exc.value.status_code == 403


def test_single_org_matching_selected_ok():
    assert _resolve(["acme"], selected="acme").id == "acme"


def _request(headers):
    return Request({"type": "http", "headers": [(k.encode(), v.encode()) for k, v in headers]})


def test_session_cookie_carries_organizations(discovery, fake_idp, signing_key):  # noqa: F811
    fake_idp.handlers["/token"] = lambda r: httpx.Response(200, json={
        "id_token": make_token(signing_key, organization=["acme"]), "access_token": "a",
    })
    app = FastAPI()
    app.include_router(OidcController().get_router)
    client = TestClient(app, follow_redirects=False)
    resp = client.get("/auth/oidc/login")
    state = parse_qs(urlparse(resp.headers["location"]).query)["state"][0]
    client.cookies.set(FLOW_COOKIE, resp.cookies[FLOW_COOKIE])
    resp = client.get("/auth/oidc/callback", params={"code": "c", "state": state})
    cookie = resp.cookies["minix_session"]
    ctx = asyncio.run(resolve_oidc_context(_request([("cookie", f"minix_session={cookie}")])))
    assert ctx.tenant_id == "acme"
    assert ctx.tenant_is_personal is False


def test_legacy_session_cookie_is_personal(discovery):  # noqa: F811
    cookie = encode_session(
        SESSION_SECRET, {"sub": "u9", "email": None, "name": None, "minix_role": "admin"},
        ttl_seconds=60,
    )
    ctx = asyncio.run(resolve_oidc_context(_request([("cookie", f"minix_session={cookie}")])))
    assert ctx.tenant_is_personal is True
    assert ctx.tenant_id == "user:u9"


def test_bearer_header_selects_organization(discovery, signing_key):  # noqa: F811
    token = make_token(signing_key, organization=["acme", "globex"])
    auth = ("authorization", f"Bearer {token}")
    ctx = asyncio.run(resolve_oidc_context(_request([auth, ("x-organization", " globex ")])))
    assert ctx.tenant_id == "globex"
    with pytest.raises(HTTPException) as exc:
        asyncio.run(resolve_oidc_context(_request([auth])))
    assert exc.value.status_code == 400
