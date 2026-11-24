# minix CLI recipes

The full flag reference is in the project's `AGENTS.md` (sections `minix init`,
`minix add module`, `minix db`). Run `minix <command> --help` when in doubt.

## Catalog

| Command | Use it for |
|---|---|
| `minix init APP_NAME [--rag]` | New project in the current directory |
| `minix add module NAME` | New feature module under `src/modules/<name>/` (entity + repository + service + controller, registered in `installed_modules`) |
| `minix add controller\|task\|periodic\|helper\|consumer [NAME] --module=M` | One more piece in an existing module, wired into `module.py` and the subpackage `__init__.py` |
| `minix add binding --module=M [--entity=Name]` | One more entity + repository + service in an existing module |
| `minix add auth` | Enable the built-in auth module: writes `src/modules/users/` (the project's `User`), registers `UsersModule`, sets `SECRET_KEY` |
| `minix add rag` | Enable the built-in RAG module (PostgreSQL projects) |
| `minix db makemigrations -m "…"` / `minix db migrate` / `minix db check` | Schema migrations for SQL entities |
| `minix sync agents [--check]` | Refresh this guidance (`AGENTS.md` / `CLAUDE.md` managed blocks, `.claude/skills/minix/`) after upgrading minix |
| `minix sync docker [--features …] [--packages minix\|project] [--name NAME] [--check]` | Regenerate the Docker files minix owns (`compose.yaml`, `.minix/`) from `.minix/docker.toml`; `--packages project` leaves the Python packages to `Dockerfile` and the lock file |

## Recipes

```bash
# A module with a periodic task and no controller
minix add module billing -p --no-controller

# A helper service (no repository) in an existing module
minix add helper Pricing --module=billing

# A second SQL binding in an existing module
minix add binding -m billing --entity=Invoice

# After changing entities
minix db makemigrations -m "add invoices"   # review the generated revision
minix db migrate
minix db check
```

## Flag rules

- Long flags that take a class name use `=`: `--task=ShipOrder`, `--controller=ShopController`.
- Short flags (`-c`, `-t`, `-e`, `-p`, …) are presence-only; never give them a value.
- There is no shorthand like `minix add orders`; modules are always `minix add module <name>`.
- Entity, repository and service are one binding: generate all three or pass `--no-binding`.
- Ask the developer before `minix db downgrade`, `minix db stamp`, or a migration that drops
  a table or column. Never edit a migration that was applied or committed.
