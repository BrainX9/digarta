#!/usr/bin/env bash
# Helpers for .github/workflows/release.yml (see docs/releasing.md).
#
#   scripts/release.sh plan             version, image tags and mode for the current run
#   scripts/release.sh notes <version>  CHANGELOG section of <version> as Markdown
#
# `plan` reads GITHUB_REF_TYPE, GITHUB_REF_NAME and GITHUB_RUN_NUMBER, and appends `version=`,
# `tags=`, `dry_run=`, `title=`, `prerelease=` and `latest=` to GITHUB_OUTPUT (stdout when unset).
#
# Tags: vX.Y.Z is a stable release (image tags X.Y.Z and X.Y, plus `latest` when it is the
# highest stable version, so a later fix of an older line never moves `latest` back).
# vX.Y.Z-rc.N (or -beta.N, -alpha.N) is a pre-release: only its own image tag, a GitHub
# pre-release, never `latest`; pyproject.toml and the CHANGELOG section stay at X.Y.Z.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SEMVER='^[0-9]+\.[0-9]+\.[0-9]+$'
PRERELEASE='^([0-9]+\.[0-9]+\.[0-9]+)-(rc|beta|alpha)\.[0-9]+$'

fail() {
  echo "release: $*" >&2
  exit 1
}

pyproject_version() {
  sed -n 's/^version = "\(.*\)"$/\1/p' "$ROOT/backend/pyproject.toml" | head -n 1
}

package_version() {
  sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$ROOT/backend/src/digarta/__init__.py"
}

# Lines between "## [<version>]" and the next "## [" heading.
changelog_section() {
  awk -v heading="## [$1]" '
    index($0, "## [") == 1 { if (found) exit; if (index($0, heading) == 1) { found = 1; next } }
    found { print }
  ' "$ROOT/CHANGELOG.md"
}

# Highest stable vX.Y.Z tag in the repository (empty when there is none).
highest_stable() {
  git -C "$ROOT" tag --list 'v*' | sed -n 's/^v//p' | grep -E "$SEMVER" | sort -V | tail -n 1
}

cmd_plan() {
  local version base tags dry_run title prerelease=false latest=false

  if [[ "${GITHUB_REF_TYPE:-}" == "tag" ]]; then
    version="${GITHUB_REF_NAME#v}"
    [[ "$GITHUB_REF_NAME" == "v$version" ]] || fail "tag '$GITHUB_REF_NAME' does not start with v"
    if [[ "$version" =~ $SEMVER ]]; then
      base="$version"
    elif [[ "$version" =~ $PRERELEASE ]]; then
      base="${BASH_REMATCH[1]}"
      prerelease=true
    else
      fail "tag '$GITHUB_REF_NAME' is not vX.Y.Z or vX.Y.Z-rc.N"
    fi
    [[ "$(pyproject_version)" == "$base" ]] \
      || fail "backend/pyproject.toml has version '$(pyproject_version)', tag is '$version'"
    [[ "$(package_version)" == "$base" ]] \
      || fail "digarta/__init__.py has version '$(package_version)', tag is '$version'"
    [[ -n "$(changelog_section "$base" | tr -d '[:space:]')" ]] \
      || fail "CHANGELOG.md has no non-empty section '## [$base]'"
    if [[ "$prerelease" == "true" ]]; then
      tags="$version"
    else
      tags="$version ${version%.*}"
      if [[ "$(printf '%s\n%s\n' "$version" "$(highest_stable)" | sort -V | tail -n 1)" == "$version" ]]; then
        tags="$tags latest"
        latest=true
      fi
    fi
    dry_run=false
  else
    # Dry run: full pipeline, but only a throwaway tag and no GitHub release.
    version="$(pyproject_version)"
    [[ "$version" =~ $SEMVER ]] || fail "backend/pyproject.toml version '$version' is not X.Y.Z"
    tags="dryrun-${GITHUB_RUN_NUMBER:?}"
    dry_run=true
  fi

  title="DIGARTA $version"

  {
    echo "version=$version"
    echo "tags=$tags"
    echo "dry_run=$dry_run"
    echo "title=$title"
    echo "prerelease=$prerelease"
    echo "latest=$latest"
  } >> "${GITHUB_OUTPUT:-/dev/stdout}"
}

cmd_notes() {
  local version="${1:?usage: release.sh notes <version>}"
  [[ "$version" =~ $PRERELEASE ]] && version="${BASH_REMATCH[1]}"
  local section
  section="$(changelog_section "$version")"
  [[ -n "$(tr -d '[:space:]' <<< "$section")" ]] || fail "CHANGELOG.md has no section '## [$version]'"
  printf '%s\n' "$section"
}

case "${1:-}" in
  plan) cmd_plan ;;
  notes) shift; cmd_notes "$@" ;;
  *) echo "usage: $0 <plan|notes <version>>" >&2; exit 2 ;;
esac
