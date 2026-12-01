# Releasing

Releases are tagged by the Product Owner (AGENTS.md §4). The release workflow that builds and publishes the images follows in #12.

## Version scheme

- [Semantic Versioning](https://semver.org/spec/v2.0.0.html). The version lives in `backend/pyproject.toml` and `backend/src/digarta/__init__.py`; both must match the tag.
- Git tags are `vX.Y.Z`.
- While the major version is `0`, the public API, database schema and configuration may still change between minor versions. Upgrade notes in `CHANGELOG.md` say what to do.

## Beta phase

The first public version is **0.1.0**, released as **"DIGARTA 0.1.0 Beta"**:

| Item | Value |
|---|---|
| Git tag | `v0.1.0` |
| GitHub release title | `DIGARTA 0.1.0 Beta`, marked as *pre-release* |
| Image tags (`ghcr.io/brainx9/digarta`) | `0.1.0` and `0.1`; no `latest` during the beta |

Later beta versions follow the same pattern (`v0.1.1`, `v0.2.0`, … as pre-releases). The Product Owner decides when the beta ends; from then on releases are no longer marked as pre-release and `latest` is published.

## Steps

1. Move the `Unreleased` entries in `CHANGELOG.md` to a new version section and set the version in both files above (pull request).
2. After the merge, the Product Owner creates the tag `vX.Y.Z` on `main` and pushes it.
3. The release workflow (#12) builds the amd64 and arm64 images, attaches SBOM and provenance, and publishes them.
