import os
import unittest
import uuid

from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from minix.core.modules.auth import BaseUser, EmailPasswordLogin, auth_module
from minix.core.modules.auth.passwords import hash_password, verify_password
from minix.core.modules.auth.tokens import decode_access_token, token_claims


class User(BaseUser, EmailPasswordLogin):
    phone: Mapped[str | None] = mapped_column(String(50), nullable=True)

    token_claims = ("phone",)
    register_fields = ("phone",)


class ClaimTests(unittest.TestCase):
    def test_every_class_adds_its_claims_and_none_replaces_another(self):
        user = User(email="emad@example.com", phone="+43 1 234")

        self.assertEqual(token_claims(user), {"email": "emad@example.com", "phone": "+43 1 234"})

    def test_the_order_of_the_base_classes_does_not_matter(self):
        class MixinFirst(EmailPasswordLogin, BaseUser):
            __tablename__ = "auth_users_mixin_first"

        user = MixinFirst(email="emad@example.com")

        self.assertEqual(token_claims(user), {"email": "emad@example.com"})

    def test_dates_become_iso_strings(self):
        from datetime import datetime

        class UserWithDate(BaseUser, EmailPasswordLogin):
            __tablename__ = "auth_users_with_date"
            token_claims = ("created_at",)

        user = UserWithDate(email="emad@example.com", created_at=datetime(2026, 11, 3, 12, 0))

        self.assertEqual(token_claims(user)["created_at"], "2026-11-03T12:00:00")

    def test_claim_functions_add_claims_that_are_not_user_columns(self):
        user = User(email="emad@example.com", phone="+43 1 234")

        self.assertEqual(token_claims(user, [lambda user: {"org_ids": [1, 5]}]), {"email": "emad@example.com", "phone": "+43 1 234", "org_ids": [1, 5]})

    def test_a_claim_function_cannot_replace_another_claim(self):
        def email_again(user):
            return {"email": "someone@example.com"}

        def subject(user):
            return {"sub": "1"}

        user = User(email="emad@example.com")
        for function in (email_again, subject):
            with self.assertRaises(ValueError):
                token_claims(user, [function])


class PasswordTests(unittest.TestCase):
    def test_hash_is_pbkdf2_sha256_with_600000_iterations(self):
        algorithm, iterations, _salt, _digest = hash_password("correct horse").split("$")
        self.assertEqual((algorithm, iterations), ("pbkdf2_sha256", "600000"))

    def test_verify_accepts_only_the_right_password(self):
        stored = hash_password("correct horse")
        self.assertTrue(verify_password("correct horse", stored))
        self.assertFalse(verify_password("wrong horse", stored))

    def test_same_password_gets_a_different_hash_each_time(self):
        self.assertNotEqual(hash_password("correct horse"), hash_password("correct horse"))


class AuthModuleFactoryTests(unittest.TestCase):
    def test_needs_the_project_user_class(self):
        with self.assertRaises(TypeError):
            auth_module()

    def test_rejects_the_abstract_base_and_unrelated_classes(self):
        for wrong in (BaseUser, EmailPasswordLogin, dict):
            with self.subTest(wrong=wrong), self.assertRaises(TypeError):
                auth_module(user=wrong)

    def test_rejects_listed_fields_the_user_does_not_have(self):
        class UserWithTypo(BaseUser, EmailPasswordLogin):
            __tablename__ = "auth_users_with_typo"
            register_fields = ("frist_name",)

        with self.assertRaisesRegex(TypeError, "frist_name"):
            auth_module(user=UserWithTypo)

    def test_claims_must_be_functions(self):
        with self.assertRaises(TypeError):
            auth_module(user=User, claims=["org_ids"])

    def test_needs_a_login_method(self):
        class UserWithoutLogin(BaseUser):
            __tablename__ = "auth_users_without_login"

        with self.assertRaises(TypeError):
            auth_module(user=UserWithoutLogin)

    def test_base_user_adds_only_is_active_to_the_minix_entity_fields(self):
        self.assertEqual(set(BaseUser.__annotations__), {"is_active"})

    def test_project_user_gets_the_auth_users_table_with_the_login_columns(self):
        self.assertEqual(User.__table__.name, "auth_users")
        self.assertEqual(
            {c.name for c in User.__table__.columns},
            {"id", "is_active", "created_at", "updated_at", "email", "password", "phone"},
        )


