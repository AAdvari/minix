import hashlib
import secrets
import time
from datetime import date

from joserfc import jwt
from joserfc.jwk import OctKey

from minix.core.conf import settings


def _secret() -> str:
    if not settings.SECRET_KEY:
        raise RuntimeError("SECRET_KEY is required to issue and read access tokens.")
    return settings.SECRET_KEY


def access_token_seconds() -> int:
    return int(settings.AUTH_ACCESS_TOKEN_TTL)


def _key() -> OctKey:
    return OctKey.import_key(_secret())


def token_claims(user) -> dict:
    """The ``token_claims`` field names of every class the user is built from, joined."""
    names = []
    for cls in reversed(type(user).__mro__):
        for name in cls.__dict__.get("token_claims", ()):
            if name not in names:
                names.append(name)
    claims = {}
    for name in names:
        value = getattr(user, name)
        claims[name] = value.isoformat() if isinstance(value, date) else value
    return claims


def create_access_token(user) -> str:
    now = int(time.time())
    claims = {
        **token_claims(user),
        "sub": str(user.id),
        "iat": now,
        "exp": now + access_token_seconds(),
    }
    return jwt.encode({"alg": "HS256"}, claims, _key())


def decode_access_token(token: str) -> dict:
    """Return the claims of a valid access token; raise joserfc's JoseError otherwise."""
    decoded = jwt.decode(token, _key(), algorithms=["HS256"])
    jwt.JWTClaimsRegistry(exp={"essential": True}).validate(decoded.claims)
    return decoded.claims


def new_refresh_token() -> str:
    return secrets.token_urlsafe(32)


def hash_refresh_token(token: str) -> str:
    # Refresh tokens are random, so a fast hash is enough (unlike passwords).
    return hashlib.sha256(token.encode()).hexdigest()
