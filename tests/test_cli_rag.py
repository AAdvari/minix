"""CLI integration tests; no databases, model providers, or RAG extras required."""

import ast
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dotenv import dotenv_values
from typer.testing import CliRunner

from minix.core.cli.cli import app
from minix.core.cli.commands.init_scaffold import minix_pip_install_spec


class RagCliTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        original = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, original)
        self.version = patch(
            "minix.core.cli.commands.init_scaffold._minix_version_constraint",
            return_value="~=0.3.0",
        )
        self.version.start()
        self.addCleanup(self.version.stop)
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

    def init(self, *args):
        return self.invoke("init", "demo", "--no-extras", "--db-driver", "postgresql", *args)

    def snapshot(self):
        return {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def assert_rag_project(self):
        source = (self.root / "config.py").read_text()
        ast.parse(source)
        self.assertEqual(source.count('"minix.core.modules.rag.RagModule"'), 1)
        self.assertEqual(source.count('"minix.core.modules.api_key.ApiKeyModule"'), 1)
        for name in (".env", ".env.example"):
            values = dotenv_values(self.root / name)
            self.assertEqual(values["LLM_MODEL"], "gpt-4o")
            self.assertEqual(values["EMBEDDING_DIMENSION"], "1536")
            self.assertEqual(values["QDRANT_URL"], "http://localhost:6333")
        dockerfile = (self.root / "Dockerfile").read_text()
        self.assertIn("poppler-utils", dockerfile)
        # The image installs the requirement, which now asks for RAG.
        self.assertIn("pip install -r requirements.txt", dockerfile)
        self.assertRegex((self.root / "requirements.txt").read_text(), r"minix\[[^\]]*rag[^\]]*\]~=0\.3\.0")
        self.assertNotIn("__BEGIN_", source + dockerfile)

    def test_plain_init_keeps_rag_optional(self):
        self.init()
        self.assertNotIn("RagModule", (self.root / "config.py").read_text())
        self.assertNotIn("LLM_MODEL", (self.root / ".env").read_text())
        self.assertNotIn("qdrant:", (self.root / "compose.yaml").read_text())
        self.assertNotIn("poppler", (self.root / "Dockerfile").read_text())

    def test_init_rag_enables_dependencies_even_with_no_extras(self):
        self.init("--rag")
        self.assert_rag_project()
        compose = (self.root / "compose.yaml").read_text()
        self.assertIn("  postgres:", compose)
        self.assertIn("  qdrant:", compose)
        self.assertIn("qdrant_connections", (self.root / "config.py").read_text())

    def test_rag_extra_is_an_alias_for_init_flag(self):
        self.invoke("init", "demo", "--extras", "rag", "--db-driver", "postgresql,mysql")
        self.assert_rag_project()
        self.assertEqual(dotenv_values(self.root / ".env")["DB_DRIVER"], "postgresql")

    def test_mysql_only_rag_init_fails_without_writing(self):
        result = self.invoke("init", "demo", "--rag", "--db-driver", "mysql", success=False)
        self.assertIn("requires PostgreSQL", result.output)
        self.assertEqual(self.snapshot(), {})

    def test_add_rag_preserves_values_and_is_idempotent(self):
        self.init()
        with (self.root / ".env").open("a") as stream:
            stream.write("\nLLM_MODEL=custom/model\nOPENAI_API_KEY=keep-me\nQDRANT_PORT=7333\n")
        self.invoke("add", "rag", "--yes")
        env = dotenv_values(self.root / ".env")
        self.assertEqual(env["LLM_MODEL"], "custom/model")
        self.assertEqual(env["OPENAI_API_KEY"], "keep-me")
        self.assertEqual(env["QDRANT_PORT"], "7333")
        self.assertEqual(env["QDRANT_URL"], "http://localhost:7333")
        compose = (self.root / "compose.yaml").read_text()
        self.assertIn("  qdrant:", compose)
        self.assertIn("QDRANT_URL: http://qdrant:6333", compose)
        self.assertIn("poppler-utils", (self.root / "Dockerfile").read_text())
        previous = self.snapshot()
        result = self.invoke("add", "rag")
        self.assertIn("already enabled", result.output)
        self.assertEqual(self.snapshot(), previous)

    def test_add_rag_does_not_duplicate_init_dependencies(self):
        self.init("--rag", "--qdrant-port", "7333")
        docker_files = {name: (self.root / name).read_bytes() for name in ("compose.yaml", "Dockerfile")}
        self.invoke("add", "rag")
        self.assertEqual({name: (self.root / name).read_bytes() for name in docker_files}, docker_files)
        self.assertEqual((self.root / "compose.yaml").read_text().count("image: qdrant"), 1)
        self.assertEqual(dotenv_values(self.root / ".env")["QDRANT_URL"], "http://localhost:7333")

    def test_add_rag_never_edits_the_override(self):
        self.init()
        (self.root / "compose.override.yaml").write_text("services:\n  web:\n    image: nginx\n")
        mine = (self.root / "compose.override.yaml").read_bytes()
        self.invoke("add", "rag", "--yes")
        self.assertEqual((self.root / "compose.override.yaml").read_bytes(), mine)
        self.assertIn("  qdrant:", (self.root / "compose.yaml").read_text())
        self.assertIn("poppler-utils", (self.root / "Dockerfile").read_text())

    def test_add_rag_asks_before_overwriting_the_docker_files(self):
        self.init()
        docker_files = {name: (self.root / name).read_bytes() for name in ("compose.yaml", "Dockerfile")}
        result = self.runner.invoke(app, ["add", "rag"], input="n\n")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("+  qdrant:", result.output)  # the change is shown
        self.assertIn("Overwrite?", result.output)
        self.assertIn("You kept them as they are", result.output)
        self.assertEqual({name: (self.root / name).read_bytes() for name in docker_files}, docker_files)
        # Everything except Docker is still enabled.
        self.assertIn('"minix.core.modules.rag.RagModule"', (self.root / "config.py").read_text())

    def test_inline_list_comments_and_unicode_survive_without_running_config(self):
        config = self.root / "config.py"
        config.write_text(
            '# Café\nDATABASES = {"default": {"driver": "postgresql"}}\n'
            'INSTALLED_MODULES = ["my.CustomModule"  # keep this comment\n]\n'
            'raise RuntimeError("project code must not be executed")\n'
        )
        self.invoke("add", "rag")
        source = config.read_text()
        ast.parse(source)
        self.assertIn("# Café", source)
        self.assertIn("# keep this comment", source)
        self.assertIn('"my.CustomModule"', source)
        self.assertIn('"minix.core.modules.api_key.ApiKeyModule"', source)
        self.assertIn('"minix.core.modules.rag.RagModule"', source)

    def test_add_rejects_mysql_without_modifying_any_file(self):
        self.invoke("init", "demo", "--no-extras", "--db-driver", "mysql")
        previous = self.snapshot()
        result = self.invoke("add", "rag", success=False)
        self.assertIn("requires PostgreSQL", result.output)
        self.assertEqual(self.snapshot(), previous)

    def test_old_docker_layout_is_left_alone_with_steps_to_move(self):
        self.init()
        (self.root / "docker-compose.yml").write_text("services:\n  app:\n    build: .\n")
        docker_files = {
            name: (self.root / name).read_bytes()
            for name in ("docker-compose.yml", "compose.yaml", "Dockerfile")
        }
        result = self.invoke("add", "rag")
        self.assertIn("Docker files were not updated", result.output)
        self.assertIn("compose.override.yaml", result.output)
        self.assertEqual({name: (self.root / name).read_bytes() for name in docker_files}, docker_files)
        # Everything except Docker is still enabled.
        self.assertIn('"minix.core.modules.rag.RagModule"', (self.root / "config.py").read_text())

    def test_dynamic_module_list_fails_without_modifying_files(self):
        (self.root / "config.py").write_text(
            'DATABASES = {"default": {"driver": "postgresql"}}\n'
            'INSTALLED_MODULES = load_modules()\n'
        )
        previous = self.snapshot()
        self.invoke("add", "rag", success=False)
        self.assertEqual(self.snapshot(), previous)

    def test_add_requires_a_project(self):
        result = self.invoke("add", "rag", success=False)
        self.assertIn("No config.py", result.output)
        self.assertEqual(self.snapshot(), {})

    def test_db_driver_env_cannot_override_a_hardcoded_mysql_connection(self):
        (self.root / "config.py").write_text(
            'DATABASES = {"default": {"driver": "mysql"}}\nINSTALLED_MODULES = []\n'
        )
        (self.root / ".env").write_text("DB_DRIVER=postgresql\n")
        previous = self.snapshot()
        self.invoke("add", "rag", success=False)
        self.assertEqual(self.snapshot(), previous)

    def test_rag_dependency_cannot_pin_before_its_first_release(self):
        with patch("minix.core.cli.commands.init_scaffold._minix_version_constraint", return_value="~=0.2.2"):
            self.assertEqual(minix_pip_install_spec({"rag"}), "minix[rag]~=0.3.0")


    def test_add_rag_inserts_modules_without_blank_lines(self):
        self.init()
        self.invoke("add", "rag")
        source = (self.root / "config.py").read_text()
        self.assertNotRegex(source, r"\n[ \t]+\n")
        self.assertIn(
            '            # "src.modules.example.ExampleModule",\n'
            '            "minix.core.modules.rag.RagModule",\n'
            "        ]",
            source,
        )

    def test_add_rag_requires_and_generates_a_qdrant_api_key(self):
        self.init()
        self.invoke("add", "rag", "--yes")
        key = dotenv_values(self.root / ".env")["QDRANT_API_KEY"]
        self.assertRegex(key, r"^[0-9a-f]{48}$")
        self.assertEqual(dotenv_values(self.root / ".env.example")["QDRANT_API_KEY"], "change-me")
        compose = (self.root / "compose.yaml").read_text()
        self.assertNotIn("QDRANT_API_KEY:-", compose)
        self.assertIn("QDRANT__SERVICE__API_KEY: ${QDRANT_API_KEY:?", compose)

    def test_init_rag_writes_a_real_qdrant_api_key(self):
        self.init("--rag")
        self.assertRegex(dotenv_values(self.root / ".env")["QDRANT_API_KEY"], r"^[0-9a-f]{48}$")
        self.assertEqual(dotenv_values(self.root / ".env.example")["QDRANT_API_KEY"], "change-me")
        self.assertNotIn("QDRANT_API_KEY:-", (self.root / "compose.yaml").read_text())

    def test_add_rag_needs_no_compose_file_setting(self):
        self.init()
        with (self.root / ".env").open("a") as stream:
            stream.write("\nQDRANT_API_KEY=keep-me\n")
        result = self.invoke("add", "rag", "--yes")
        env = dotenv_values(self.root / ".env")
        # Compose finds compose.yaml and compose.override.yaml by itself.
        self.assertNotIn("COMPOSE_FILE", env)
        self.assertEqual(env["QDRANT_API_KEY"], "keep-me")
        self.assertIn("Start services: docker compose up --build", result.output)

    def test_add_rag_adds_the_extra_to_dependency_files(self):
        self.init()
        (self.root / "pyproject.toml").write_text(
            '[project]\nname = "demo"\ndependencies = [\n    "minix[postgresql] (>=0.3.1,<0.4.0)",\n'
            '    "minix-helper>=1",\n]\n'
        )
        (self.root / "requirements.txt").write_text("minix~=0.3.1\nrequests\n")
        result = self.invoke("add", "rag")
        self.assertIn('"minix[postgresql,rag] (>=0.3.1,<0.4.0)"', (self.root / "pyproject.toml").read_text())
        self.assertIn('"minix-helper>=1"', (self.root / "pyproject.toml").read_text())
        self.assertEqual((self.root / "requirements.txt").read_text(), "minix[rag]~=0.3.1\nrequests\n")
        self.assertIn("poetry lock", result.output)
        previous = self.snapshot()
        self.invoke("add", "rag")
        self.assertEqual(self.snapshot(), previous)

    def test_add_rag_adds_the_extra_to_poetry_dependencies(self):
        self.init()
        pyproject = self.root / "pyproject.toml"
        pyproject.write_text('[tool.poetry.dependencies]\npython = "^3.12"\nminix = "^0.3.1"\n')
        self.invoke("add", "rag")
        self.assertIn('minix = { version = "^0.3.1", extras = ["rag"] }', pyproject.read_text())
        pyproject.write_text('[tool.poetry.dependencies]\nminix = { version = "^0.3.1", extras = ["postgresql"] }\n')
        self.invoke("add", "rag")
        self.assertIn('extras = ["rag", "postgresql"]', pyproject.read_text())

    def test_empty_qdrant_connections_follow_the_environment(self):
        from types import SimpleNamespace

        from minix.core.conf.minix_settings import exports_from_config

        with patch.dict(os.environ, {"QDRANT_URL": "http://qdrant:6333", "QDRANT_API_KEY": "secret"}):
            exports = exports_from_config(SimpleNamespace(qdrant_connections={}))
        self.assertEqual(exports["QDRANT_CONNECTIONS"]["default"], {"url": "http://qdrant:6333", "api_key": "secret"})

if __name__ == "__main__":
    unittest.main()
