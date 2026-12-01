#!/usr/bin/env bash
# Helpers for .github/workflows/release.yml (see docs/releasing.md).
#
#   scripts/release.sh plan             version, image tags and mode for the current run
#   scripts/release.sh notes <version>  CHANGELOG section of <version> as Markdown
#
# `plan` reads GITHUB_REF_TYPE, GITHUB_REF_NAME, GITHUB_RUN_NUMBER and BETA, and appends
# `version=`, `tags=`, `dry_run=` and `title=` to GITHUB_OUTPUT (stdout when unset).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SEMVER='^[0-9]+\.[0-9]+\.[0-9]+$'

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

cmd_plan() {
  local version tags dry_run title beta="${BETA:-true}"
  [[ "$beta" == "true" || "$beta" == "false" ]] || fail "BETA must be true or false"

  if [[ "${GITHUB_REF_TYPE:-}" == "tag" ]]; then
    version="${GITHUB_REF_NAME#v}"
    [[ "$GITHUB_REF_NAME" == "v$version" && "$version" =~ $SEMVER ]] \
      || fail "tag '$GITHUB_REF_NAME' is not vX.Y.Z"
    [[ "$(pyproject_version)" == "$version" ]] \
      || fail "backend/pyproject.toml has version '$(pyproject_version)', tag is '$version'"
    [[ "$(package_version)" == "$version" ]] \
      || fail "digarta/__init__.py has version '$(package_version)', tag is '$version'"
    [[ -n "$(changelog_section "$version" | tr -d '[:space:]')" ]] \
      || fail "CHANGELOG.md has no non-empty section '## [$version]'"
    tags="$version ${version%.*}"
    [[ "$beta" == "true" ]] || tags="$tags latest"
    dry_run=false
  else
    # Dry run: full pipeline, but only a throwaway tag and no GitHub release.
    version="$(pyproject_version)"
    [[ "$version" =~ $SEMVER ]] || fail "backend/pyproject.toml version '$version' is not X.Y.Z"
    tags="dryrun-${GITHUB_RUN_NUMBER:?}"
    dry_run=true
  fi

  title="DIGARTA $version"
  [[ "$beta" == "true" ]] && title="$title Beta"

  {
    echo "version=$version"
    echo "tags=$tags"
    echo "dry_run=$dry_run"
    echo "title=$title"
  } >> "${GITHUB_OUTPUT:-/dev/stdout}"
}

cmd_notes() {
  local version="${1:?usage: release.sh notes <version>}"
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
