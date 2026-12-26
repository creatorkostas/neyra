#!/bin/sh
# Usage: ./build.sh [--onefile | --dir] [scripts/build.py options, e.g. --skip-download --jobs=8]
#   --onefile  one self-extracting executable (default)
#   --dir      a folder with the executable and its files
set -e
cd "$(dirname "$0")"
for arg do
    shift
    [ "$arg" = "--dir" ] && arg=--standalone
    set -- "$@" "$arg"
done
exec uv run --locked --extra build python scripts/build.py "$@"
