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
- Async `OidcLoginHook.on_login` implementations are awaited.

### Upgrade notes
- Tenant resolution is on by default (`OIDC_TENANT_CLAIM=organization`): users with several organizations get 400 `organization_selection_required` unless they send `X-Organization`, and 403 `organization_not_in_token` for an organization they do not belong to. Disable with `OIDC_TENANT_CLAIM=none`. Organization ids starting with `user:` are ignored.
- Bearer tokens are now checked against an audience even when `OIDC_AUDIENCE` is unset: it falls back to `OIDC_CLIENT_ID`, so tokens whose `aud` lacks the client id (e.g. Keycloak's default `account`) are rejected. Set `OIDC_AUDIENCE` to the audience your tokens carry, or add an audience mapper for the client.
- Signing algorithms are pinned: `none` and `HS*` tokens are rejected; any algorithm other than `RS256`, `ES256`, `PS256` must be listed in `OIDC_ALGORITHMS`.
- With `OIDC_AUTO_CREATE_TABLE=true` (default) the `oidc_users` table is created at startup, so a database outage at boot fails startup.
- ID tokens at the login callback are now checked against `OIDC_CLIENT_ID` (not `OIDC_AUDIENCE`), so an API-only `OIDC_AUDIENCE` no longer breaks browser login.
- `resolve_oidc_context` (and `resolve_identity`) can raise `HTTPException` 400/403 for organization selection; callers outside FastAPI dependencies must handle it.
- Session cookies are decoded as HS256 only and must carry `exp` (all cookies minix issues do).
- `OidcTokenClient` treats 3xx IdP responses as `OidcUnavailable`.
