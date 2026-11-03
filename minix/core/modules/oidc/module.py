from minix.core.module import BusinessModule
from minix.core.modules.oidc.entities import OidcUserEntity
from minix.core.modules.oidc.repositories import OidcUserRepository
from minix.core.modules.oidc.services import OidcUserService, OidcDiscovery, OidcTokenClient
from minix.core.modules.oidc.controllers import OidcController

# Standalone OIDC single sign-on module (independent of the `auth` and `api_key` modules).
# Registers the OIDC user store, the discovery/JWKS helper, the token client and
# the auth-code login controller.
OidcModule = (
    BusinessModule('oidc_module')
        .add_binding(OidcUserEntity, OidcUserRepository, OidcUserService)
        .add_helper_service(OidcDiscovery)
        .add_helper_service(OidcTokenClient)
        .add_controller(OidcController)
    )
