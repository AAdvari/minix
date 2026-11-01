import base64
import hashlib
import inspect
import logging
import secrets
from urllib.parse import unquote, urlencode, urlparse

import anyio.from_thread
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from minix.core.controller import Controller
from minix.core.registry import Registry
from minix.core.modules.oidc.dependencies import extract_roles
from minix.core.modules.oidc.hooks import OidcLoginHook
from minix.core.modules.oidc.session import encode_session, decode_session
from minix.core.modules.oidc.services.oidc_discovery_service import OidcDiscovery
from minix.core.modules.oidc.services.oidc_user_service import OidcUserService

logger = logging.getLogger(__name__)

FLOW_COOKIE = "minix_oidc_flow"
FLOW_TTL_SECONDS = 600


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


async def _await(awaitable):
    return await awaitable


def _run_login_hook(hook, claims: dict, token_resp: dict) -> None:
    """Call ``hook.on_login``; await it on the event loop if it is async.

    The callback is a sync endpoint running in a worker thread, so an async
    hook's awaitable is handed back to the loop via ``anyio.from_thread.run``.
    """
    result = hook.on_login(claims, token_resp)
    if inspect.isawaitable(result):
        try:
            anyio.from_thread.run(_await, result)
        finally:
            if inspect.iscoroutine(result):
                result.close()  # no-op once finished; avoids "never awaited"


def safe_redirect(target: str | None, config) -> str:
    """Return ``target`` only if it is a same-site path or an allow-listed host."""
    fallback = config.post_login_redirect
    if not target:
        return fallback
    decoded = unquote(target)
    if "\\" in decoded or any(ord(c) < 32 for c in decoded):
        return fallback
    if decoded.startswith("/"):
        return target if not decoded.startswith("//") else fallback
    # Absolute URL: validate the exact string that will be returned.
    parsed = urlparse(target)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return fallback
    if "@" in parsed.netloc or "%" in parsed.netloc:
        return fallback
    allowed = {h.lower() for h in config.allowed_redirect_hosts}
    if parsed.hostname.lower() in allowed:
        return target
    return fallback


class OidcController(Controller):
    """Browser-facing OIDC Authorization Code + PKCE endpoints.

    These routes are intentionally unprotected (no ``@protected`` marker) so the
    login round-trip can complete before a session exists.
    """

    def get_prefix(self):
        return ""

    def define_routes(self):
        self.router.add_api_route(path="/auth/oidc/login", endpoint=self.login, methods=["GET"], tags=["Auth OIDC"], description="Start the OIDC login flow (redirects to the IdP).")
        self.router.add_api_route(path="/auth/oidc/callback", endpoint=self.callback, methods=["GET"], tags=["Auth OIDC"], description="OIDC redirect URI: exchange the code and issue a session.")
        self.router.add_api_route(path="/auth/oidc/userinfo", endpoint=self.userinfo, methods=["GET"], tags=["Auth OIDC"], description="Return the current authenticated identity.")
        self.router.add_api_route(path="/auth/oidc/logout", endpoint=self.logout, methods=["GET"], tags=["Auth OIDC"], description="Clear the session and optionally sign out at the IdP.")

    def _discovery(self) -> OidcDiscovery:
        discovery = Registry().get(OidcDiscovery)
        if discovery is None:
            raise HTTPException(status_code=500, detail="OIDC is not configured.")
        return discovery

    def _redirect_uri(self, request: Request, config) -> str:
        return config.redirect_uri or str(request.url_for("callback"))

    def login(self, request: Request, redirect: str | None = None):
        discovery = self._discovery()
        config = discovery.config
        verifier, challenge = _pkce_pair()
        state = secrets.token_urlsafe(24)

        params = {
            "response_type": "code",
            "client_id": config.client_id,
            "redirect_uri": self._redirect_uri(request, config),
            "scope": config.scopes,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        url = f"{discovery.authorization_endpoint}?{urlencode(params)}"

        resp = RedirectResponse(url, status_code=302)
        flow = encode_session(
            config.session_secret,
            {"cv": verifier, "st": state, "rd": safe_redirect(redirect, config)},
            ttl_seconds=FLOW_TTL_SECONDS,
        )
        resp.set_cookie(
            FLOW_COOKIE, flow, httponly=True, max_age=FLOW_TTL_SECONDS,
            samesite="lax", secure=config.cookie_secure,
        )
        return resp

    def callback(self, request: Request, code: str | None = None, state: str | None = None):
        discovery = self._discovery()
        config = discovery.config

        flow_cookie = request.cookies.get(FLOW_COOKIE)
        if not code or not flow_cookie:
            raise HTTPException(status_code=400, detail="Missing OIDC authorization code or flow state.")
        try:
            flow = decode_session(config.session_secret, flow_cookie)
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid or expired OIDC flow state.")
        if state != flow.get("st"):
            raise HTTPException(status_code=400, detail="OIDC state mismatch.")

        token_resp = discovery.exchange_code(code, self._redirect_uri(request, config), flow.get("cv"))
        id_token = token_resp.get("id_token")
        if not id_token:
            raise HTTPException(status_code=400, detail="IdP did not return an id_token.")
        # ID tokens are audienced to the client, not to the API audiences.
        claims = discovery.verify_jwt(id_token, audiences=(config.client_id,))

        hook = Registry().get(OidcLoginHook)
        if hook is not None:
            try:
                _run_login_hook(hook, claims, token_resp)
            except Exception:
                # Never interpolate claims/token_resp: they may hold refresh tokens.
                logger.exception("OIDC login hook failed")
                raise HTTPException(status_code=500, detail="Login could not be completed.")

        sub = claims.get("sub")
        email = claims.get("email")
        name = claims.get("name") or claims.get("preferred_username")
        role = config.map_roles(extract_roles(claims, config.role_claim))

        user_service = Registry().get(OidcUserService)
        if user_service is not None:
            user_service.upsert(sub=sub, email=email, name=name, role=role, touch_login=True)

        session = encode_session(
            config.session_secret,
            {"sub": sub, "email": email, "name": name, "minix_role": role,
             "minix_orgs": claims.get(config.tenant_claim) if config.tenant_claim else None},
            ttl_seconds=config.session_ttl_seconds,
        )
        resp = RedirectResponse(flow.get("rd") or config.post_login_redirect, status_code=302)
        resp.set_cookie(
            config.session_cookie_name, session, httponly=True,
            max_age=config.session_ttl_seconds, samesite="lax", secure=config.cookie_secure,
        )
        resp.delete_cookie(FLOW_COOKIE)
        return resp

    def userinfo(self, request: Request):
        config = self._discovery().config
        cookie = request.cookies.get(config.session_cookie_name)
        if not cookie:
            raise HTTPException(status_code=401, detail="Not authenticated.")
        try:
            claims = decode_session(config.session_secret, cookie)
        except Exception:
            raise HTTPException(status_code=401, detail="Invalid or expired session.")
        return JSONResponse({
            "user_id": claims.get("sub"),
            "email": claims.get("email"),
            "name": claims.get("name"),
            "role": claims.get("minix_role"),
        })

    def logout(self, request: Request, redirect: str | None = None):
        config = self._discovery().config
        end_session = self._discovery().end_session_endpoint
        target = safe_redirect(redirect, config)
        if end_session:
            params = {"client_id": config.client_id, "post_logout_redirect_uri": target}
            target = f"{end_session}?{urlencode(params)}"
        resp = RedirectResponse(target, status_code=302)
        resp.delete_cookie(config.session_cookie_name)
        return resp
