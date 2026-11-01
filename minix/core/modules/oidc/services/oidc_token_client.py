import time
from dataclasses import dataclass
from typing import Any

from minix.core.modules.oidc.errors import (
    OidcExchangeDenied,
    OidcTokenRevoked,
    OidcUnavailable,
)
from minix.core.registry import Registry
from minix.core.service import HelperService
from minix.core.modules.oidc.services.oidc_discovery_service import OidcDiscovery

_TOKEN_EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"
_ACCESS_TOKEN_TYPE = "urn:ietf:params:oauth:token-type:access_token"
_DEFAULT_EXPIRES_IN = 60
_EXPIRY_SKEW = 30


@dataclass(frozen=True)
class TokenSet:
    access_token: str
    expires_at: float
    refresh_token: str | None = None
    scope: str | None = None


class OidcTokenClient(HelperService):
    """Client-credentials, refresh, token-exchange (RFC 8693) and revocation.

    Authenticates with ``client_secret_post``. Only client-credentials access
    tokens are cached (in memory); refresh/offline tokens are never stored.
    Error messages carry the IdP ``error`` code and HTTP status, never tokens.
    """

    def __init__(self) -> None:
        self._cc_cache: dict[tuple[str | None, str | None], TokenSet] = {}

    @property
    def _discovery(self) -> OidcDiscovery:
        return Registry().get(OidcDiscovery)

    # --- public API -------------------------------------------------------

    def client_credentials(self, audience: str | None = None, scope: str | None = None) -> TokenSet:
        key = (audience, scope)
        cached = self._cc_cache.get(key)
        if cached is not None and cached.expires_at - _EXPIRY_SKEW > time.time():
            return cached
        form = {"grant_type": "client_credentials"}
        if audience:
            form["audience"] = audience
        if scope:
            form["scope"] = scope
        token = self._token_request(form)
        self._cc_cache[key] = token
        return token

    def refresh(self, refresh_token: str, scope: str | None = None) -> TokenSet:
        form = {"grant_type": "refresh_token", "refresh_token": refresh_token}
        if scope:
            form["scope"] = scope
        return self._token_request(form)

    def exchange(self, subject_token: str, audience: str, scope: str | None = None) -> TokenSet:
        form = {
            "grant_type": _TOKEN_EXCHANGE,
            "subject_token": subject_token,
            "subject_token_type": _ACCESS_TOKEN_TYPE,
            "requested_token_type": _ACCESS_TOKEN_TYPE,
            "audience": audience,
        }
        if scope:
            form["scope"] = scope
        return self._token_request(form)

    def revoke(self, token: str, token_type_hint: str = "refresh_token") -> None:
        discovery = self._discovery
        endpoint = self._call(lambda: discovery.metadata.get("revocation_endpoint"))
        if not endpoint:
            raise OidcUnavailable("IdP does not advertise a revocation endpoint")
        self._post(endpoint, {"token": token, "token_type_hint": token_type_hint})

    # --- internals --------------------------------------------------------

    @staticmethod
    def _call(fn):
        import httpx

        try:
            return fn()
        except httpx.HTTPError as exc:
            raise OidcUnavailable(f"IdP request failed: {type(exc).__name__}") from exc

    def _post(self, url: str, form: dict[str, str]):
        import httpx

        discovery = self._discovery
        data = {**form, "client_id": discovery.config.client_id}
        if discovery.config.client_secret:
            data["client_secret"] = discovery.config.client_secret
        try:
            with discovery._client() as client:
                resp = client.post(url, data=data)
        except httpx.HTTPError as exc:
            raise OidcUnavailable(f"IdP request failed: {type(exc).__name__}") from exc
        if resp.status_code >= 500:
            raise OidcUnavailable(f"IdP error (HTTP {resp.status_code})")
        if 300 <= resp.status_code < 400:
            raise OidcUnavailable(f"IdP returned an unexpected redirect (HTTP {resp.status_code})")
        if resp.status_code >= 400:
            code = self._error_code(resp)
            detail = f"IdP rejected request (HTTP {resp.status_code}" + (f", {code})" if code else ")")
            if resp.status_code == 400 and code == "invalid_grant":
                raise OidcTokenRevoked(detail)
            raise OidcExchangeDenied(detail)
        return resp

    @staticmethod
    def _error_code(resp) -> str | None:
        try:
            body = resp.json()
        except ValueError:
            return None
        code = body.get("error") if isinstance(body, dict) else None
        return code if isinstance(code, str) else None

    def _token_request(self, form: dict[str, str]) -> TokenSet:
        discovery = self._discovery
        endpoint = self._call(lambda: discovery.token_endpoint)
        resp = self._post(endpoint, form)
        try:
            body: Any = resp.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or not body.get("access_token"):
            raise OidcUnavailable("IdP token response did not contain an access_token")
        try:
            expires_in = float(body.get("expires_in", _DEFAULT_EXPIRES_IN))
        except (TypeError, ValueError):
            expires_in = _DEFAULT_EXPIRES_IN
        return TokenSet(
            access_token=body["access_token"],
            expires_at=time.time() + expires_in,
            refresh_token=body.get("refresh_token"),
            scope=body.get("scope"),
        )
