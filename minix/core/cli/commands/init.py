"""``minix init`` — scaffold a project in the current directory."""

from __future__ import annotations

import secrets
from pathlib import Path
from typing import Optional

import typer

from minix.core.cli.commands.init_prompts import (
    primary_sql_driver,
    prompt_sql_drivers,
    sql_driver_defaults,
)
from minix.core.cli.commands.init_scaffold import (
    DEFAULT_PORTS as _DEFAULT_PORTS,
    VALID_MINIX_EXTRAS,
    minix_pip_install_spec,
    render_template,
    resolve_minix_extras,
)
from minix.core.cli.commands import project_requirements
from minix.core.cli.commands.agent_guidance import ManagedBlockError
from minix.core.cli.commands.sync_agents import sync_project
from minix.core.cli.commands.sync_docker import GENERATED_FILES, OVERRIDE, DockerLayoutError
from minix.core.cli.commands.sync_docker import plan as docker_plan
from minix.core.migrations.scaffold import scaffold_connection

_TEMPLATE_DIR = Path(__file__).resolve().parents[2] / "conf" / "project_template"
_SETTINGS_MODULE_LINE = "MINIX_SETTINGS_MODULE=config"

_OPTIONAL_FILES = (
    ".env.example",
    ".gitignore",
    ".dockerignore",
    "entries/__init__.py",
    "entries/api.py",
    "entries/worker.py",
    "entries/beat.py",
)

_ENV_EXAMPLE_HEADER = (
    "# Copy to `.env` and adjust. Values fall back to defaults in config.py.\n\n"
)


def _port_option(name: str, default: int | None, help_text: str):
    return typer.Option(
        default,
        f"--{name.replace('_', '-').lower()}",
        min=1,
        max=65535,
        help=help_text,
    )


def _ensure_settings_module(env_path: Path) -> bool:
    """Append MINIX_SETTINGS_MODULE if missing. Returns True when modified."""
    text = env_path.read_text()
    if "MINIX_SETTINGS_MODULE=" in text:
        return False
    suffix = "" if text.endswith("\n") or not text else "\n"
    env_path.write_text(f"{text}{suffix}\n# Minix config module\n{_SETTINGS_MODULE_LINE}\n")
    return True


def _env_file_content(example_content: str) -> str:
    """``.env`` is the example without the copy-instruction header."""
    if example_content.startswith(_ENV_EXAMPLE_HEADER):
        return example_content[len(_ENV_EXAMPLE_HEADER) :]
    lines = example_content.splitlines(keepends=True)
    if lines and lines[0].lstrip().startswith("# Copy to"):
        rest = lines[1:]
        if rest and rest[0].strip() == "":
            rest = rest[1:]
        return "".join(rest)
    return example_content


def _write_if_missing(root: Path, relative: str, content: str, created: list[str]) -> None:
    dest = root / relative
    if dest.exists():
        typer.echo(f"kept existing {relative}")
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(content)
    created.append(relative)


def _ensure_minix_requirement(root: Path, extras: set[str], spec: str, created: list[str]) -> str | None:
    """Make the project's minix requirement ask for ``extras``; return what to tell the developer.

    The first of pyproject.toml and requirements.txt that requires minix gains the missing extras. Without
    one, requirements.txt gets ``spec``; a pyproject.toml without minix is not edited.
    """
    requirement = project_requirements.find(root)
    if requirement is not None:
        path = root / requirement.file
        text = path.read_text()
        updated = project_requirements.with_extras(
            text, requirement.file == "pyproject.toml", extras - requirement.extras
        )
        if updated == text:
            return None
        path.write_text(updated)
        created.append(requirement.file)
        if requirement.file == "pyproject.toml":
            return "Added minix extras in pyproject.toml; reinstall (e.g. poetry lock && poetry install)."
        return "Added minix extras in requirements.txt; reinstall: pip install -r requirements.txt"
    requirements = root / "requirements.txt"
    if (root / "pyproject.toml").exists() and not requirements.exists():
        return f'pyproject.toml does not require minix: add it (e.g. poetry add "{spec}"), then run minix sync docker.'
    text = requirements.read_text() if requirements.exists() else ""
    if text and not text.endswith("\n"):
        text += "\n"
    requirements.write_text(f"{text}{spec}\n")
    created.append("requirements.txt")
    return "Install the dependencies: pip install -r requirements.txt"


