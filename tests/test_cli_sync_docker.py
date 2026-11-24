"""`minix sync docker`: minix regenerates the Docker files it owns and never edits the project's own.

Set MINIX_TEST_DOCKER=1 to also check the generated files with `docker compose config`.
"""

import json
import os
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from minix.core.cli.cli import app
from minix.core.cli.commands.sync_docker import GENERATED_MARK

OWN_FILES = ("Dockerfile", "compose.override.yaml")
GENERATED_FILES = ("compose.yaml", ".minix/Dockerfile", ".minix/docker.toml")


class SyncDockerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        original = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, original)
        version = patch(
            "minix.core.cli.commands.init_scaffold._minix_version_constraint", return_value="~=0.3.0"
        )
        version.start()
        self.addCleanup(version.stop)
        environment = patch.dict(os.environ, {}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.runner = CliRunner()

    def invoke(self, *args, code=0):
        result = self.runner.invoke(app, list(args))
        self.assertEqual(result.exit_code, code, result.output + repr(result.exception))
        return result

    def init(self, *args):
        return self.invoke("init", "demo", "--no-extras", "--db-driver", "postgresql", *args)

    def read(self, name):
        return (self.root / name).read_text()

    def snapshot(self):
        return {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def features(self):
        return tomllib.loads(self.read(".minix/docker.toml"))["features"]

    def test_init_splits_docker_files_between_minix_and_the_project(self):
        self.init()
        for name in ("compose.yaml", ".minix/Dockerfile"):
            self.assertTrue(self.read(name).startswith(GENERATED_MARK), name)
        for name in OWN_FILES:
            self.assertFalse(self.read(name).startswith(GENERATED_MARK), name)
        self.assertIn("\nFROM minix-base\n", self.read("Dockerfile"))
        self.assertIn("minix-base: service:minix-base", self.read("compose.yaml"))
        self.assertEqual(self.features(), ["postgresql"])
        self.assertFalse((self.root / "docker-compose.yml").exists())

    def test_sync_rewrites_minix_files_and_never_the_projects(self):
        self.init()
        (self.root / "compose.override.yaml").write_text("services:\n  web:\n    image: nginx\n")
        (self.root / "Dockerfile").write_text("FROM minix-base\nRUN echo custom\n")
        mine = {name: (self.root / name).read_bytes() for name in OWN_FILES}

        result = self.invoke("sync", "docker", "--features", "postgresql,ai")

        self.assertEqual({name: (self.root / name).read_bytes() for name in OWN_FILES}, mine)
        self.assertIn("  mlflow:", self.read("compose.yaml"))
        self.assertEqual(self.features(), ["ai", "postgresql"])
        self.assertIn("kept Dockerfile", result.output)

    def test_check_reports_edited_generated_files_and_sync_restores_them(self):
        self.init()
        generated = self.read("compose.yaml")
        (self.root / "compose.yaml").write_text(generated.replace("redis:latest", "redis:7"))
        edited = self.snapshot()

        result = self.invoke("sync", "docker", "--check", code=1)
        self.assertIn("updated compose.yaml", result.output)
        self.assertEqual(self.snapshot(), edited)

        self.invoke("sync", "docker")
        self.assertEqual(self.read("compose.yaml"), generated)
        self.invoke("sync", "docker", "--check")

    def test_a_missing_dockerfile_is_created_again(self):
        # compose.yaml builds the app from it.
        self.init()
        (self.root / "Dockerfile").unlink()
        result = self.invoke("sync", "docker", "--check", code=1)
        self.assertIn("created Dockerfile", result.output)
        self.invoke("sync", "docker")
        self.assertIn("\nFROM minix-base\n", self.read("Dockerfile"))

    def test_a_deleted_override_stays_deleted(self):
        # Compose treats the override as optional; only a new project gets one, as a starting point.
        self.init()
        (self.root / "compose.override.yaml").unlink()

        result = self.invoke("sync", "docker", "--check")
        self.assertNotIn("compose.override.yaml", result.output)
        self.invoke("sync", "docker")
        self.invoke("sync", "docker", "--features", "postgresql,ai")
        self.invoke("add", "rag")

        self.assertFalse((self.root / "compose.override.yaml").exists())

    def test_old_layout_is_refused_with_the_steps_to_move(self):
        self.init()
        (self.root / "docker-compose.yml").write_text("services: {}\n")
        before = self.snapshot()
        result = self.invoke("sync", "docker", code=1)
        self.assertIn("old Docker layout", result.output)
        self.assertIn("compose.override.yaml", result.output)
        self.assertEqual(self.snapshot(), before)

    def test_a_compose_file_minix_did_not_write_is_not_overwritten(self):
        self.init()
        (self.root / "compose.yaml").write_text("services: {}\n")
        before = self.snapshot()
        result = self.invoke("sync", "docker", code=1)
        self.assertIn("not generated by minix", result.output)
        self.assertEqual(self.snapshot(), before)

    def test_the_first_sync_needs_the_features(self):
        (self.root / "config.py").write_text("")
        result = self.invoke("sync", "docker", code=1)
        self.assertIn("--features", result.output)

        self.invoke("sync", "docker", "--features", "postgresql,rag")
        # RAG needs Qdrant, so vdb comes with it.
        self.assertEqual(self.features(), ["postgresql", "rag", "vdb"])
        self.assertIn("  qdrant:", self.read("compose.yaml"))
        self.assertIn("poppler-utils", self.read(".minix/Dockerfile"))

    def test_features_are_checked(self):
        (self.root / "config.py").write_text("")
        for features, message in (
            ("postgresql,redis", "Unknown Docker feature"),
            ("rag", "need a SQL database"),
            ("mysql,rag", "RAG requires PostgreSQL"),
        ):
            with self.subTest(features):
                result = self.invoke("sync", "docker", "--features", features, code=1)
                self.assertIn(message, result.output)
        self.assertFalse((self.root / "compose.yaml").exists())

    def test_a_second_sql_engine_gets_its_own_connection_host(self):
        (self.root / "config.py").write_text("")
        self.invoke("sync", "docker", "--features", "mysql,postgresql")
        self.assertEqual(self.features(), ["mysql", "mysql_secondary", "postgresql"])
        compose = self.read("compose.yaml")
        self.assertIn("DB_HOST: postgres", compose)
        self.assertIn("MYSQL_DB_HOST: mysql", compose)

    def test_ports_chosen_at_init_survive_later_syncs(self):
        self.init("--app-port", "8001")
        self.invoke("add", "rag")
        self.assertIn("--port 8001", self.read("compose.yaml"))
        self.assertIn("EXPOSE 8001", self.read("Dockerfile"))

    def test_init_next_to_an_old_compose_file_keeps_it(self):
        (self.root / "docker-compose.yml").write_text("services: {}\n")
        result = self.init()
        self.assertIn("Docker files not generated", result.output)
        self.assertEqual(self.read("docker-compose.yml"), "services: {}\n")
        self.assertFalse((self.root / "compose.yaml").exists())

    def test_sync_needs_a_project(self):
        self.invoke("sync", "docker", "--features", "postgresql", code=2)

    def settings(self):
        return tomllib.loads(self.read(".minix/docker.toml"))

    def test_init_names_the_compose_project_after_the_app(self):
        self.init()
        self.assertEqual(self.settings()["name"], "demo")
        self.assertIn("\nname: demo\n", self.read("compose.yaml"))

    def test_app_names_become_compose_project_names(self):
        from minix.core.cli.commands.sync_docker import compose_project_name

        self.assertEqual(compose_project_name("osf-harness"), "osf-harness")
        self.assertEqual(compose_project_name("My App!"), "my-app")
        self.assertIsNone(compose_project_name("!!!"))

    def test_settings_from_an_older_minix_keep_their_behaviour(self):
        # Written before docker.toml had a name or said who installs the packages.
        (self.root / "config.py").write_text("")
        (self.root / ".minix").mkdir()
        (self.root / ".minix/docker.toml").write_text('features = ["postgresql"]\n\n[ports]\nAPP_PORT = 8000\n')

        self.invoke("sync", "docker")

        self.assertNotIn("\nname:", self.read("compose.yaml"))
        self.assertEqual(self.settings()["packages"], "minix")
        self.assertIn('pip install "minix[postgresql]~=0.3.0"', self.read(".minix/Dockerfile"))

    def test_the_name_is_set_kept_and_removed(self):
        (self.root / "config.py").write_text("")
        self.invoke("sync", "docker", "--features", "postgresql", "--name", "osf-harness")
        self.invoke("sync", "docker")
        self.assertIn("\nname: osf-harness\n", self.read("compose.yaml"))

        result = self.invoke("sync", "docker", "--name", "OSF Harness", code=1)
        self.assertIn("not a Compose project name", result.output)

        self.invoke("sync", "docker", "--name", "")
        self.assertNotIn("name", self.settings())
        self.assertNotIn("\nname:", self.read("compose.yaml"))

    def test_project_packages_install_everything_from_poetry_lock(self):
        (self.root / "config.py").write_text("")
        (self.root / "pyproject.toml").write_text("")
        (self.root / "poetry.lock").write_text("")

        self.invoke("sync", "docker", "--features", "postgresql,rag", "--packages", "project")

        base = self.read(".minix/Dockerfile")
        self.assertNotIn("pip install", base)
        self.assertIn("poppler-utils", base)  # the features' system packages stay in the base image
        dockerfile = self.read("Dockerfile")
        self.assertIn("COPY pyproject.toml poetry.lock ./", dockerfile)
        self.assertIn("poetry install --only main --no-root", dockerfile)
        self.assertNotIn("requirements.txt", dockerfile)
        # Recorded, so a later sync keeps it.
        self.invoke("sync", "docker")
        self.assertEqual(self.settings()["packages"], "project")
        self.assertNotIn("pip install", self.read(".minix/Dockerfile"))

    def test_project_packages_install_from_requirements_txt(self):
        (self.root / "config.py").write_text("")
        (self.root / "requirements.txt").write_text("minix[postgresql]\n")
        self.invoke("sync", "docker", "--features", "postgresql", "--packages", "project")
        dockerfile = self.read("Dockerfile")
        self.assertIn("pip install -r requirements.txt", dockerfile)
        self.assertNotIn("poetry", dockerfile)

    def test_project_packages_keep_an_existing_dockerfile(self):
        self.init()
        mine = self.read("Dockerfile")
        result = self.invoke("sync", "docker", "--packages", "project")
        self.assertEqual(self.read("Dockerfile"), mine)
        self.assertIn("kept Dockerfile", result.output)
        self.assertNotIn("pip install", self.read(".minix/Dockerfile"))

    def test_project_packages_need_something_to_install_from(self):
        (self.root / "config.py").write_text("")
        result = self.invoke("sync", "docker", "--features", "postgresql", "--packages", "project", code=1)
        self.assertIn("no poetry.lock or requirements.txt", result.output)
        self.assertFalse((self.root / ".minix").exists())

    def test_packages_are_checked(self):
        self.init()
        result = self.invoke("sync", "docker", "--packages", "pip", code=1)
        self.assertIn("Unknown packages", result.output)

    def test_the_app_migrates_before_it_starts_and_minio_is_maintained(self):
        self.init()
        compose = self.read("compose.yaml")
        self.assertIn("until minix db migrate; do", compose)
        self.assertIn("exec uvicorn entries.api:Api --host 0.0.0.0 --port 8000 --reload", compose)
        self.assertIn("image: cgr.dev/chainguard/minio:latest", compose)
        self.assertNotIn("image: minio/minio", compose)

    @unittest.skipUnless(os.environ.get("MINIX_TEST_DOCKER"), "set MINIX_TEST_DOCKER=1")
    def test_docker_compose_accepts_the_generated_files(self):
        self.init()
        # The developer renames nothing in compose.yaml, but adds and changes services in the override.
        (self.root / "compose.override.yaml").write_text(
            "services:\n  celery_beat:\n    command: celery -A entries.beat.Beat beat\n  web:\n    image: nginx\n"
        )
        for features in ("postgresql", "postgresql,rag", "mysql,postgresql,ai,clickhouse"):
            with self.subTest(features):
                self.invoke("sync", "docker", "--features", features)
                services = subprocess.run(
                    ["docker", "compose", "config", "--services"],
                    cwd=self.root, capture_output=True, text=True, env=_docker_env(),
                )
                self.assertEqual(services.returncode, 0, services.stderr)
                names = set(services.stdout.split())
                self.assertTrue({"app", "celery_worker", "celery_beat", "web"} <= names, names)
                # The base image is built for the app, never started.
                self.assertNotIn("minix-base", names)

        self.invoke("sync", "docker", "--packages", "project", "--name", "demo-stack")
        config = subprocess.run(
            ["docker", "compose", "config", "--format", "json"],
            cwd=self.root, capture_output=True, text=True, env=_docker_env(),
        )
        self.assertEqual(config.returncode, 0, config.stderr)
        self.assertEqual(json.loads(config.stdout)["name"], "demo-stack")


# setUp clears the environment; docker needs PATH and HOME back, and RAG's Qdrant needs a key.
_SAVED_ENV = {key: os.environ[key] for key in ("PATH", "HOME", "DOCKER_HOST") if key in os.environ}


def _docker_env():
    return {**_SAVED_ENV, "QDRANT_API_KEY": "test"}

if __name__ == "__main__":
    unittest.main()
