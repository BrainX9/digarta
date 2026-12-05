# Releasing

Releases are tagged by the Product Owner (AGENTS.md §4).

## Update hint

Admins see "Update available: X.Y.Z" in the footer when a newer **stable** release exists. The server asks `https://api.github.com/repos/BrainX9/digarta/releases/latest` at most once a day (after a failure, once an hour), with a 5-second timeout and no user, instance or configuration data. The result is kept in memory only. Without internet nothing is shown and nothing fails, and nothing is installed automatically. Switch it off with `DIGARTA_UPDATE_CHECK=false`.

## Version scheme

- [Semantic Versioning](https://semver.org/spec/v2.0.0.html). The version lives in `backend/pyproject.toml` and `backend/src/digarta/__init__.py`; both must match the tag.
- Git tags are `vX.Y.Z` for stable releases and `vX.Y.Z-rc.N` (or `-beta.N`, `-alpha.N`) for pre-releases. A pre-release keeps `X.Y.Z` in `pyproject.toml`, `__init__.py` and the CHANGELOG section.
- While the major version is `0`, the public API, database schema and configuration may still change between minor versions. Upgrade notes in `CHANGELOG.md` say what to do.

## Stable releases and pre-releases

0.1.0 to 0.2.1 were published as "Beta" pre-releases without `latest`. The Product Owner ended the beta with **0.3.0** (2026-12-05):

| Tag | GitHub release | Image tags (`ghcr.io/brainx9/digarta`) |
|---|---|---|
| `vX.Y.Z` | `DIGARTA X.Y.Z`, a normal release | `X.Y.Z`, `X.Y`, and `latest` if `X.Y.Z` is the highest stable version (a later fix of an older line never moves `latest` back) |
| `vX.Y.Z-rc.N` | `DIGARTA X.Y.Z-rc.N`, marked as *pre-release*, never "latest" | only `X.Y.Z-rc.N` |

Tags are never moved or reused. `scripts/release.sh plan` decides tags and flags; it reads all Git tags.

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
   | GitHub release | notes from the CHANGELOG section, pull command with digest, SBOM files; pre-release for `-rc.N` tags; marked "latest" together with the image tag |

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
