from collections.abc import Callable, Sequence

from minix.core.module import BusinessModule
from minix.core.modules.auth.entities import BaseUser, EmailPasswordLogin, RefreshTokenEntity, joined_fields
from minix.core.modules.auth.repositories import RefreshTokenRepository, UserRepository
from minix.core.modules.auth.services import RefreshTokenService, UserService
from minix.core.modules.auth.controllers import AuthController


def auth_module(*, user: type[BaseUser], claims: Sequence[Callable[[BaseUser], dict]] = ()) -> BusinessModule:
    """Email + password login for the project's own user class.

    Short-lived JWT access tokens and rotating refresh tokens; independent of
    the oidc and api_key modules. ``minix add auth`` writes the project side.

    ``claims`` are functions that add claims from outside the user row, such as the
    organizations a user belongs to. Each gets the user and returns a dict; they run
    at login and at every refresh.
    """
    if not (isinstance(user, type) and issubclass(user, BaseUser) and hasattr(user, "__table__")):
        raise TypeError("auth_module(user=...) needs the project's user class: class User(BaseUser, EmailPasswordLogin).")
    if not issubclass(user, EmailPasswordLogin):
        # The only login method so far; its routes are the ones AuthController serves.
        raise TypeError(f"{user.__name__} needs a login method: class {user.__name__}(BaseUser, EmailPasswordLogin).")
    unknown = [name for name in joined_fields(user, "register_fields") if name not in user.__table__.columns]
    unknown += [name for name in joined_fields(user, "token_claims") if not hasattr(user, name)]
    if unknown:
        raise TypeError(f"{user.__name__} lists fields it does not have: {', '.join(unknown)}.")
    if not all(callable(function) for function in claims):
        raise TypeError("auth_module(claims=...) needs functions that take the user and return a dict of claims.")
    # A subclass per module carries this module's claim functions, so nothing is shared between modules.
    controller = type("AuthController", (AuthController,), {"claim_functions": tuple(claims)})
    return (
        BusinessModule('auth')
            .add_binding(user, UserRepository, UserService)
            .add_binding(RefreshTokenEntity, RefreshTokenRepository, RefreshTokenService)
            .add_controller(controller)
    )
