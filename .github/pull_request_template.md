## What and why

<!-- What this changes, and the problem it solves. Link the issue: "Closes #123". -->

## How it was tested

<!-- Tests added or changed, and anything checked by hand. -->

## Checklist

- [ ] The title follows Conventional Commits (`feat:`, `fix:`, `docs:` ...).
- [ ] `uv run pytest -q` and `uv run ruff check prospektor tests` pass.
- [ ] Web changes: `bun run typecheck` and `bun run lint` pass.
- [ ] API changes: the OpenAPI snapshot is regenerated.
- [ ] Docs are updated where behaviour or configuration changed.
- [ ] No secrets, real contact data or local paths in the diff.