@unittest.skipUnless(os.environ.get("MINIX_TEST_POSTGRES_PORT"), "set MINIX_TEST_POSTGRES_PORT")
class AuthApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from minix.core.bootstrap import bootstrap_from_settings
        from minix.core.conf import settings
        from minix.core.connectors import SqlConnector, SqlConnectorConfig
        from minix.core.entity.sql_entity import Base
        from minix.core.modules.auth import RefreshTokenEntity
        from minix.core.registry import Registry

        port = int(os.environ["MINIX_TEST_POSTGRES_PORT"])
        cls.database = f"minix_test_{uuid.uuid4().hex[:8]}"
        cls.admin = f"postgresql://minix:minix@localhost:{port}/postgres"
        with psycopg.connect(cls.admin, autocommit=True) as conn:
            conn.execute(f'CREATE DATABASE "{cls.database}"')

        connector = SqlConnector(SqlConnectorConfig(
            username="minix", password="minix", host="localhost", port=port, database=cls.database, driver="postgresql",
        ))
        Registry().register(SqlConnector, connector)
        settings.SECRET_KEY = "test-secret-long-enough-for-hs256-signing"
        # Each test sets the claims it wants the claim function to add.
        cls.extra_claims = {}
        bootstrap_from_settings(modules=[auth_module(user=User, claims=[lambda user: dict(cls.extra_claims)])], connectors=[])
        cls.engine = connector.get_engine()
        cls.tables = [User.__table__, RefreshTokenEntity.__table__]
        Base.metadata.create_all(cls.engine, tables=cls.tables)
        cls.client = TestClient(Registry().get(FastAPI))
        cls.settings = settings

    @classmethod
    def tearDownClass(cls):
        import psycopg

        cls.engine.dispose()
        with psycopg.connect(cls.admin, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{cls.database}" WITH (FORCE)')

    def setUp(self):
        from sqlalchemy import text

        with self.engine.begin() as conn:
            conn.execute(text("TRUNCATE auth_refresh_tokens, auth_users RESTART IDENTITY CASCADE"))
        self.settings.AUTH_ACCESS_TOKEN_TTL = 900
        self.extra_claims.clear()

    def register(self, email="emad@example.com", password="correct horse", **fields):
        return self.client.post("/auth/register", json={"email": email, "password": password, **fields})

    def login(self, email="emad@example.com", password="correct horse"):
        return self.client.post("/auth/login", json={"email": email, "password": password})

    def me(self, access_token):
        return self.client.get("/auth/me", headers={"Authorization": f"Bearer {access_token}"})

    def test_register_login_and_me(self):
        registered = self.register()
        tokens = self.login().json()

        self.assertEqual(registered.status_code, 201)
        self.assertNotIn("password", registered.json())
        self.assertEqual(tokens["token_type"], "bearer")
        self.assertEqual(tokens["expires_in"], 15 * 60)
        self.assertEqual(self.me(tokens["access_token"]).json(), {"id": 1, "email": "emad@example.com", "phone": None})

    def test_access_token_carries_the_claims_the_project_user_defines(self):
        from sqlalchemy import text

        self.register()
        with self.engine.begin() as conn:
            conn.execute(text("UPDATE auth_users SET phone = '+43 1 234'"))

        me = self.me(self.login().json()["access_token"]).json()

        self.assertEqual(me["phone"], "+43 1 234")

    def test_claim_functions_run_again_at_every_refresh(self):
        self.extra_claims["org_ids"] = [1]
        self.register()
        tokens = self.login().json()

        self.extra_claims["org_ids"] = [1, 5]
        refreshed = self.client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]}).json()

        self.assertEqual(decode_access_token(tokens["access_token"])["org_ids"], [1])
        self.assertEqual(decode_access_token(refreshed["access_token"])["org_ids"], [1, 5])

    def test_register_accepts_the_fields_the_user_class_lists(self):
        registered = self.register(phone="+43 1 234")

        self.assertEqual(registered.status_code, 201)
        self.assertEqual(registered.json(), {"id": 1, "email": "emad@example.com", "phone": "+43 1 234"})
        self.assertEqual(self.me(self.login().json()["access_token"]).json()["phone"], "+43 1 234")

    def test_register_ignores_fields_the_user_class_does_not_list(self):
        from sqlalchemy import text

        self.register(is_active=False, id=99)
        with self.engine.connect() as conn:
            row = conn.execute(text("SELECT id, is_active FROM auth_users")).one()

        self.assertEqual(tuple(row), (1, True))

    def test_register_checks_the_length_of_listed_fields(self):
        self.assertEqual(self.register(phone="9" * 51).status_code, 422)

    def test_email_is_unique_and_case_insensitive(self):
        self.register(email="Emad@Example.com")

        self.assertEqual(self.register(email="emad@example.com").status_code, 409)
        self.assertEqual(self.login(email="EMAD@example.com").status_code, 200)

    def test_password_is_never_stored_as_given(self):
        from sqlalchemy import text

        self.register()
        with self.engine.connect() as conn:
            stored = conn.scalar(text("SELECT password FROM auth_users"))

        self.assertTrue(stored.startswith("pbkdf2_sha256$600000$"))

    def test_short_password_is_rejected(self):
        self.assertEqual(self.register(password="short").status_code, 422)

    def test_wrong_password_and_unknown_email_get_the_same_answer(self):
        self.register()
        wrong_password = self.login(password="wrong horse")
        unknown_email = self.login(email="nobody@example.com")

        self.assertEqual(wrong_password.status_code, 401)
        self.assertEqual(wrong_password.json(), unknown_email.json())

    def test_me_needs_a_valid_access_token(self):
        self.assertEqual(self.client.get("/auth/me").status_code, 401)
        self.assertEqual(self.me("not-a-token").status_code, 401)

    def test_expired_access_token_is_rejected(self):
        self.register()
        self.settings.AUTH_ACCESS_TOKEN_TTL = -1
        expired = self.login().json()["access_token"]

        self.assertEqual(self.me(expired).status_code, 401)

    def test_refresh_returns_new_tokens_and_the_old_refresh_token_stops_working(self):
        self.register()
        first = self.login().json()
        second = self.client.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})

        self.assertEqual(second.status_code, 200)
        self.assertNotEqual(second.json()["refresh_token"], first["refresh_token"])
        self.assertEqual(self.me(second.json()["access_token"]).status_code, 200)

    def test_reusing_an_old_refresh_token_revokes_the_whole_chain(self):
        self.register()
        first = self.login().json()["refresh_token"]
        second = self.client.post("/auth/refresh", json={"refresh_token": first}).json()["refresh_token"]

        reused = self.client.post("/auth/refresh", json={"refresh_token": first})
        after_reuse = self.client.post("/auth/refresh", json={"refresh_token": second})

        self.assertEqual(reused.status_code, 401)
        self.assertEqual(after_reuse.status_code, 401)

    def test_logout_revokes_the_refresh_token(self):
        self.register()
        refresh_token = self.login().json()["refresh_token"]

        logout = self.client.post("/auth/logout", json={"refresh_token": refresh_token})
        refresh = self.client.post("/auth/refresh", json={"refresh_token": refresh_token})

        self.assertEqual(logout.status_code, 204)
        self.assertEqual(refresh.status_code, 401)

    def test_inactive_user_cannot_log_in_or_refresh(self):
        from sqlalchemy import text

        self.register()
        refresh_token = self.login().json()["refresh_token"]
        with self.engine.begin() as conn:
            conn.execute(text("UPDATE auth_users SET is_active = false"))

        self.assertEqual(self.login().status_code, 401)
        self.assertEqual(self.client.post("/auth/refresh", json={"refresh_token": refresh_token}).status_code, 401)


if __name__ == "__main__":
    unittest.main()
