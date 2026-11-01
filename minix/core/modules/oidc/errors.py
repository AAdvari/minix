class OidcError(Exception):
    """Base class for failures talking to the OIDC provider."""


class OidcTokenRevoked(OidcError):
    """The refresh/offline token is no longer valid (``invalid_grant``)."""


class OidcExchangeDenied(OidcError):
    """The IdP refused the request (client or policy denied it)."""


class OidcUnavailable(OidcError):
    """The IdP could not be reached or returned an unusable response."""
