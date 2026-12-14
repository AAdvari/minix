from dataclasses import dataclass

from joserfc.errors import JoseError
from fastapi import HTTPException, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from minix.core.modules.auth.tokens import decode_access_token

BEARER_SCHEME = HTTPBearer(auto_error=False)


@dataclass
class CurrentUser:
    id: int
    # The user's token_claims fields and claim function results, as they were at login or the last refresh.
    claims: dict


async def get_current_user(credentials: HTTPAuthorizationCredentials | None = Security(BEARER_SCHEME)) -> CurrentUser:
    """The logged-in user, read from the access token alone (no database lookup)."""
    unauthorized = HTTPException(status_code=401, detail="Invalid or expired access token", headers={"WWW-Authenticate": "Bearer"})
    if credentials is None:
        raise unauthorized
    try:
        claims = decode_access_token(credentials.credentials)
    except JoseError:
        raise unauthorized
    user_id = int(claims.pop("sub"))
    for registered_claim in ("iat", "exp"):
        claims.pop(registered_claim, None)
    return CurrentUser(id=user_id, claims=claims)
