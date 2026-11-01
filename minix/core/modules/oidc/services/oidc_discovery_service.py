import logging
import time
from typing import Any

from minix.core.service import HelperService
from minix.core.modules.oidc.config import OidcConfig

logger = logging.getLogger(__name__)


class OidcDiscovery(HelperService):
    """Resolves OpenID Connect metadata and validates tokens.

    Fetches and caches the IdP's ``/.well-known/openid-configuration`` document
    and its JWKS, and verifies bearer/ID tokens (signature, issuer, audience,
    expiry). Built on ``authlib`` + ``httpx``, both imported lazily so the rest
    of the module stays importable when OIDC is not in use.
    """

    JWKS_REFETCH_MIN_INTERVAL = 60

    def __init__(self) -> None:
        self._config: OidcConfig | None = None
        self._metadata: dict[str, Any] | None = None
        self._jwks: Any = None
        self._jwks_fetched_at: float = 0.0
        self._jwks_last_refetch: float | None = None
        self._transport: Any = None

    # --- config / metadata ------------------------------------------------

    @property
    def config(self) -> OidcConfig:
        if self._config is None:
            self._config = OidcConfig.from_env()
        return self._config

    def set_config(self, config: OidcConfig) -> None:
        """Override the env-derived config (used in tests)."""
        self._config = config
        self._metadata = None
        self._jwks = None

    def set_transport(self, transport) -> None:
        """Inject an ``httpx`` transport for all IdP calls (used in tests)."""
        self._transport = transport

    def _client(self):
        import httpx

        return httpx.Client(timeout=10.0, transport=self._transport)

    def _http_get(self, url: str) -> dict:
        with self._client() as client:
            resp = client.get(url)
            resp.raise_for_status()
            return resp.json()

    @property
    def metadata(self) -> dict[str, Any]:
        if self._metadata is None:
            well_known = f"{self.config.issuer}/.well-known/openid-configuration"
            self._metadata = self._http_get(well_known)
        return self._metadata

    @property
    def authorization_endpoint(self) -> str:
        return self.metadata["authorization_endpoint"]

    @property
    def token_endpoint(self) -> str:
        return self.metadata["token_endpoint"]

    @property
    def userinfo_endpoint(self) -> str | None:
        return self.metadata.get("userinfo_endpoint")

    @property
    def end_session_endpoint(self) -> str | None:
        return self.metadata.get("end_session_endpoint")

    # --- JWKS / verification ---------------------------------------------

    def _get_jwks(self, force: bool = False):
        from authlib.jose import JsonWebKey

        ttl = self.config.jwks_ttl_seconds
        if force or self._jwks is None or (time.time() - self._jwks_fetched_at) > ttl:
            raw = self._http_get(self.metadata["jwks_uri"])
            self._jwks = JsonWebKey.import_key_set(raw)
            self._jwks_fetched_at = time.time()
            if force:
                self._jwks_last_refetch = self._jwks_fetched_at
        return self._jwks

    def set_jwks(self, jwks) -> None:
        """Inject a key set directly (used in tests to avoid network).

        Counts as a fetch for the TTL only, not for the refetch rate limit.
        """
        self._jwks = jwks
        self._jwks_fetched_at = time.time()

    @staticmethod
    def _key_ids(jwks) -> set:
        return {k.as_dict().get("kid") for k in getattr(jwks, "keys", [])}

    def verify_jwt(self, token: str, *, audiences: tuple[str, ...] | None = None) -> dict:
        """Validate a JWT and return its claims, raising on any failure.

        ``audiences`` overrides the accepted ``aud`` values; ``None`` uses
        ``config.audiences`` (the API audiences, for bearer tokens). ID tokens
        are always issued to the client, so the callback passes ``(client_id,)``.
        """
        from authlib.jose import JsonWebToken
        from authlib.jose.errors import JoseError

        try:
            header = self._unverified_header(token)
        except Exception as exc:
            raise ValueError(f"Invalid OIDC token: malformed header ({exc})") from exc
        alg = header.get("alg")
        if (
            not isinstance(alg, str)
            or alg.lower() == "none"
            or alg.upper().startswith("HS")
            or alg not in self.config.algorithms
        ):
            raise ValueError(f"Invalid OIDC token: algorithm {alg!r} not allowed")
        allowed = [
            a for a in self.config.algorithms
            if a.lower() != "none" and not a.upper().startswith("HS")
        ]

        jwks = self._get_jwks()
        kid = header.get("kid")
        if kid is not None and kid not in self._key_ids(jwks):
            now = time.time()
            last = self._jwks_last_refetch
            if last is None or (now - last) >= self.JWKS_REFETCH_MIN_INTERVAL:
                self._jwks_last_refetch = now
                try:
                    jwks = self._get_jwks(force=True)
                except Exception:
                    # Keep verifying against the cached key set. No token data logged.
                    logger.warning("JWKS refetch failed", exc_info=True)

        claims_options = {
            "iss": {"essential": True, "value": self.config.issuer},
            "exp": {"essential": True},
        }
        try:
            claims = JsonWebToken(allowed).decode(token, jwks, claims_options=claims_options)
            claims.validate()
        except (JoseError, ValueError) as exc:
            raise ValueError(f"Invalid OIDC token: {exc}") from exc

        if audiences is None:
            audiences = self.config.audiences
        if audiences:
            aud = claims.get("aud")
            token_auds = {aud} if isinstance(aud, str) else set(aud or [])
            if not token_auds.intersection(audiences):
                raise ValueError("Invalid OIDC token: audience mismatch")
        return dict(claims)

    @staticmethod
    def _unverified_header(token: str) -> dict:
        import base64
        import json

        raw = token.split(".")[0]
        header = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
        if not isinstance(header, dict):
            raise ValueError("header is not an object")
        return header

    # --- authorization-code flow -----------------------------------------

    def exchange_code(self, code: str, redirect_uri: str, code_verifier: str | None) -> dict:
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": self.config.client_id,
        }
        if self.config.client_secret:
            data["client_secret"] = self.config.client_secret
        if code_verifier:
            data["code_verifier"] = code_verifier

        with self._client() as client:
            resp = client.post(self.token_endpoint, data=data)
            resp.raise_for_status()
            return resp.json()
