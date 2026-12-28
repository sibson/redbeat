#!/bin/sh
set -eu
cd "$(dirname "$0")/.."

die() {
	echo "release: $1" >&2
	exit 1
}

case ${1:-} in
stable | minor | major) bump=$1 ;;
*) die "usage: release.sh stable|minor|major" ;;
esac

[ "$(git rev-parse --abbrev-ref HEAD)" = main ] || die "not on main"
[ -z "$(git status --porcelain)" ] || die "the working tree is not clean"
git fetch --tags origin
[ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] || die "main is not at origin/main"
notes=$(scripts/release-notes.sh) || die "no changelog fragments in changes.d/"
[ -n "$notes" ] || die "the changelog fragments in changes.d/ are empty"

version=$(uv version --no-sync --bump "$bump" --dry-run --short)
branch=release/v$version

git switch -c "$branch"
uv version --no-sync --bump "$bump"

{
	echo "$version ($(date +%Y-%m-%d))"
	echo "---------------------"
	echo "$notes"
	echo
	cat CHANGES.txt
} > CHANGES.txt.new
mv CHANGES.txt.new CHANGES.txt

git rm -q 'changes.d/*.txt'
git add pyproject.toml uv.lock CHANGES.txt
git commit -m "Release $version"

uv version --no-sync --bump patch --bump dev=0
git commit -m "Start $(uv version --no-sync --short)" pyproject.toml uv.lock

git push -u origin "$branch"
gh pr create --base main --head "$branch" --title "Release $version" \
	--body "\`make release\` tags and publishes $version once this merges. If it was interrupted, run \`make release-tag\`."
gh pr merge --auto --merge "$branch"

echo "waiting for CI to pass and the pull request to merge"
state=
while [ "$state" != MERGED ]; do
	sleep 15
	# A failed query is retried, so a dropped connection does not end the wait.
	state=$(gh pr view "$branch" --json state,statusCheckRollup --jq '
		if .state == "OPEN" and any(.statusCheckRollup[]; .conclusion // "" | test("FAILURE|TIMED_OUT|CANCELLED"))
		then "FAILED" else .state end') || state=
	case $state in
	FAILED) die "a check failed on $branch; once the pull request has merged, run make release-tag" ;;
	CLOSED) die "the pull request was closed without merging; $version is not released" ;;
	esac
done

scripts/release-tag.sh
git switch main
git merge --ff-only origin/main
