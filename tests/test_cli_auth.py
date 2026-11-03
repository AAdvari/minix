"""`minix add auth` integration tests; no database required."""

import ast
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dotenv import dotenv_values
from typer.testing import CliRunner

from minix.core.cli.cli import app

USERS_MODULE = '"src.modules.users.UsersModule"'


class AuthCliTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        original = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, original)
        version = patch("minix.core.cli.commands.init_scaffold._minix_version_constraint", return_value="~=0.3.0")
        version.start()
        self.addCleanup(version.stop)
        environment = patch.dict(os.environ, {}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.runner = CliRunner()

    def invoke(self, *args, success=True):
        result = self.runner.invoke(app, list(args))
        if success:
            self.assertEqual(result.exit_code, 0, result.output + repr(result.exception))
        else:
            self.assertNotEqual(result.exit_code, 0, result.output)
        return result

    def init(self):
        self.invoke("init", "demo", "--no-extras", "--db-driver", "postgresql")

    def test_writes_the_project_user_and_registers_its_module(self):
        self.init()
        self.invoke("add", "auth")

        user = (self.root / "src/modules/users/entities/user_entity.py").read_text()
        module = (self.root / "src/modules/users/module.py").read_text()
        config = (self.root / "config.py").read_text()
        self.assertIn("class User(BaseUser, EmailPasswordLogin):", user)
        self.assertIn("UsersModule = auth_module(user=User)", module)
        self.assertEqual(config.count(USERS_MODULE), 1)
        for path in self.root.joinpath("src/modules/users").rglob("*.py"):
            ast.parse(path.read_text())
        ast.parse(config)

    def test_sets_a_secret_key_and_the_token_lifetimes(self):
        self.init()
        self.invoke("add", "auth")

        env = dotenv_values(self.root / ".env")
        example = dotenv_values(self.root / ".env.example")
        self.assertGreaterEqual(len(env["SECRET_KEY"]), 32)
        self.assertEqual(example["SECRET_KEY"], "change-me")
        for values in (env, example):
            self.assertEqual(values["AUTH_ACCESS_TOKEN_TTL"], "900")
            self.assertEqual(values["AUTH_REFRESH_TOKEN_TTL"], "2592000")

    def test_keeps_an_existing_secret_key(self):
        self.init()
        with open(self.root / ".env", "a") as env:
            env.write("SECRET_KEY=already-set\n")

        self.invoke("add", "auth")

        self.assertEqual(dotenv_values(self.root / ".env")["SECRET_KEY"], "already-set")

    def test_running_twice_changes_nothing(self):
        self.init()
        self.invoke("add", "auth")
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

        result = self.invoke("add", "auth")

        self.assertIn("already enabled", result.output)
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_keeps_a_users_module_the_project_already_changed(self):
        self.init()
        self.invoke("add", "auth")
        user = self.root / "src/modules/users/entities/user_entity.py"
        user.write_text(user.read_text().replace("    pass\n", "    phone: str | None = None\n"))

        self.invoke("add", "auth")

        self.assertIn("phone", user.read_text())

    def test_refuses_an_unrelated_users_module(self):
        self.init()
        (self.root / "src/modules/users").mkdir(parents=True)
        (self.root / "src/modules/users/module.py").write_text("UsersModule = None\n")

        result = self.invoke("add", "auth", success=False)

        self.assertIn("src/modules/users", result.output)
        self.assertNotIn(USERS_MODULE, (self.root / "config.py").read_text())

    def test_needs_a_minix_project(self):
        result = self.invoke("add", "auth", success=False)

        self.assertIn("config.py", result.output)


if __name__ == "__main__":
    unittest.main()
