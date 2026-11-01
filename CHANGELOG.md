# Changelog

## 0.3.4 — 2026-11-01

### Fixes
- F1: OIDC login callback no longer crashes (`role.value` was called on a str).
- F2: open redirect on login/logout `redirect` closed (relative paths only, plus `OIDC_ALLOWED_REDIRECT_HOSTS`; userinfo and percent-encoded authority rejected).
- F3: JWT verification and user upsert run in a threadpool; upsert is skipped when unchanged (300 s cache).
- F4: JWKS is refetched on an unknown `kid`, at most once per 60 s.
- F5: signing algorithms pinned via `OIDC_ALGORITHMS` (default `RS256,ES256,PS256`; `none` and `HS*` always rejected).
- F6: `OIDC_AUTO_CREATE_TABLE` (default true) creates the table once at startup; apps owning their schema set it false and use the exported `OIDC_USERS_TABLE`.

### Additions
- Multi-audience `OIDC_AUDIENCE` (comma-separated).
- Tenant resolution via `OIDC_TENANT_CLAIM` (`OidcContext.tenant_id/tenant_name/tenant_is_personal`, `X-Organization` header).
- `OidcTokenClient`: client credentials, refresh, RFC 8693 exchange, revoke; `TokenSet` and `OidcError` family.
- `OidcLoginHook` extension point.
- `resolve_identity(request, fallbacks)` composing OIDC with an app's own auth.
