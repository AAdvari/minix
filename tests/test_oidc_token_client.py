import time
from urllib.parse import parse_qs

import httpx
import pytest

from minix.core.modules.oidc import (
    OidcExchangeDenied,
    OidcTokenClient,
    OidcTokenRevoked,
    OidcUnavailable,
)
from tests.oidc_fakes import CLIENT_ID, discovery, fake_idp, signing_key  # noqa: F401

EX = "urn:ietf:params:oauth:grant-type:token-exchange"
AT = "urn:ietf:params:oauth:token-type:access_token"


def form(request: httpx.Request) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}


def token_calls(fake_idp):
    return [r for r in fake_idp.requests if r.url.path.endswith("/token")]


@pytest.fixture()
def client(discovery):
    return OidcTokenClient()


def ok(**body):
    body.setdefault("access_token", "AT")
    body.setdefault("expires_in", 60)
    return lambda r: httpx.Response(200, json=body)


def test_client_credentials_cached(client, fake_idp):
    fake_idp.handlers["/token"] = ok()
    first = client.client_credentials(audience="ragix")
    second = client.client_credentials(audience="ragix")
    assert first == second
    calls = token_calls(fake_idp)
    assert len(calls) == 1
    f = form(calls[0])
    assert f["grant_type"] == "client_credentials"
    assert f["client_id"] == CLIENT_ID
    assert f["audience"] == "ragix"


def test_client_credentials_sends_secret_when_configured(client, fake_idp, discovery):
    discovery.config.client_secret = "s3cret"
    fake_idp.handlers["/token"] = ok()
    client.client_credentials()
    f = form(token_calls(fake_idp)[0])
    assert f["client_secret"] == "s3cret"
    assert "audience" not in f


def test_client_credentials_refetched_near_expiry(client, fake_idp, monkeypatch):
    fake_idp.handlers["/token"] = ok(expires_in=60)
    client.client_credentials()
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 31)
    client.client_credentials()
    assert len(token_calls(fake_idp)) == 2


def test_missing_expires_in_defaults_to_60(client, fake_idp):
    fake_idp.handlers["/token"] = lambda r: httpx.Response(200, json={"access_token": "AT"})
    before = time.time()
    ts = client.refresh("rt")
    assert before + 59 <= ts.expires_at <= time.time() + 61


def test_refresh_returns_rotated_token(client, fake_idp):
    fake_idp.handlers["/token"] = ok(refresh_token="rt2", scope="openid")
    ts = client.refresh("rt1", scope="openid")
    assert ts.refresh_token == "rt2"
    assert ts.scope == "openid"
    f = form(token_calls(fake_idp)[0])
    assert f["grant_type"] == "refresh_token"
    assert f["refresh_token"] == "rt1"
    assert f["scope"] == "openid"
    assert f["client_id"] == CLIENT_ID


def test_refresh_without_rotation(client, fake_idp):
    fake_idp.handlers["/token"] = ok()
    assert client.refresh("rt1").refresh_token is None


def test_refresh_invalid_grant_raises_revoked(client, fake_idp):
    fake_idp.handlers["/token"] = lambda r: httpx.Response(400, json={"error": "invalid_grant"})
    with pytest.raises(OidcTokenRevoked) as exc:
        client.refresh("super-secret-rt")
    assert "super-secret-rt" not in str(exc.value)
    assert "invalid_grant" in str(exc.value)


def test_exchange_form_fields(client, fake_idp):
    fake_idp.handlers["/token"] = ok()
    client.exchange("subj", "ragix", scope="read")
    f = form(token_calls(fake_idp)[0])
    assert f["grant_type"] == EX
    assert f["subject_token"] == "subj"
    assert f["subject_token_type"] == AT
    assert f["requested_token_type"] == AT
    assert f["audience"] == "ragix"
    assert f["scope"] == "read"
    assert f["client_id"] == CLIENT_ID


@pytest.mark.parametrize("status,body", [
    (403, {}),
    (400, {"error": "access_denied"}),
    (401, {"error": "invalid_client"}),
    (400, {"error": "unauthorized_client"}),
    (400, {"error": "invalid_request"}),
])
def test_exchange_denied(client, fake_idp, status, body):
    fake_idp.handlers["/token"] = lambda r: httpx.Response(status, json=body)
    with pytest.raises(OidcExchangeDenied):
        client.exchange("subj", "ragix")


def test_unavailable_on_timeout_and_5xx(client, fake_idp):
    fake_idp.handlers["/token"] = lambda r: httpx.Response(503)
    with pytest.raises(OidcUnavailable):
        client.refresh("rt")

    def boom(request):
        raise httpx.ConnectTimeout("slow", request=request)

    fake_idp.handlers["/token"] = boom
    with pytest.raises(OidcUnavailable):
        client.exchange("subj", "ragix")


def test_unavailable_when_no_access_token(client, fake_idp):
    fake_idp.handlers["/token"] = lambda r: httpx.Response(200, json={"expires_in": 5})
    with pytest.raises(OidcUnavailable):
        client.refresh("rt")


def test_revoke_posts_token_and_hint(client, fake_idp):
    fake_idp.handlers["/revoke"] = lambda r: httpx.Response(200)
    client.revoke("rt1")
    client.revoke("at1", token_type_hint="access_token")
    calls = [r for r in fake_idp.requests if r.url.path.endswith("/revoke")]
    assert form(calls[0])["token"] == "rt1"
    assert form(calls[0])["token_type_hint"] == "refresh_token"
    assert form(calls[0])["client_id"] == CLIENT_ID
    assert form(calls[1])["token_type_hint"] == "access_token"


def test_revoke_without_endpoint_unavailable(client, discovery):
    discovery._metadata = {"token_endpoint": "x"}
    with pytest.raises(OidcUnavailable, match="revocation endpoint"):
        client.revoke("rt")


# --- M9: redirects from the IdP are errors, not successes --------------------

@pytest.mark.parametrize("status", [301, 302, 307])
def test_token_request_redirect_unavailable(client, fake_idp, status):
    fake_idp.handlers["/token"] = lambda r: httpx.Response(
        status, headers={"location": "https://elsewhere.example/"}, json={"access_token": "AT"}
    )
    with pytest.raises(OidcUnavailable):
        client.refresh("rt")


def test_revoke_redirect_unavailable(client, fake_idp):
    fake_idp.handlers["/revoke"] = lambda r: httpx.Response(
        302, headers={"location": "https://elsewhere.example/"}
    )
    with pytest.raises(OidcUnavailable):
        client.revoke("rt")
