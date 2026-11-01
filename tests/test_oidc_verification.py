import base64
import json
import time

import httpx
import pytest
from authlib.jose import JsonWebKey, jwt

from minix.core.modules.oidc.services.oidc_discovery_service import OidcDiscovery
from tests.oidc_fakes import ISSUER, KID, discovery, fake_idp, make_token, signing_key  # noqa: F401


def _b64(d) -> str:
    return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()


def _payload(**kw):
    now = int(time.time())
    p = {"iss": ISSUER, "aud": "kinetix", "sub": "u", "exp": now + 3600, "iat": now}
    p.update(kw)
    return p


def test_list_audience_with_extra_entries_accepted(discovery, signing_key):
    token = make_token(signing_key, aud=["kinetix", "account"])
    assert discovery.verify_jwt(token)["sub"] == "user-123"


def test_any_configured_audience_accepted(discovery, signing_key):
    discovery.config.audience = "kinetix,ragix"
    assert discovery.verify_jwt(make_token(signing_key, aud="ragix"))
    with pytest.raises(ValueError):
        discovery.verify_jwt(make_token(signing_key, aud="other"))


def test_alg_none_rejected(discovery):
    token = f"{_b64({'alg': 'none'})}.{_b64(_payload())}."
    with pytest.raises(ValueError):
        discovery.verify_jwt(token)


def test_hs256_rejected_even_if_configured(discovery):
    discovery.config.algorithms = ("HS256", "RS256")
    secret = b"x" * 32
    oct_key = JsonWebKey.import_key(secret, {"kty": "oct", "kid": "oct"})
    keys = {"keys": [oct_key.as_dict(is_private=True)]}
    discovery.set_jwks(JsonWebKey.import_key_set(keys))
    token = jwt.encode({"alg": "HS256", "kid": "oct"}, _payload(), secret).decode()
    with pytest.raises(ValueError):
        discovery.verify_jwt(token)


def test_es256_accepted(discovery):
    ec = JsonWebKey.generate_key("EC", "P-256", options={"kid": "ec1"}, is_private=True)
    discovery.set_jwks(JsonWebKey.import_key_set({"keys": [ec.as_dict(is_private=False)]}))
    token = jwt.encode({"alg": "ES256", "kid": "ec1"}, _payload(), ec).decode()
    assert discovery.verify_jwt(token)["sub"] == "u"


def _jwks_requests(fake_idp):
    return [r for r in fake_idp.requests if r.url.path.endswith("/jwks")]


def test_unknown_kid_triggers_one_refetch(discovery, fake_idp):
    key_a = JsonWebKey.generate_key("RSA", 2048, options={"kid": "A"}, is_private=True)
    key_b = JsonWebKey.generate_key("RSA", 2048, options={"kid": "B"}, is_private=True)
    discovery.set_jwks(JsonWebKey.import_key_set({"keys": [key_a.as_dict(is_private=False)]}))
    public_b = {"keys": [key_b.as_dict(is_private=False)]}
    fake_idp.handlers["/jwks"] = lambda r: httpx.Response(200, json=public_b)
    token = jwt.encode({"alg": "RS256", "kid": "B"}, _payload(), key_b).decode()
    assert discovery.verify_jwt(token)["sub"] == "u"
    assert len(_jwks_requests(fake_idp)) == 1


def test_refetch_rate_limited(discovery, fake_idp, signing_key, monkeypatch):
    discovery.set_jwks(JsonWebKey.import_key_set({"keys": [signing_key.as_dict(is_private=False)]}))
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    stranger = JsonWebKey.generate_key("RSA", 2048, options={"kid": "X"}, is_private=True)
    for kid in ("X", "Y"):
        token = jwt.encode({"alg": "RS256", "kid": kid}, _payload(), stranger).decode()
        with pytest.raises(ValueError):
            discovery.verify_jwt(token)
    assert len(_jwks_requests(fake_idp)) == 1


def test_failed_refetch_logged_without_token(discovery, fake_idp, signing_key, caplog):
    import logging

    discovery.set_jwks(JsonWebKey.import_key_set({"keys": [signing_key.as_dict(is_private=False)]}))
    fake_idp.handlers["/jwks"] = lambda r: httpx.Response(503)
    stranger = JsonWebKey.generate_key("RSA", 2048, options={"kid": "Z"}, is_private=True)
    token = jwt.encode({"alg": "RS256", "kid": "Z"}, _payload(), stranger).decode()
    with caplog.at_level(logging.WARNING):
        with pytest.raises(ValueError):
            discovery.verify_jwt(token)
    assert "JWKS refetch failed" in caplog.text
    assert token not in caplog.text


def test_explicit_audiences_override_config(discovery, signing_key):
    token = make_token(signing_key, aud="kinetix")
    from dataclasses import replace

    discovery.set_config(replace(discovery.config, audience="kinetix-api"))
    with pytest.raises(ValueError):
        discovery.verify_jwt(token)
    assert discovery.verify_jwt(token, audiences=("kinetix",))["sub"] == "user-123"
