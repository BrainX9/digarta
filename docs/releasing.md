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

1. **Release pull request:** move the `Unreleased` entries in `CHANGELOG.md` to a new section `## [X.Y.Z] - YYYY-MM-DD`, set the version in `backend/pyproject.toml` and `backend/src/digarta/__init__.py`, run `uv lock` in `backend/` and `pnpm api:generate` in `frontend/` (the OpenAPI schema contains the version), and update `DIGARTA_VERSION` in `.env.example`.
2. After the merge, the Product Owner creates the tag on `main` and pushes it:

   ```sh
   git switch main && git pull
   git tag -a vX.Y.Z -m "DIGARTA X.Y.Z"
   git push origin vX.Y.Z
   ```

3. `.github/workflows/release.yml` then runs:

   | Job | What it does |
   |---|---|
   | Quality gates | the complete CI (`ci.yml`); nothing is published if a gate fails |
   | Verify version | tag = `pyproject.toml` = `__init__.py`, and `CHANGELOG.md` has a non-empty `## [X.Y.Z]` section (`scripts/release.sh plan`) |
   | Build (amd64), Build (arm64) | native runners; BuildKit SBOM (SPDX) and provenance (`mode=max`); push by digest **without a tag**; Trivy scan of exactly that digest (fixable HIGH/CRITICAL block) |
   | Publish multi-arch image | multi-arch index with the tags; checks platforms, SBOM and provenance; GitHub-signed build provenance attestation, verified with `gh attestation verify` |
   | GitHub release | notes from the CHANGELOG section, pull command with digest, SBOM files; pre-release during the beta |

If a job fails before *Publish*, no tag is visible in the registry; fix the cause in a new pull request and release the next patch version (tags are never moved or reused).

## Dry run

A manual run (*Actions → Release → Run workflow* on `main`, or `gh workflow run release.yml`) runs the same pipeline, but tags the image only as `dryrun-<run number>` and creates no GitHub release. Delete the dry-run version in the package settings afterwards.

## One-time setup of the package

GHCR creates the package `ghcr.io/brainx9/digarta` as **private** on the first push. Before the first release, the Product Owner opens *GitHub → Packages → digarta → Package settings*, changes the visibility to **public** and checks that the repository is linked (it is, through the `org.opencontainers.image.source` label). This cannot be done with the workflow token.

## Verifying an image

```sh
# GitHub-signed build provenance (Sigstore, keyless)
gh attestation verify oci://ghcr.io/brainx9/digarta:0.1.0 --repo BrainX9/digarta

# Platforms, SBOM and provenance attached by BuildKit
docker buildx imagetools inspect ghcr.io/brainx9/digarta:0.1.0
docker buildx imagetools inspect ghcr.io/brainx9/digarta:0.1.0 --format '{{ json (index .SBOM "linux/amd64").SPDX }}'
```

The SBOM files are also attached to each GitHub release.
