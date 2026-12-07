# Agent instructions

Read [CLAUDE.md](CLAUDE.md): it is the guide for any coding agent working on this repository. The
essentials:

- Python 3.14 with uv: `uv sync`, `uv run pytest -q`, `uv run ruff check prospektor tests`.
- Web app in `web/` with bun: read `web/AGENTS.md` first (Next 16 differs from what you know).
- The code is the source of truth; update `docs/` in the same change as the behaviour it describes.
- Tests never touch the network. Data crossing a boundary is a Pydantic model.
- Environment variables are prefixed `PROSPEKTOR_`; provider keys accept the unprefixed name too.
- The CLI and the MCP server must not import the `server` extra's dependencies.
- Conventional Commits. Never commit `.env` files, keys or lead data.
