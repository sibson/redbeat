#!/bin/sh
set -eu
cd "$(dirname "$0")/.."

die() {
	echo "release-tag: $1" >&2
	exit 1
}

git fetch --tags origin
sha=$(git log -1 --no-merges --format=%H --grep='^Release [0-9.]*$' origin/main)
[ -n "$sha" ] || die "no release commit on main; has the release PR merged, without a squash?"

version=$(git show "$sha:pyproject.toml" | awk -F'"' '/^version = / { print $2; exit }')
[ -n "$version" ] || die "no version in pyproject.toml at $sha"
if git rev-parse -q --verify "refs/tags/v$version" >/dev/null; then
	die "v$version is already tagged; has the release PR merged, without a squash?"
fi

echo "tagging $sha as v$version"
git tag -a "v$version" -m "Release $version" "$sha"
git push origin "v$version"
