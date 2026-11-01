# Upstream first: adding a missing capability to minix

When a change needs generic infrastructure that minix does not have, the capability
is added to minix and the project uses it from there. This page is the workflow.

## 1. Stop and tell the developer

Say what is missing, why it is generic (another minix project could reuse it
unchanged), and propose the upstream change. Do not start writing it in the project.

## 2. Find the minix checkout

Look, in this order:

1. `$MINIX_SRC`
2. `../minix` (relative to the project root)
3. `~/PycharmProjects/minix`

A valid checkout is a git repository whose `pyproject.toml` declares `name = "minix"`.
If none is found, ask the developer for the path. Never clone minix yourself.

If the checkout has uncommitted changes or a detached HEAD, report it and ask before
creating a branch. Never stash, reset or discard the developer's work.

## 3. Default path: change minix on a feature branch

1. In the minix checkout, create `feat/<capability>` from an up-to-date `main`
   (never commit on `main`). If a worktree is needed to leave the developer's checkout
   alone, use `git worktree add`.
2. Implement it the minix way (below), run minix's tests, commit with a conventional
   message (`feat: …`).
3. **Never push.** Tell the developer the branch name; they push and release.
4. To try it from the project before a release, the project may use
   `pip install -e <minix checkout>` locally. Never commit that path dependency.
5. After the release: bump the project's minix pin and delete any
   `src/minix_pending/<capability>/` copy.

If minix's tests fail on the branch, report it; do not mark the upstream change done
and do not fall back to a project copy unless the developer says so.

## 4. Blocking path: `src/minix_pending/<capability>/`

Only when the developer explicitly says waiting for the release blocks them:

- Write the capability under `src/minix_pending/<capability>/` with the **same** base
  classes, class names, settings keys and public API the upstream version has, so the
  move is a lift-and-shift.
- Start the package's `__init__.py` with:
  ```python
  """Upstream: minix feat/<capability>
  Remove when: minix >= <version>
  """
  ```
- Project code imports only the package's public names, never its internals.
- The upstream branch is still created (step 3). The copy is a bridge, not a
  replacement.

## How to add a capability to minix

- **Optional dependency:** add an extra in `[project.optional-dependencies]`, guard the
  import with `importlib.util.find_spec` in the package `__init__.py`, and raise an
  `ImportError` that names the extra to install.
- **New connection type:** add a settings map in `minix/core/conf/global_settings.py`,
  export it in `minix/core/conf/minix_settings.py` (`exports_from_config`), and add a
  lazy factory in `bootstrap._register_settings_connectors_lazily`.
- **New repository type:** add a branch in `BusinessModule.install_repositories`.
- **Replacing an API:** keep the old one working with a `DeprecationWarning`.
- **Tests** under `tests/`: fake connectors registered in `Registry`, no network,
  `pytest.importorskip` for extras.
- **Docs:** update the README section, and this skill's `concepts.md` if it adds a
  concept.
