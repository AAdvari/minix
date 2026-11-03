from fastapi import Depends, HTTPException, Response
from pydantic import BaseModel, Field

from minix.core.controller import Controller
from minix.core.registry import Registry
from minix.core.modules.auth.dependencies import CurrentUser, get_current_user
from minix.core.modules.auth.services import EmailTaken, RefreshTokenService, UserService
from minix.core.modules.auth.tokens import access_token_seconds, create_access_token


class RegisterRequest(BaseModel):
    email: str = Field(max_length=255, pattern=r"^[^@\s]+@[^@\s]+$")
    password: str = Field(min_length=8, max_length=256)


class LoginRequest(BaseModel):
    email: str = Field(max_length=255)
    password: str = Field(max_length=256)


class RefreshTokenRequest(BaseModel):
    refresh_token: str = Field(max_length=256)


class AuthController(Controller):

    def get_prefix(self) -> str:
        return "/auth"

    def _tokens(self, user, refresh_token: str) -> dict:
        return {
            "access_token": create_access_token(user),
            "token_type": "bearer",
            "expires_in": access_token_seconds(),
            "refresh_token": refresh_token,
        }

    def register(self, body: RegisterRequest, response: Response):
        try:
            user = Registry().get(UserService).register(body.email, body.password)
        except EmailTaken:
            raise HTTPException(status_code=409, detail="This email is already registered")
        response.status_code = 201
        return {"id": user.id, "email": user.email}

    def login(self, body: LoginRequest):
        user = Registry().get(UserService).authenticate(body.email, body.password)
        if user is None:
            raise HTTPException(status_code=401, detail="Wrong email or password")
        return self._tokens(user, Registry().get(RefreshTokenService).issue(user.id))

    def refresh(self, body: RefreshTokenRequest):
        refused = HTTPException(status_code=401, detail="Invalid or expired refresh token")
        rotated = Registry().get(RefreshTokenService).rotate(body.refresh_token)
        if rotated is None:
            raise refused
        user_id, refresh_token = rotated
        user = Registry().get(UserService).get_by_id(user_id)
        if user is None or not user.is_active:
            Registry().get(RefreshTokenService).revoke(refresh_token)
            raise refused
        return self._tokens(user, refresh_token)

    def logout(self, body: RefreshTokenRequest):
        Registry().get(RefreshTokenService).revoke(body.refresh_token)
        return Response(status_code=204)

    def me(self, user: CurrentUser = Depends(get_current_user)):
        return {"id": user.id, **user.claims}

    def define_routes(self):
        self.add_api_route("/register", self.register, methods=["POST"], tags=["Auth"])
        self.add_api_route("/login", self.login, methods=["POST"], tags=["Auth"])
        self.add_api_route("/refresh", self.refresh, methods=["POST"], tags=["Auth"])
        self.add_api_route("/logout", self.logout, methods=["POST"], tags=["Auth"])
        self.add_api_route("/me", self.me, methods=["GET"], tags=["Auth"])
