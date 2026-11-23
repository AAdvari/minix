---
name: minix
description: Use when changing code in a project built on the minix framework - adding or editing modules, entities, repositories, services, controllers, tasks, periodic tasks, workflows, consumers, connectors, models, settings in config.py, entry points under entries/, migrations, or tests - and whenever a change needs infrastructure (storage, messaging, clients, scheduling) that might belong in minix itself.
---

# Building with minix

This project is a minix application. Build every change from minix's CLI, base
classes and settings. When minix lacks something generic, the fix belongs in
minix, not here.

## Decision flow (run it for every change)

1. **Does a minix CLI command produce it?** Use the command, never a hand-written
   scaffold: `minix add module`, `minix add controller|task|periodic|helper|consumer|binding --module=…`,
   `minix db makemigrations`. See [cli](references/cli.md).
2. **Does minix already have the concept?** Check [concepts](references/concepts.md),
   then search the installed source
   (`python -c "import minix, os; print(os.path.dirname(minix.__file__))"`).
   Subclass it, register it in the module's `module.py`, configure it in `config.py`.
   How the pieces fit: [patterns](references/patterns.md).
3. **Is it business logic specific to this project?** Write it in the module that
   owns it.
4. **Is it generic infrastructure minix lacks?** (Test: another minix project could
   reuse it unchanged — a client, connector, repository type, retry/health helper,
   storage pattern.) **Stop.** Tell the developer what is missing and why it is
   generic, and offer to add it to minix first. Follow
   [upstream](references/upstream.md) — including the only case where a temporary
   copy may live in this project (`src/minix_pending/`).

When unsure whether something is generic, ask the developer before writing it.

## Never

- Read configuration with `os.getenv` or `load_dotenv` in application code — add a
  field to `config.py` `Settings` and read it from the `config` instance
  (`from config import config`). See [patterns](references/patterns.md).
- Build a database, Redis, Qdrant, S3 or Kafka client by hand when a minix connector
  or settings map exists. See [concepts](references/concepts.md).
- Register a partial binding (entity without its repository and service) or rely on
  the deprecated `add_entity` / `add_repository` / `add_service` calls — use
  `add_binding`. See [concepts](references/concepts.md).
- Call `Registry().get(...)` at import time or in module scope — fetch inside methods
  or a lazy `_ensure_ready()`. See [patterns](references/patterns.md).
- Use deprecated APIs: `bootstrap()` (use `bootstrap_from_settings()`), connector
  config objects such as `SqlConnectorConfig(...)`, `connector_salt=`. See
  [concepts](references/concepts.md).
- Copy minix code into the project or reimplement a minix base class locally. Gaps go
  through [upstream](references/upstream.md).
- Call `Base.metadata.create_all()` or hand-write Alembic files — use `minix db`.
  See [cli](references/cli.md).
- Edit `compose.yaml` or `.minix/` — minix regenerates them. Compose changes go in
  `compose.override.yaml`, image build steps in `Dockerfile` (after `FROM minix-base`).

## Before you finish

- Module wiring changed? It was done with the CLI, and the module's dotted path is in
  `config.py` `installed_modules`.
- Entities changed? `minix db makemigrations -m "…"` was run and `minix db check` passes.
- Tests register fakes through `Registry().register(...)`; no real network or database.
- Anything you wrote that another minix project could reuse has been raised with the
  developer as a minix gap.
