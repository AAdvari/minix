"""Enable the built-in auth module in an existing Minix project."""

from __future__ import annotations

import ast
import secrets
from pathlib import Path

import typer

from minix.core.cli.commands.add_rag import _env_content, _register_modules
from minix.core.migrations.scaffold import initialized_connections

_USERS_MODULE = "src.modules.users.UsersModule"
_USERS_DIR = Path("src/modules/users")

_FILES = {
    "__init__.py": (
        "from src.modules.users.entities import User\n"
        "from src.modules.users.module import UsersModule\n"
    ),
    "entities/__init__.py": (
        "from src.modules.users.entities.user_entity import User\n"
        "\n"
        '__all__ = ["User"]\n'
    ),
    "entities/user_entity.py": (
        "from minix.core.modules.auth import BaseUser, EmailPasswordLogin\n"
        "\n"
        "\n"
        "class User(BaseUser, EmailPasswordLogin):\n"
        '    """This project\'s user. Add your own fields here (a name, for example);\n'
        '    list them in token_claims = ("name",) to put them in the access token,\n'
        '    and in register_fields = ("name",) to accept them at registration."""\n'
        "\n"
        "    pass\n"
    ),
    "module.py": (
        "from minix.core.modules.auth import auth_module\n"
        "\n"
        "from src.modules.users.entities import User\n"
        "\n"
        "UsersModule = auth_module(user=User)\n"
    ),
}


def auth():
    """Enable email + password login: write the project's User, register its module, set SECRET_KEY.

    Keeps an existing users module and existing settings and secrets.
    """
    root = Path.cwd()
    config_path = root / "config.py"
    if not config_path.is_file():
        typer.echo("No config.py found. Run this command in a Minix project.", err=True)
        raise typer.Exit(code=1)

    users = root / _USERS_DIR
    module_path = users / "module.py"
    try:
        changes = {}
        if module_path.exists():
            # Already written by this command; the project may have changed it since.
            if "auth_module(" not in module_path.read_text():
                raise ValueError(f"{_USERS_DIR} already exists and is not the auth users module; move it first.")
        elif users.exists():
            raise ValueError(f"{_USERS_DIR} already exists and is not the auth users module; move it first.")
        else:
            changes.update({users / name: content for name, content in _FILES.items()})

        source = config_path.read_text()
        changes[config_path] = _register_modules(source, ast.parse(source), (_USERS_MODULE,))
        defaults = "AUTH_ACCESS_TOKEN_TTL=900\nAUTH_REFRESH_TOKEN_TTL=2592000\n"
        for name in (".env", ".env.example"):
            path = root / name
            # The real key goes only into .env; the committed example gets a placeholder.
            key = secrets.token_urlsafe(48) if name == ".env" else "change-me"
            changes[path] = _env_content(path.read_text() if path.exists() else "", f"SECRET_KEY={key}\n" + defaults)
    except (ValueError, SyntaxError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc

    written = []
    for path, content in changes.items():
        if not path.exists() or path.read_text() != content:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
            written.append(str(path.relative_to(root)))
    if not written:
        typer.echo("Auth is already enabled.")
        return
    typer.echo("Enabled auth; wrote: " + ", ".join(written))
    typer.echo(f"Add your own user fields in {_USERS_DIR}/entities/user_entity.py.")
    if initialized_connections(root):
        typer.echo('Create the auth tables: minix db makemigrations -m "add auth" && minix db migrate')
    else:
        typer.echo('Create the auth tables: minix db init && minix db makemigrations -m "add auth" && minix db migrate')
