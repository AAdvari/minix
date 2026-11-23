"""Enable the built-in RAG module in an existing Minix project."""

from __future__ import annotations

import ast
import os
import re
import secrets
import tomllib
from pathlib import Path

import typer
from dotenv import dotenv_values

from minix.core.cli.commands.sync_docker import COMPOSE, FEATURES_FILE, LEGACY_FILES, DockerLayoutError
from minix.core.cli.commands.sync_docker import plan as plan_docker
from minix.core.migrations.scaffold import initialized_connections

_API_KEY = "minix.core.modules.api_key.ApiKeyModule"
_RAG = "minix.core.modules.rag.RagModule"
_TEMPLATES = Path(__file__).resolve().parents[2] / "conf" / "project_template"


def _setting(tree: ast.Module, name: str) -> ast.expr | None:
    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id.lower() == name:
                return node.value
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id.lower() == name for t in node.targets):
                return node.value
    return None


def _default(value: ast.expr | None) -> ast.expr | None:
    """Unwrap a settings Field without importing or executing project code."""
    if isinstance(value, ast.Call):
        for kw in value.keywords:
            if kw.arg == "default_factory" and isinstance(kw.value, ast.Lambda):
                return kw.value.body
            if kw.arg == "default":
                return kw.value
    return value


def _dict_value(value: ast.expr | None, key: str) -> ast.expr | None:
    if isinstance(value, ast.Dict):
        for k, v in zip(value.keys, value.values):
            if isinstance(k, ast.Constant) and k.value == key:
                return v
    return None


def _postgresql_default(tree: ast.Module, env: dict) -> bool:
    database = _dict_value(_default(_setting(tree, "databases")), "default")
    value = _dict_value(database, "driver")
    driver = None
    if isinstance(value, ast.Call) and value.args:
        # Respect the actual environment key used by the connection.
        key = value.args[0]
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            driver = os.environ.get(key.value) or env.get(key.value)
        value = value.args[1] if len(value.args) >= 2 else None
    if driver is None and isinstance(value, ast.Constant):
        driver = value.value
    return isinstance(driver, str) and driver.lower() in {"postgresql", "postgres", "pgsql"}


def _register_modules(source: str, tree: ast.Module, paths: tuple[str, ...] = (_API_KEY, _RAG)) -> str:
    value = _default(_setting(tree, "installed_modules"))
    if not isinstance(value, ast.List) or not all(
        isinstance(item, ast.Constant) and isinstance(item.value, str) for item in value.elts
    ):
        raise ValueError("installed_modules must be a literal list or Field(default_factory=lambda: [...]).")
    existing = {item.value for item in value.elts}
    missing = [path for path in paths if path not in existing]
    if not missing:
        return source

    # AST columns are UTF-8 byte offsets. Insert into the existing list while
    # preserving comments, formatting, and all unrelated project settings.
    data = source.encode("utf-8")
    lines = data.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    close = offsets[value.end_lineno - 1] + value.end_col_offset - 1
    close_line = lines[value.end_lineno - 1]
    indent = close_line[:len(close_line) - len(close_line.lstrip())].decode("utf-8")
    entries = "".join(f'{indent}    "{path}",\n' for path in missing)
    if close_line[:value.end_col_offset - 1].strip():
        # `]` shares a line with an item: break before it and re-indent it.
        edits = [(close, ("\n" + entries + indent).encode("utf-8"))]
    else:
        # `]` sits on its own line: insert whole lines above it.
        edits = [(offsets[value.end_lineno - 1], entries.encode("utf-8"))]
    if value.elts:
        last = value.elts[-1]
        end = offsets[last.end_lineno - 1] + last.end_col_offset
        # Ignore comments when looking for an existing trailing comma.
        tail = re.sub(rb"#[^\n]*", b"", data[end:close]).strip()
        if not tail.startswith(b","):
            edits.append((end, b","))
    for pos, addition in sorted(edits, reverse=True):
        data = data[:pos] + addition + data[pos:]
    result = data.decode("utf-8")
    ast.parse(result)
    return result


def _env_content(source: str, defaults: str) -> str:
    from io import StringIO

    existing = dotenv_values(stream=StringIO(source), interpolate=False)
    additions = []
    for line in defaults.splitlines():
        if not line or line.startswith("#") or line.split("=", 1)[0] not in existing:
            additions.append(line)
    if not any(line and not line.startswith("#") for line in additions):
        return source
    return source.rstrip("\n") + "\n\n" + "\n".join(additions).strip() + "\n"


def _with_rag_extra(match: re.Match) -> str:
    extras = {e.strip() for e in (match.group("extras") or "").split(",") if e.strip()}
    return f'{match.group("pre")}minix[{",".join(sorted(extras | {"rag"}))}]'


