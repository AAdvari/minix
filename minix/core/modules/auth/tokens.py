import hashlib
import secrets
import time
from datetime import date

from joserfc import jwt
from joserfc.jwk import OctKey

from minix.core.conf import settings
from minix.core.modules.auth.entities import joined_fields

REGISTERED_CLAIMS = ("sub", "iat", "exp")


def _secret() -> str:
    if not settings.SECRET_KEY:
        raise RuntimeError("SECRET_KEY is required to issue and read access tokens.")
    return settings.SECRET_KEY


def access_token_seconds() -> int:
    return int(settings.AUTH_ACCESS_TOKEN_TTL)


def _key() -> OctKey:
    return OctKey.import_key(_secret())


def token_claims(user, claim_functions=()) -> dict:
    """The ``token_claims`` fields of every class the user is built from, then what each claim function adds.

    Claims are only added: a claim function can't replace a field or another function's claim.
    """
    claims = {name: getattr(user, name) for name in joined_fields(type(user), "token_claims")}
    for function in claim_functions:
        for name, value in function(user).items():
            if name in claims or name in REGISTERED_CLAIMS:
                raise ValueError(f"{function.__name__} sets the claim {name!r}, which is already set.")
            claims[name] = value
    return {name: value.isoformat() if isinstance(value, date) else value for name, value in claims.items()}


def create_access_token(user, claim_functions=()) -> str:
    now = int(time.time())
    claims = {
        **token_claims(user, claim_functions),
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
