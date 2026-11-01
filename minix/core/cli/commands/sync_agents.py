"""``minix sync agents`` — refresh Minix-managed coding-agent guidance in a project."""

from __future__ import annotations

import shutil
from pathlib import Path

import typer

from minix.core.cli.commands.agent_guidance import (
    ManagedBlockError,
    extract_block,
    installed_version,
    merge_managed,
    stamp,
)

TEMPLATE_DIR = Path(__file__).resolve().parents[2] / "conf" / "project_template"
MANAGED_FILES = ("AGENTS.md", "CLAUDE.md")
SKILL_DIR = ".claude/skills/minix"


def _tree(root: Path) -> dict[str, bytes]:
    if not root.is_dir():
        return {}
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def sync_project(root: Path, *, check: bool = False, version: str | None = None) -> list[tuple[str, str]]:
    """Write managed blocks and the minix skill; return ``(path, status)`` pairs.

    With ``check=True`` nothing is written. Raises ``ManagedBlockError`` naming
    the file when a project file has broken markers.
    """
    version = version or installed_version()
    results: list[tuple[str, str]] = []

    for relative in MANAGED_FILES:
        template = (TEMPLATE_DIR / relative).read_text()
        block = extract_block(template)
        if block is None:
            raise ManagedBlockError(f"template {relative} has no managed block")
        dest = root / relative
        try:
            existing = dest.read_bytes().decode("utf-8") if dest.exists() else None
        except UnicodeDecodeError as exc:
            raise ManagedBlockError(f"{relative}: not valid UTF-8; convert it and run again") from exc
        try:
            # A new file starts from the whole template, including text outside the block.
            merged = merge_managed(template if existing is None else existing, stamp(block, version))
        except ManagedBlockError as exc:
            raise ManagedBlockError(f"{relative}: {exc}") from exc
        if existing is None:
            status = "created"
        elif merged == existing:
            status = "unchanged"
        else:
            status = "updated"
        if not check and status != "unchanged":
            dest.write_bytes(merged.encode("utf-8"))
        results.append((relative, status))

    source = TEMPLATE_DIR / SKILL_DIR
    dest_dir = root / SKILL_DIR
    current = _tree(dest_dir)
    if not current:
        status = "created"
    elif current == _tree(source):
        status = "unchanged"
    else:
        status = "updated"
    if not check and status != "unchanged":
        if dest_dir.exists():
            shutil.rmtree(dest_dir)
        shutil.copytree(source, dest_dir)
    results.append((SKILL_DIR + "/", status))
    return results


def agents(
    path: Path = typer.Option(Path("."), "--path", help="Project root (contains config.py or pyproject.toml)."),
    check: bool = typer.Option(False, "--check", help="Write nothing; exit 1 if managed files are stale."),
) -> None:
    """Refresh AGENTS.md / CLAUDE.md managed blocks and .claude/skills/minix/.

    Usage::

        minix sync agents [--path PATH] [--check]
    """
    root = path
    if not root.is_dir():
        typer.echo(f"{root} is not a directory", err=True)
        raise typer.Exit(code=2)
    if not (root / "config.py").exists() and not (root / "pyproject.toml").exists():
        typer.echo(f"{root} is not a project (no config.py or pyproject.toml)", err=True)
        raise typer.Exit(code=2)
    try:
        results = sync_project(root, check=check)
    except ManagedBlockError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=2) from exc
    for relative, status in results:
        typer.echo(f"{status} {relative}")
    if check and any(status != "unchanged" for _, status in results):
        raise typer.Exit(code=1)
