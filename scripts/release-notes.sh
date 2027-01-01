#!/bin/sh
set -eu
cd "$(dirname "$0")/.."

awk '
	NF == 0 { next }
	{ sub(/^[ \t]+/, "") }
	FILENAME != cur { cur = FILENAME; sub(/^- /, ""); print "  - " $0; next }
	{ print "    " $0 }
' changes.d/*.txt
