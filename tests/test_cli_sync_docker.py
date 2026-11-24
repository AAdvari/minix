"""`minix sync docker`: minix generates compose.yaml and Dockerfile from what the project already declares,
asks before overwriting them, and never writes compose.override.yaml after `minix init`.

Set MINIX_TEST_DOCKER=1 to also check the generated files with `docker compose config`.
"""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dotenv import dotenv_values
from typer.testing import CliRunner

from minix.core.cli.cli import app
from minix.core.cli.commands.sync_docker import GENERATED_MARK, compose_project_name

POETRY_PROJECT = '[project]\nname = "demo"\ndependencies = [\n    "minix[{extras}] (>=0.3.9,<0.4.0)",\n]\n'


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

    def invoke(self, *args, code=0, input=None):
        result = self.runner.invoke(app, list(args), input=input)
        self.assertEqual(result.exit_code, code, result.output + repr(result.exception))
        return result

    def init(self, *args):
        return self.invoke("init", "demo", "--no-extras", "--db-driver", "postgresql", *args)

    def project(self, requirements="minix[postgresql]~=0.3.9\n", app_name="demo"):
        """A project made by hand: config.py and a requirements.txt."""
        (self.root / "config.py").write_text(f'class Settings:\n    app_name: str = "{app_name}"\n')
        (self.root / "requirements.txt").write_text(requirements)

    def read(self, name):
        return (self.root / name).read_text()

    def write(self, name, text):
        (self.root / name).parent.mkdir(parents=True, exist_ok=True)
        (self.root / name).write_text(text)

    def snapshot(self):
        return {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    # --- what minix generates, and from what

    def test_init_writes_minix_files_and_a_starting_override(self):
        self.init()
        for name in ("compose.yaml", "Dockerfile"):
            self.assertTrue(self.read(name).startswith(GENERATED_MARK), name)
        self.assertFalse(self.read("compose.override.yaml").startswith(GENERATED_MARK))
        self.assertFalse((self.root / ".minix").exists())
        # The requirement is the one list of minix features; the image installs it.
        self.assertEqual(self.read("requirements.txt"), "minix[postgresql]~=0.3.0\n")
        self.assertIn("pip install -r requirements.txt", self.read("Dockerfile"))
        compose = self.read("compose.yaml")
        self.assertIn("\nname: demo\n", compose)
        self.assertIn("  build: .\n", compose)
        self.assertNotIn("minix-base", compose)

    def test_the_services_come_from_the_minix_extras(self):
        self.project("minix[postgresql,ai]~=0.3.9\nrequests\n")
        self.invoke("sync", "docker")
        self.assertIn("  mlflow:", self.read("compose.yaml"))
        self.assertNotIn("  qdrant:", self.read("compose.yaml"))
        self.assertIn("libpq-dev", self.read("Dockerfile"))

        self.write("requirements.txt", "minix[postgresql,ai,rag]~=0.3.9\nrequests\n")
        self.invoke("sync", "docker", "--yes")
        self.assertIn("  qdrant:", self.read("compose.yaml"))  # RAG keeps its vectors in Qdrant
        self.assertIn("poppler-utils", self.read("Dockerfile"))

    def test_poetry_projects_install_from_poetry_lock(self):
        self.project()
        (self.root / "requirements.txt").unlink()
        self.write("pyproject.toml", POETRY_PROJECT.format(extras="postgresql,rag"))
        self.write("poetry.lock", "")
        self.invoke("sync", "docker")
        dockerfile = self.read("Dockerfile")
        self.assertIn("COPY pyproject.toml poetry.lock ./", dockerfile)
        self.assertIn("poetry install --only main --no-root", dockerfile)
        self.assertNotIn("requirements.txt", dockerfile)
        self.assertIn("from the minix extras in pyproject.toml", self.read("compose.yaml"))
        self.assertIn("  qdrant:", self.read("compose.yaml"))

    def test_poetry_tables_count_too(self):
        self.project()
        (self.root / "requirements.txt").unlink()
        self.write("pyproject.toml", '[tool.poetry.dependencies]\nminix = { version = "^0.3", extras = ["mysql"] }\n')
        self.write("poetry.lock", "")
        self.invoke("sync", "docker")
        self.assertIn("  mysql:", self.read("compose.yaml"))
        self.assertIn("DB_HOST: mysql", self.read("compose.yaml"))

    def test_a_second_sql_engine_gets_its_own_connection_host(self):
        self.project("minix[mysql,postgresql]\n")
        self.invoke("sync", "docker")
        compose = self.read("compose.yaml")
        self.assertIn("DB_HOST: postgres", compose)
        self.assertIn("MYSQL_DB_HOST: mysql", compose)

    def test_the_compose_project_is_named_after_the_app(self):
        self.project(app_name="My App!")
        self.invoke("sync", "docker")
        self.assertIn("\nname: my-app\n", self.read("compose.yaml"))
        self.assertEqual(compose_project_name("osf-harness"), "osf-harness")
        self.assertIsNone(compose_project_name("!!!"))

    def test_ports_come_from_env(self):
        self.init("--app-port", "8001")
        self.assertEqual(dotenv_values(self.root / ".env")["APP_PORT"], "8001")
        # The generated files don't depend on the ports: Compose reads them from .env.
        self.assertIn('"${APP_PORT:-8000}:8000"', self.read("compose.yaml"))

    def test_the_app_migrates_before_it_starts_and_minio_is_maintained(self):
        self.init()
        compose = self.read("compose.yaml")
        self.assertIn("until minix db migrate; do", compose)
        self.assertIn("exec uvicorn entries.api:Api --host 0.0.0.0 --port 8000 --reload", compose)
        self.assertIn("image: cgr.dev/chainguard/minio:latest", compose)
        self.assertNotIn("image: minio/minio", compose)

    # --- when there is nothing to generate from

    def test_a_project_without_a_minix_requirement_is_told_how_to_add_one(self):
        self.project()
        (self.root / "requirements.txt").unlink()
        result = self.invoke("sync", "docker", code=1)
        self.assertIn("No minix requirement", result.output)
        self.assertFalse((self.root / "compose.yaml").exists())

    def test_the_extras_need_a_sql_database(self):
        for requirement, message in (
            ("minix[rag]\n", "SQL database"),
            ("minix[mysql,rag]\n", "RAG requires PostgreSQL"),
        ):
            with self.subTest(requirement):
                self.project(requirement)
                result = self.invoke("sync", "docker", code=1)
                self.assertIn(message, result.output)
                self.assertFalse((self.root / "compose.yaml").exists())
        # Extras that don't change the stack are left out.
        self.project("minix[postgresql,future]\n")
        self.invoke("sync", "docker")

    def test_pyproject_needs_a_lock_to_install_from(self):
        self.project()
        (self.root / "requirements.txt").unlink()
        self.write("pyproject.toml", POETRY_PROJECT.format(extras="postgresql"))
        result = self.invoke("sync", "docker", code=1)
        self.assertIn("poetry lock", result.output)
        self.assertFalse((self.root / "Dockerfile").exists())

    def test_sync_needs_a_project(self):
        self.invoke("sync", "docker", code=2)

    # --- overwriting: warn, show, ask

    def test_overwriting_shows_the_changes_and_asks(self):
        self.init()
        generated = self.read("compose.yaml")
        self.write("compose.yaml", generated.replace("redis:latest", "redis:7"))
        edited = self.snapshot()

        for answer in ("n\n", None):  # declined, or no answer at all (no terminal)
            with self.subTest(answer=answer):
                result = self.invoke("sync", "docker", code=1, input=answer)
                self.assertIn("changes made in them by hand are lost", result.output)
                self.assertIn("-    image: redis:7", result.output)
                self.assertIn("+    image: redis:latest", result.output)
                self.assertIn("Nothing was changed.", result.output)
                self.assertEqual(self.snapshot(), edited)

        self.invoke("sync", "docker", input="y\n")
        self.assertEqual(self.read("compose.yaml"), generated)

    def test_yes_overwrites_without_asking_but_still_shows_the_changes(self):
        self.init()
        self.write("Dockerfile", self.read("Dockerfile") + "RUN echo mine\n")
        result = self.invoke("sync", "docker", "--yes")
        self.assertNotIn("Overwrite?", result.output)
        self.assertIn("-RUN echo mine", result.output)
        self.assertNotIn("echo mine", self.read("Dockerfile"))

    def test_nothing_to_overwrite_needs_no_answer(self):
        self.init()
        result = self.invoke("sync", "docker")
        self.assertNotIn("Overwrite?", result.output)
        self.assertIn("unchanged compose.yaml", result.output)

    def test_check_reports_stale_files_and_writes_nothing(self):
        self.init()
        self.write("compose.yaml", self.read("compose.yaml").replace("redis:latest", "redis:7"))
        edited = self.snapshot()
        result = self.invoke("sync", "docker", "--check", code=1)
        self.assertIn("updated compose.yaml", result.output)
        self.assertNotIn("Overwrite?", result.output)
        self.assertEqual(self.snapshot(), edited)
        self.invoke("sync", "docker", "--yes")
        self.invoke("sync", "docker", "--check")

    def test_a_compose_file_minix_did_not_write_is_replaced_only_after_a_warning(self):
        self.init()
        self.write("compose.yaml", "services: {}\n")
        result = self.invoke("sync", "docker", code=1, input="n\n")
        self.assertIn("compose.yaml was not generated by minix", result.output)
        self.assertEqual(self.read("compose.yaml"), "services: {}\n")

    def test_a_new_compose_project_name_is_warned_about(self):
        self.init()
        self.write("config.py", self.read("config.py").replace('app_name: str = "demo"', 'app_name: str = "other"'))
        result = self.invoke("sync", "docker", code=1, input="n\n")
        self.assertIn("changes from demo to other", result.output)
        self.assertIn("new, empty volumes", result.output)

    # --- the developer's file

    def test_the_override_is_never_written(self):
        self.init()
        self.write("compose.override.yaml", "services:\n  web:\n    image: nginx\n")
        mine = self.read("compose.override.yaml")
        self.write("requirements.txt", "minix[postgresql,ai]~=0.3.0\n")
        self.invoke("sync", "docker", "--yes")
        self.invoke("add", "rag", "--yes")
        self.assertEqual(self.read("compose.override.yaml"), mine)

    def test_a_deleted_override_stays_deleted(self):
        # Compose treats the override as optional; only a new project gets one, as a starting point.
        self.init()
        (self.root / "compose.override.yaml").unlink()
        result = self.invoke("sync", "docker", "--check")
        self.assertNotIn("compose.override.yaml", result.output)
        self.write("requirements.txt", "minix[postgresql,ai]~=0.3.0\n")
        self.invoke("sync", "docker", "--yes")
        self.invoke("add", "rag", "--yes")
        self.assertFalse((self.root / "compose.override.yaml").exists())

    def test_a_missing_dockerfile_is_created_again_without_asking(self):
        self.init()
        (self.root / "Dockerfile").unlink()
        result = self.invoke("sync", "docker")
        self.assertIn("created Dockerfile", result.output)
        self.assertTrue(self.read("Dockerfile").startswith(GENERATED_MARK))

    # --- init

    def test_init_never_overwrites_docker_files(self):
        self.write("Dockerfile", "FROM python:3.12\n")
        result = self.init()
        self.assertEqual(self.read("Dockerfile"), "FROM python:3.12\n")
        self.assertFalse((self.root / "compose.yaml").exists())
        self.assertIn("minix sync docker", result.output)

    def test_init_adds_its_extras_to_an_existing_requirement(self):
        self.write("requirements.txt", "minix~=0.3.1\nrequests\n")
        self.init("--rag")
        self.assertEqual(self.read("requirements.txt"), "minix[postgresql,rag,vdb]~=0.3.1\nrequests\n")
        self.assertIn("  qdrant:", self.read("compose.yaml"))

    def test_init_leaves_a_pyproject_without_minix_alone(self):
        self.write("pyproject.toml", '[project]\nname = "demo"\ndependencies = []\n')
        result = self.init()
        self.assertEqual(self.read("pyproject.toml"), '[project]\nname = "demo"\ndependencies = []\n')
        self.assertIn("pyproject.toml does not require minix", result.output)
        self.assertFalse((self.root / "compose.yaml").exists())

    def test_init_next_to_an_old_compose_file_keeps_it(self):
        self.write("docker-compose.yml", "services: {}\n")
        result = self.init()
        self.assertIn("Docker files not generated", result.output)
        self.assertEqual(self.read("docker-compose.yml"), "services: {}\n")
        self.assertFalse((self.root / "compose.yaml").exists())

    # --- older layouts

    def test_the_minix_folder_layout_moves_after_confirmation(self):
        # A project from minix 0.3.8 / 0.3.9: a base image and its settings in .minix/, a Dockerfile of its own.
        self.project()
        self.write(".minix/docker.toml", 'features = ["postgresql"]\npackages = "minix"\n\n[ports]\nAPP_PORT = 8000\n')
        self.write(".minix/Dockerfile", f"{GENERATED_MARK} from .minix/docker.toml.\nFROM python:3.12-slim\n")
        self.write("compose.yaml", f"{GENERATED_MARK} from .minix/docker.toml.\nname: demo\nservices:\n  minix-base:\n    build: .minix\n")
        self.write("Dockerfile", "FROM minix-base\nCOPY . .\n")
        self.write("compose.override.yaml", 'services:\n  minix-base:\n    build:\n      args:\n        PYTHON_VERSION: "3.13"\n')
        before = self.snapshot()

        result = self.invoke("sync", "docker", code=1, input="n\n")
        self.assertIn("Dockerfile was not generated by minix", result.output)
        self.assertIn("configures minix-base, which no longer exists", result.output)
        self.assertIn(".minix/ is no longer used", result.output)
        self.assertIn("remove .minix/docker.toml", result.output)
        self.assertEqual(self.snapshot(), before)

        result = self.invoke("sync", "docker", input="y\n")
        self.assertIn("removed .minix/Dockerfile", result.output)
        self.assertFalse((self.root / ".minix").exists())
        self.assertTrue(self.read("Dockerfile").startswith(GENERATED_MARK))
        self.assertNotIn("minix-base", self.read("compose.yaml"))

    def test_old_layout_is_refused_with_the_steps_to_move(self):
        self.init()
        self.write("docker-compose.yml", "services: {}\n")
        before = self.snapshot()
        result = self.invoke("sync", "docker", "--yes", code=1)
        self.assertIn("old Docker layout", result.output)
        self.assertIn("compose.override.yaml", result.output)
        self.assertEqual(self.snapshot(), before)

    @unittest.skipUnless(os.environ.get("MINIX_TEST_DOCKER"), "set MINIX_TEST_DOCKER=1")
    def test_docker_compose_accepts_the_generated_files(self):
        self.init()
        # The developer changes and adds services in the override.
        self.write(
            "compose.override.yaml",
            "services:\n  celery_beat:\n    command: celery -A entries.beat.Beat beat\n  web:\n    image: nginx\n",
        )
        for extras in ("postgresql", "postgresql,rag", "mysql,postgresql,ai,clickhouse"):
            with self.subTest(extras):
                self.write("requirements.txt", f"minix[{extras}]~=0.3.0\n")
                self.invoke("sync", "docker", "--yes")
                config = subprocess.run(
                    ["docker", "compose", "config", "--format", "json"],
                    cwd=self.root, capture_output=True, text=True, env=_docker_env(),
                )
                self.assertEqual(config.returncode, 0, config.stderr)
                project = json.loads(config.stdout)
                self.assertEqual(project["name"], "demo")
                self.assertTrue({"app", "celery_worker", "celery_beat", "web"} <= set(project["services"]))


# setUp clears the environment; docker needs PATH and HOME back, and RAG's Qdrant needs a key.
_SAVED_ENV = {key: os.environ[key] for key in ("PATH", "HOME", "DOCKER_HOST") if key in os.environ}


def _docker_env():
    return {**_SAVED_ENV, "QDRANT_API_KEY": "test"}


if __name__ == "__main__":
    unittest.main()
