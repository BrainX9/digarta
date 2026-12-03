# Contributing

Read [AGENTS.md](AGENTS.md) first; it applies to humans and coding agents alike.

## Workflow

1. Every change starts from a GitHub issue with acceptance criteria.
2. Agree on a plan before implementing.
3. Create a branch from `main`: `feat/<issue>-short-name`, `fix/…`, `docs/…`, `chore/…`, `refactor/…`, `test/…`, `ci/…`.
4. Commit using [Conventional Commits](https://www.conventionalcommits.org/): `type(scope): summary`. Scopes follow the modules (`auth`, `ingestion`, `processing`, `jobs`, `ai`, `paperless`, `review`, `audit`, `admin`, `frontend`, `ci`, `docs`).
5. Run all quality gates locally (see [TESTING.md](TESTING.md)): `scripts/checks.sh all`. Changes to the document flow should also pass `scripts/checks.sh paperless` and `scripts/checks.sh e2e` (needs Docker and pnpm only; browsers come in a container).
6. Update `CHANGELOG.md` (`Unreleased`) and affected documentation/ADRs.
7. Open a pull request using the template, including the commands you ran and their results.
8. The Product Owner reviews and merges (squash merge). Contributors never merge.

## Rules

- No direct commits to `main`, no force pushes, no deletion of other people's branches.
- Never disable tests or weaken security checks to get a green build.
- No secrets, `.env` files, real documents, personal data or personal infrastructure details in commits, issues or screenshots.
- New dependencies must be justified (purpose, licence, maintenance) in the plan.

## Releases

Semantic Versioning. The Product Owner sets the version, merges to `main` and pushes the tag `vX.Y.Z`; GitHub Actions builds and publishes the multi-arch image to GHCR.

## Independent QA findings

Findings from independent QA reviews are filed as issues with the label `source:independent-qa` and go through the regular workflow.
