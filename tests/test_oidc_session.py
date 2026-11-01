import time

import pytest
from authlib.jose import jwt

from minix.core.modules.oidc.session import decode_session, encode_session

SECRET = "unit-test-secret"


def test_roundtrip():
    token = encode_session(SECRET, {"sub": "s1"}, ttl_seconds=60)
    assert decode_session(SECRET, token)["sub"] == "s1"


def test_expired_rejected():
    token = encode_session(SECRET, {"sub": "s1"}, ttl_seconds=-10)
    with pytest.raises(Exception):
        decode_session(SECRET, token)


def test_missing_exp_rejected():
    token = jwt.encode({"alg": "HS256"}, {"sub": "s1"}, SECRET).decode("utf-8")
    with pytest.raises(Exception):
        decode_session(SECRET, token)


@pytest.mark.parametrize("alg", ["HS384", "HS512"])
def test_non_hs256_rejected(alg):
    payload = {"sub": "s1", "exp": int(time.time()) + 60}
    token = jwt.encode({"alg": alg}, payload, SECRET).decode("utf-8")
    with pytest.raises(Exception):
        decode_session(SECRET, token)


def test_wrong_secret_rejected():
    token = encode_session(SECRET, {"sub": "s1"}, ttl_seconds=60)
    with pytest.raises(Exception):
        decode_session("other-secret", token)
