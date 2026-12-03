# CLAUDE.md

@AGENTS.md

`AGENTS.md` is the binding rule set. This file only adds Claude Code specifics and must not contradict it.

## Claude Code specifics

- Start non-trivial tasks in plan mode and present the plan for approval before editing files (AGENTS.md §3).
- Talk to the Product Owner in German; write everything that goes into the repository in English (AGENTS.md §5).
- Project permissions live in `.claude/settings.json` (deny reading real `.env` files, deny force pushes). Do not loosen them.
- Run quality gates through the project tooling (`uv run …`, `pnpm …`) or container images; never install system packages (AGENTS.md §9).
- Do not use `/ship`-style automation that merges; merging is reserved for the Product Owner.
- Keep memory notes free of secrets and personal data.
- `.env.example` may be read and edited; real `.env` files stay denied.
