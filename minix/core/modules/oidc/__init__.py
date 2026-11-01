from .config import OidcConfig
from .session import encode_session, decode_session
from .dependencies import (
    OidcContext,
    get_oidc_user,
    resolve_oidc_context,
    resolve_identity,
    RequireOidcRole,
    extract_roles,
)
from .hooks import OidcLoginHook
from .tenant import Tenant, resolve_tenant
from .entities import OidcUserEntity

OIDC_USERS_TABLE = OidcUserEntity.__table__
from .repositories import OidcUserRepository
from .errors import OidcError, OidcTokenRevoked, OidcExchangeDenied, OidcUnavailable
from .services import OidcUserService, OidcDiscovery, OidcTokenClient, TokenSet
from .controllers import OidcController
from .module import OidcModule
