import base64
import json
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, Request, Security
from fastapi.security import HTTPBearer
from starlette.concurrency import run_in_threadpool

from minix.core.modules.oidc.tenant import resolve_tenant
from minix.core.registry import Registry

# Shown in the OpenAPI "Authorize" dialog. The guard reads the credential off
# the request itself, so this is optional (auto_error=False).
BEARER_SCHEME = HTTPBearer(scheme_name="OidcBearer", auto_error=False)


UPSERT_CACHE_TTL_SECONDS = 300

# sub -> ((email, name, role), stored_at); skips redundant per-request upserts.
_UPSERT_CACHE: dict[str, tuple[tuple, float]] = {}


def _reset_upsert_cache() -> None:
    _UPSERT_CACHE.clear()


@dataclass
class OidcContext:
    """Identity resolved from an OIDC token or session cookie.

    Self-contained (no dependency on the core auth module): ``role`` is a plain
    string mapped from the IdP claims via :class:`OidcConfig`.
    """

    user_id: str  # OIDC subject (`sub`)
    email: str | None
    role: str
    claims: dict
    tenant_id: str = ""
    tenant_name: str | None = None
    tenant_is_personal: bool = True

    def has_role(self, *roles: str) -> bool:
        return self.role in roles

    def is_admin(self) -> bool:
        return self.role == "admin"


def extract_roles(claims: dict, dotted_path: str) -> list[str]:
    """Walk a dotted claim path (e.g. ``realm_access.roles``) to the role list."""
    node = claims
    for part in dotted_path.split("."):
        if isinstance(node, dict):
            node = node.get(part)
        else:
            node = None
            break
    if node is None:
        return []
    if isinstance(node, str):
        return [node]
    if isinstance(node, (list, tuple)):
        return [str(r) for r in node]
    return []


def _discovery():
    from minix.core.modules.oidc.services.oidc_discovery_service import OidcDiscovery

    return Registry().get(OidcDiscovery)


def _user_service():
    from minix.core.modules.oidc.services.oidc_user_service import OidcUserService

    return Registry().get(OidcUserService)


async def _context_from_claims(
    claims: dict, config, selected_org: str | None = None, *, from_session: bool = False
) -> OidcContext | None:
    sub = claims.get("sub")
    if not sub:
        return None
    email = claims.get("email")
    name = claims.get("name") or claims.get("preferred_username")

    # Session cookies carry the already-mapped app role; bearer tokens carry the
    # IdP roles under the configured claim path.
    if claims.get("minix_role"):
        role = claims["minix_role"]
    else:
        role = config.map_roles(extract_roles(claims, config.role_claim))

    if from_session and config.tenant_claim:
        org_claims = {config.tenant_claim: claims.get("minix_orgs")}
    else:
        org_claims = claims
    tenant = resolve_tenant(
        org_claims, claim=config.tenant_claim, selected=selected_org, sub=sub
    )

    service = _user_service()
    if service is not None:
        fingerprint = (email, name, role)
        now = time.monotonic()
        cached = _UPSERT_CACHE.get(sub)
        if cached is None or cached[0] != fingerprint or now - cached[1] >= UPSERT_CACHE_TTL_SECONDS:
            await run_in_threadpool(
                service.upsert, sub=sub, email=email, name=name, role=role, touch_login=False
            )
            _UPSERT_CACHE[sub] = (fingerprint, time.monotonic())

    return OidcContext(
        user_id=sub, email=email, role=role, claims=claims,
        tenant_id=tenant.id, tenant_name=tenant.name, tenant_is_personal=tenant.is_personal,
    )


def _bearer_token(request: Request) -> str | None:
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return None


def _unverified_issuer(token: str) -> str | None:
    """Read ``iss`` from the JWT payload WITHOUT verifying the signature.

    Only used to route a bearer to the right resolver; never to trust it.
    """
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        iss = json.loads(base64.urlsafe_b64decode(payload)).get("iss")
    except Exception:
        return None
    return iss if isinstance(iss, str) else None


def _same_issuer(a: str | None, b: str | None) -> bool:
    return a is not None and b is not None and a.rstrip("/") == b.rstrip("/")


async def _context_from_bearer(token: str, discovery, selected_org) -> OidcContext | None:
    try:
        claims = await run_in_threadpool(discovery.verify_jwt, token)
    except ValueError:
        return None
    return await _context_from_claims(claims, discovery.config, selected_org)


async def _context_from_cookie(request: Request, config, selected_org) -> OidcContext | None:
    cookie = request.cookies.get(config.session_cookie_name)
    if not (cookie and config.session_secret):
        return None
    from minix.core.modules.oidc.session import decode_session

    try:
        claims = decode_session(config.session_secret, cookie)
    except Exception:
        return None
    return await _context_from_claims(claims, config, selected_org, from_session=True)


async def resolve_oidc_context(request: Request) -> OidcContext | None:
    """Return the OIDC identity on the request, or ``None`` if unauthenticated.

    Accepts an ``Authorization: Bearer <jwt>`` token (validated via the IdP
    JWKS) or the session cookie issued by :class:`OidcController`.
    """
    discovery = _discovery()
    if discovery is None:
        return None
    selected_org = request.headers.get("X-Organization")

    token = _bearer_token(request)
    if token is not None:
        return await _context_from_bearer(token, discovery, selected_org)
    return await _context_from_cookie(request, discovery.config, selected_org)


async def resolve_identity(
    request: Request,
    fallbacks: Sequence[Callable[[Request], Awaitable[Any | None]]] = (),
) -> "OidcContext | Any | None":
    """Compose OIDC with an app's own auth.

    Order: bearer whose unverified ``iss`` is the configured issuer (invalid ->
    ``None``, no fallbacks), the minix session cookie, then each fallback in
    order. A bearer with a different/unreadable issuer only skips the OIDC
    bearer step, so the app's own JWTs reach its fallbacks.
    An invalid or expired minix session cookie is treated as "no session" and
    falls through to the fallbacks (unlike an invalid bearer from the configured
    issuer). May raise HTTPException 400/403 for multi-organization users.
    """
    discovery = _discovery()
    if discovery is not None:
        config = discovery.config
        selected_org = request.headers.get("X-Organization")
        token = _bearer_token(request)
        if token is not None and _same_issuer(_unverified_issuer(token), config.issuer):
            return await _context_from_bearer(token, discovery, selected_org)
        context = await _context_from_cookie(request, config, selected_org)
        if context is not None:
            return context
    for fallback in fallbacks:
        result = await fallback(request)
        if result is not None:
            return result
    return None


async def get_oidc_user(request: Request, _bearer=Security(BEARER_SCHEME)) -> OidcContext:
    """FastAPI dependency: require any authenticated OIDC identity."""
    context = await resolve_oidc_context(request)
    if context is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    return context


class RequireOidcRole:
    """FastAPI dependency factory: require one of the given app roles."""

    def __init__(self, *roles: str):
        self.roles = roles

    async def __call__(self, request: Request, _bearer=Security(BEARER_SCHEME)) -> OidcContext:
        context = await resolve_oidc_context(request)
        if context is None:
            raise HTTPException(status_code=401, detail="Authentication required")
        if self.roles and context.role not in self.roles:
            raise HTTPException(status_code=403, detail="Access denied.")
        return context
