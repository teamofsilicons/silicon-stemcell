#!/bin/sh
# Builds the interpreter as one file that python3 runs: build.sh OUTPUT
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir "$work/app"
cp -R "$here/silicon" "$work/app/silicon"
find "$work/app" -name __pycache__ -prune -exec rm -rf {} +
printf 'import sys\nif sys.version_info < (3, 9):\n    sys.exit("Silicon needs Python 3.9 or newer for .silicon files; python3 here is " + sys.version.split()[0])\nfrom silicon.__main__ import main\nsys.exit(main())\n' > "$work/app/__main__.py"
python3 -m zipapp "$work/app" -p '/usr/bin/env python3' -o "$1"
chmod 755 "$1"
