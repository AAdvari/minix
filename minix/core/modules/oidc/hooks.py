from typing import Protocol, runtime_checkable


@runtime_checkable
class OidcLoginHook(Protocol):
    """Optional app extension point invoked once per successful OIDC login.

    Register with ``Registry().register(OidcLoginHook, instance)``. Receives the
    verified id_token claims and the raw token-endpoint response (which may
    include a refresh token). minix never persists or logs these values; the
    hook owns their storage. If it raises, the login fails with HTTP 500.
    """

    def on_login(self, claims: dict, token_response: dict) -> None: ...