def _docker_files(root: Path) -> list[str]:
    """Generate compose.yaml and Dockerfile, plus compose.override.yaml as a starting point; never overwrite."""
    existing = [name for name in GENERATED_FILES if (root / name).exists()]
    if existing:
        typer.echo(
            f"kept existing {' and '.join(existing)}: `minix sync docker` replaces them with minix's "
            "(it shows the changes first)"
        )
        return []
    try:
        result = docker_plan(root)
    except DockerLayoutError as exc:
        typer.echo(f"Docker files not generated: {exc}")
        return []
    written = [relative for relative, status in result.apply() if status != "unchanged"]
    if not (root / OVERRIDE).exists():
        (root / OVERRIDE).write_text((_TEMPLATE_DIR / OVERRIDE).read_text())
        written.append(OVERRIDE)
    return written


def _sql_features(drivers: list[str]) -> set[str]:
    """Template feature flags for selected SQL engines (+ secondary connection)."""
    features = set(drivers)
    primary = primary_sql_driver(drivers)
    for driver in drivers:
        if driver != primary:
            features.add(f"{driver}_secondary")
    return features


def init(
    app_name: str = typer.Argument(
        ...,
        help="Application name written to APP_NAME in config and .env.",
    ),
    app_port: int = _port_option(
        "APP_PORT",
        _DEFAULT_PORTS["APP_PORT"],
        "Host/container port for the API (Dockerfile EXPOSE, compose app service).",
    ),
    db_driver: Optional[str] = typer.Option(
        None,
        "--db-driver",
        help=(
            "SQL database(s), comma-separated: postgresql (recommended) and/or mysql. "
            "Prompted interactively if omitted."
        ),
    ),
    db_port: Optional[int] = _port_option(
        "DB_PORT",
        None,
        "Host port for the primary SQL database "
        "(default: 5432 for PostgreSQL, 3306 for MySQL).",
    ),
    redis_port: int = _port_option(
        "REDIS_PORT",
        _DEFAULT_PORTS["REDIS_PORT"],
        "Host port mapped to Redis (container stays on 6379).",
    ),
    qdrant_port: int = _port_option(
        "QDRANT_PORT",
        _DEFAULT_PORTS["QDRANT_PORT"],
        "Host port mapped to Qdrant HTTP (container stays on 6333).",
    ),
    qdrant_grpc_port: int = _port_option(
        "QDRANT_GRPC_PORT",
        _DEFAULT_PORTS["QDRANT_GRPC_PORT"],
        "Host port mapped to Qdrant gRPC (container stays on 6334).",
    ),
    object_storage_port: int = _port_option(
        "OBJECT_STORAGE_PORT",
        _DEFAULT_PORTS["OBJECT_STORAGE_PORT"],
        "Host port mapped to MinIO API (container stays on 9000).",
    ),
    object_storage_console_port: int = _port_option(
        "OBJECT_STORAGE_CONSOLE_PORT",
        _DEFAULT_PORTS["OBJECT_STORAGE_CONSOLE_PORT"],
        "Host port mapped to MinIO console (container stays on 9001).",
    ),
    extras: str | None = typer.Option(
        None,
        "--extras",
        help=(
            "Comma-separated Minix PyPI extras for Docker and compose "
            "(postgresql, pgvector, mysql, vdb, clickhouse, ai, rag). "
            "SQL extras are also set from --db-driver / the SQL prompt. "
            "Default for non-SQL extras: infer from this environment."
        ),
    ),
    no_extras: bool = typer.Option(
        False,
        "--no-extras",
        help="Skip auto-detected non-SQL extras (SQL extras from --db-driver still apply).",
    ),
    rag: bool = typer.Option(
        False,
        "--rag",
        help="Enable the built-in RAG module, Qdrant, and PDF support (requires PostgreSQL).",
    ),
):
    """
    Scaffold a Minix project in the current directory.

    Usage::

        minix init APP_NAME

    Asks which SQL database(s) to use (PostgreSQL recommended/default; multi-select
    allowed), then creates ``config.py``, ``.env``, Docker files, and ``entries/``.
    Only the selected SQL driver extras are installed in Docker
    (``minix[postgresql]``, ``minix[mysql]``, or both).
    """
    root = Path.cwd()
    if (root / "config.py").exists() or (root / "settings.py").exists():
        typer.echo("config.py or settings.py already exists", err=True)
        raise typer.Exit(code=1)

    # Fail on unreadable agent guidance files before writing anything.
    try:
        sync_project(root, check=True)
    except ManagedBlockError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=2) from exc

    try:
        minix_extras = resolve_minix_extras(no_extras=no_extras, extras_option=extras)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc

    # SQL engines come from the prompt / --db-driver, not from ambient installs.
    minix_extras -= {"postgresql", "mysql"}

    drivers = prompt_sql_drivers(explicit=db_driver)
    if rag or "rag" in minix_extras:
        if "postgresql" not in drivers:
            typer.echo("RAG requires PostgreSQL as the default database; use --db-driver postgresql.", err=True)
            raise typer.Exit(code=1)
        minix_extras.update({"rag", "vdb"})
    primary = primary_sql_driver(drivers)
    primary_meta = sql_driver_defaults(primary)
    resolved_db_port = int(db_port if db_port is not None else primary_meta["port"])

    sql_features = _sql_features(drivers)
    features = set(minix_extras) | sql_features

    ports = {
        "APP_PORT": app_port,
        "DB_PORT": resolved_db_port,
        "REDIS_PORT": redis_port,
        "QDRANT_PORT": qdrant_port,
        "QDRANT_GRPC_PORT": qdrant_grpc_port,
        "OBJECT_STORAGE_PORT": object_storage_port,
        "OBJECT_STORAGE_CONSOLE_PORT": object_storage_console_port,
        "MLFLOW_PORT": _DEFAULT_PORTS["MLFLOW_PORT"],
    }

    placeholders = {
        "DB_DRIVER": primary,
        "DB_USER": str(primary_meta["user"]),
        "DB_SERVICE": str(primary_meta["service"]),
        "POSTGRES_PORT": str(
            resolved_db_port if primary == "postgresql" else sql_driver_defaults("postgresql")["port"]
        ),
        "POSTGRES_USER": "minix",
        "MYSQL_PORT": str(
            resolved_db_port if primary == "mysql" else sql_driver_defaults("mysql")["port"]
        ),
        "MYSQL_USER": "minix",
    }

    render_kw = dict(
        app_name=app_name,
        ports=ports,
        features=features,
        placeholders=placeholders,
        pip_spec=minix_pip_install_spec(features),
    )

    config = render_template((_TEMPLATE_DIR / "config.py").read_text(), **render_kw)
    env_example = render_template((_TEMPLATE_DIR / ".env.example").read_text(), **render_kw)
    env = _env_file_content(env_example)
    # The committed example keeps a placeholder; the local .env gets a real key.
    env = env.replace("QDRANT_API_KEY=change-me\n", f"QDRANT_API_KEY={secrets.token_hex(24)}\n")

    (root / "config.py").write_text(config)
    created = ["config.py"]

    env_path = root / ".env"
    if env_path.exists():
        if _ensure_settings_module(env_path):
            typer.echo("kept existing .env (added MINIX_SETTINGS_MODULE)")
        else:
            typer.echo("kept existing .env")
    else:
        env_path.write_text(env)
        created.append(".env")

    for relative in _OPTIONAL_FILES:
        content = render_template(
            (_TEMPLATE_DIR / relative).read_text(),
            **render_kw,
        )
        _write_if_missing(root, relative, content, created)

    # The minix requirement is the project's one list of minix features: it gets init's, and the
    # Docker files are generated from it.
    requirement_note = _ensure_minix_requirement(
        root, {feature for feature in features if feature in VALID_MINIX_EXTRAS}, render_kw["pip_spec"], created
    )
    created.extend(_docker_files(root))

    # Agent guidance keeps project text outside its managed block (see `minix sync agents`).
    created.extend(rel for rel, status in sync_project(root) if status != "unchanged")

    # The secondary engine's connection is named after its driver (see config.py).
    for connection in ["default", *(d for d in drivers if d != primary)]:
        if scaffold_connection(root, connection):
            created.append(f"migrations/{connection}/")

    port_summary = ", ".join(f"{k}={v}" for k, v in ports.items())
    extras_label = render_kw["pip_spec"]
    db_label = "+".join(drivers)
    typer.echo(
        f"Initialized (APP_NAME={app_name}; db={db_label}; primary={primary}; "
        f"pip={extras_label}; {port_summary}); wrote: {', '.join(created)}"
    )
    if requirement_note:
        typer.echo(requirement_note)
    if "rag" in features:
        typer.echo("Set your model provider API key in .env.")
    typer.echo('Create the SQL tables: minix db makemigrations -m "initial" && minix db migrate')
