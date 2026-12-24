#!/bin/sh
set -eu
cd "$(dirname "$0")/.."

die() {
	echo "release-tag: $1" >&2
	exit 1
}

git fetch --tags origin
release=$(git log --no-merges --format='%H %s' origin/main | grep -m1 -E '^[^ ]+ Release [0-9.]+$') ||
	die "no release commit on main; has the release PR merged, without a squash?"
sha=${release%% *}
version=${release##* }

echo "tagging $sha as v$version"
git tag -a "v$version" -m "Release $version" "$sha" ||
	die "v$version was not tagged; has the release PR merged, without a squash?"
git push origin "v$version"
