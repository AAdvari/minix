from minix.core.module import BusinessModule
from minix.core.modules.auth.entities import BaseUser, EmailPasswordLogin, RefreshTokenEntity
from minix.core.modules.auth.repositories import RefreshTokenRepository, UserRepository
from minix.core.modules.auth.services import RefreshTokenService, UserService
from minix.core.modules.auth.controllers import AuthController


def auth_module(*, user: type[BaseUser]) -> BusinessModule:
    """Email + password login for the project's own user class.

    Short-lived JWT access tokens and rotating refresh tokens; independent of
    the oidc and api_key modules. ``minix add auth`` writes the project side.
    """
    if not (isinstance(user, type) and issubclass(user, BaseUser) and hasattr(user, "__table__")):
        raise TypeError("auth_module(user=...) needs the project's user class: class User(BaseUser, EmailPasswordLogin).")
    if not issubclass(user, EmailPasswordLogin):
        # The only login method so far; its routes are the ones AuthController serves.
        raise TypeError(f"{user.__name__} needs a login method: class {user.__name__}(BaseUser, EmailPasswordLogin).")
    return (
        BusinessModule('auth')
            .add_binding(user, UserRepository, UserService)
            .add_binding(RefreshTokenEntity, RefreshTokenRepository, RefreshTokenService)
            .add_controller(AuthController)
    )
