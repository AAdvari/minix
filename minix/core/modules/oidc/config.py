import json
from dataclasses import dataclass, field

from minix.core.conf import settings

# Roles are plain strings here so the OIDC module stays fully independent of the
# core `auth` module. An application can map these onto its own role system.
DEFAULT_ROLES = ("admin", "user", "service", "readonly")


def _csv(raw) -> tuple[str, ...]:
    return tuple(p.strip() for p in str(raw or "").split(",") if p.strip())


def _tenant_claim(raw) -> str | None:
    """``None``/unset -> "organization"; "" or "none" disables tenant resolution."""
    if raw is None:
        return "organization"
    value = str(raw).strip()
    if value == "" or value.lower() == "none":
        return None
    return value


def _default_role_map() -> dict:
    return {r: r for r in DEFAULT_ROLES}


@dataclass
class OidcConfig:
    """OIDC settings, populated from Minix settings / environment variables.

    The minix OIDC integration is provider-agnostic: point ``issuer`` at any
    spec-compliant IdP (Keycloak, Auth0, Okta, Entra, …) and the OpenID
    discovery document supplies the concrete endpoints and JWKS.
    """

    issuer: str
    client_id: str
    client_secret: str | None = None
    audience: str | None = None
    redirect_uri: str | None = None
    post_login_redirect: str = "/"
    scopes: str = "openid profile email"
    # Dotted path into the token claims that holds the user's roles,
    # e.g. "realm_access.roles" for Keycloak or "roles" for a flat claim.
    role_claim: str = "realm_access.roles"
    role_map: dict = field(default_factory=_default_role_map)
    default_role: str = "user"
    jwks_ttl_seconds: int = 3600
    session_secret: str | None = None
    session_cookie_name: str = "minix_session"
    session_ttl_seconds: int = 28800  # 8h
    cookie_secure: bool = True
    allowed_redirect_hosts: tuple[str, ...] = ()
    algorithms: tuple[str, ...] = ("RS256", "ES256", "PS256")
    auto_create_table: bool = True
    # Claim holding the user's organizations; ``None`` disables tenant
    # resolution (every identity gets its personal tenant, X-Organization is
    # ignored). Set OIDC_TENANT_CLAIM to "none" (or "" in settings) to disable.
    tenant_claim: str | None = "organization"

    @classmethod
    def from_env(cls) -> "OidcConfig":
        """Build config from the active Minix settings (env-backed)."""
        issuer = (settings.OIDC_ISSUER or "").rstrip("/")
        if not issuer:
            raise RuntimeError(
                "OIDC_ISSUER is required to use the OIDC module. Set it in "
                "settings.py or your .env (e.g. https://keycloak/realms/kinetix)."
            )

        role_map = _default_role_map()
        raw_map = settings.OIDC_ROLE_MAP
        if raw_map:
            # JSON object mapping IdP role name -> app role name, e.g.
            # {"kinetix-admin": "admin", "kinetix-user": "user"}
            for idp_role, app_role in json.loads(raw_map).items():
                role_map[idp_role] = str(app_role).lower()

        audience = settings.OIDC_AUDIENCE or settings.OIDC_CLIENT_ID or None
        return cls(
            issuer=issuer,
            client_id=settings.OIDC_CLIENT_ID or "",
            client_secret=settings.OIDC_CLIENT_SECRET or None,
            audience=audience,
            redirect_uri=settings.OIDC_REDIRECT_URI or None,
            post_login_redirect=settings.OIDC_POST_LOGIN_REDIRECT or "/",
            scopes=settings.OIDC_SCOPES or "openid profile email",
            role_claim=settings.OIDC_ROLE_CLAIM or "realm_access.roles",
            role_map=role_map,
            default_role=(settings.OIDC_DEFAULT_ROLE or "user").lower(),
            jwks_ttl_seconds=int(settings.OIDC_JWKS_TTL),
            session_secret=settings.OIDC_SESSION_SECRET or None,
            session_cookie_name=settings.OIDC_SESSION_COOKIE or "minix_session",
            session_ttl_seconds=int(settings.OIDC_SESSION_TTL),
            cookie_secure=bool(settings.OIDC_COOKIE_SECURE),
            allowed_redirect_hosts=_csv(settings.OIDC_ALLOWED_REDIRECT_HOSTS),
            algorithms=_csv(settings.OIDC_ALGORITHMS) or ("RS256", "ES256", "PS256"),
            auto_create_table=bool(settings.OIDC_AUTO_CREATE_TABLE),
            tenant_claim=_tenant_claim(settings.OIDC_TENANT_CLAIM),
        )

    @property
    def audiences(self) -> tuple[str, ...]:
        """Accepted token audiences (``audience`` may be a comma list)."""
        return _csv(self.audience) or ((self.client_id,) if self.client_id else ())

    def map_roles(self, roles: list[str]) -> str:
        """Resolve the highest-privilege app role from the IdP role list."""
        precedence = ["admin", "service", "user", "readonly"]
        mapped = {self.role_map[r] for r in roles if r in self.role_map}
        for role in precedence:
            if role in mapped:
                return role
        return self.default_role