def _requirement_content(source: str, pyproject: bool) -> str:
    """Add the `rag` extra to the minix requirement, keeping its version constraint."""
    quote = "[\"']" if pyproject else ""
    pattern = rf"^(?P<pre>[ \t]*{quote})minix(?:\[(?P<extras>[^\]]*)\])?(?=[\s(<>=!~;,\"']|$)"
    result = re.sub(pattern, _with_rag_extra, source, flags=re.MULTILINE)
    if pyproject:
        # Poetry tables: `minix = "^0.3"` or `minix = { version = "^0.3", extras = [...] }`.
        result = re.sub(
            r'^(?P<key>[ \t]*minix[ \t]*=[ \t]*)(?P<spec>"[^"\n]*")[ \t]*$',
            r'\g<key>{ version = \g<spec>, extras = ["rag"] }',
            result,
            flags=re.MULTILINE,
        )
        table = re.search(r'^[ \t]*minix[ \t]*=[ \t]*\{[^\n]*\}', result, re.MULTILINE)
        if table and '"rag"' not in table.group(0) and "'rag'" not in table.group(0):
            line = table.group(0)
            if re.search(r"\bextras\s*=\s*\[", line):
                line = re.sub(r"(\bextras\s*=\s*\[)\s*", r'\1"rag", ', line).replace('"rag", ]', '"rag"]')
            else:
                line = re.sub(r"\s*\}$", ', extras = ["rag"] }', line)
            result = result[:table.start()] + line + result[table.end():]
        tomllib.loads(result)
    return result


def rag():
    """Enable RAG in the current project; retain existing settings and secrets.

    Requires PostgreSQL as the default database. Adds module registration,
    missing environment settings and the `rag` extra on the minix dependency,
    and regenerates the Docker files minix owns (compose.yaml, .minix/) with
    Qdrant and Poppler. The project's own Dockerfile and compose.override.yaml
    are never edited.
    """
    root = Path.cwd()
    config_path = root / "config.py"
    if not config_path.is_file():
        typer.echo("No config.py found. Run this command in a Minix project, or use minix init APP_NAME --rag.", err=True)
        raise typer.Exit(code=1)

    docker_files: dict[Path, str] = {}
    docker_note = None
    requirement_files = []
    has_rag_extra = False
    try:
        source = config_path.read_text()
        tree = ast.parse(source)
        env = dotenv_values(root / ".env")
        if not _postgresql_default(tree, env):
            raise ValueError(
                "RAG requires PostgreSQL as the default database. Configure databases['default'] "
                "and its environment overrides before running minix add rag."
            )
        changes = {config_path: _register_modules(source, tree)}
        template = (_TEMPLATES / ".env.example").read_text()
        defaults = template.split("# __BEGIN_RAG__\n", 1)[1].split("# __END_RAG__", 1)[0]
        defaults += "QDRANT_URL=http://localhost:${QDRANT_PORT:-6333}\n"
        defaults += "QDRANT_PORT=6333\nQDRANT_GRPC_PORT=6334\n"
        for name in (".env", ".env.example"):
            path = root / name
            # The real key goes only into .env; the committed example gets a placeholder.
            key = secrets.token_hex(24) if name == ".env" else "change-me"
            changes[path] = _env_content(
                path.read_text() if path.exists() else "",
                defaults + f"QDRANT_API_KEY={key}\n",
            )

        for name in ("pyproject.toml", "requirements.txt"):
            path = root / name
            if path.exists():
                text = path.read_text()
                updated = _requirement_content(text, name == "pyproject.toml")
                if updated != text:
                    changes[path] = updated
                    requirement_files.append(name)
                elif re.search(r"minix\[[^\]]*\brag\b", text):
                    has_rag_extra = True

        if any((root / name).exists() for name in (FEATURES_FILE, COMPOSE, *LEGACY_FILES)):
            try:
                docker_files = plan_docker(root, add={"rag"})
            except DockerLayoutError as exc:
                # Minix never edits the project's own Docker files; the rest of RAG is still enabled.
                docker_note = str(exc)
        changes.update(docker_files)
    except (ValueError, SyntaxError, tomllib.TOMLDecodeError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc

    written = []
    for path, content in changes.items():
        if not path.exists() or path.read_text() != content:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
            written.append(path.relative_to(root).as_posix())
    typer.echo("Enabled RAG; wrote: " + ", ".join(written) if written else "RAG is already enabled.")
    if requirement_files:
        typer.echo(f"Added the rag extra in {', '.join(requirement_files)}; reinstall (e.g. poetry lock && poetry install).")
    elif not has_rag_extra:
        typer.echo('Install local dependencies: pip install "minix[rag]"')
    typer.echo("Set your model provider API key in .env.")
    if initialized_connections(root):
        typer.echo('Create the RAG SQL tables: minix db makemigrations -m "add rag" && minix db migrate')
    else:
        typer.echo('Create the RAG SQL tables: minix db init && minix db makemigrations -m "add rag" && minix db migrate')
    if docker_files:
        typer.echo("Start services: docker compose up --build")
    elif docker_note:
        typer.echo(f"Docker files were not updated. {docker_note}")
    else:
        typer.echo("Run PostgreSQL and Qdrant; PDF ingestion also requires the poppler system package.")
