#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 2 ]]; then
  echo "Usage: bash preliminary/checkout.sh {600069|600070|600072|600080} NEW_DIRECTORY" >&2
  exit 2
fi

depth=1
case "$1" in
  600069) project=seekdb; entry=600069-seekdb-sql; base=5bce9e06d1281347ad61344e4b01fab9158c58a2 ;;
  600070) depth=3; project=powercontext; entry=600070-powercontext; base=dab240063bfcfa7917898dc44da4baadb3747bd0 ;;
  600072) project=seekdb; entry=600072-amd; base=634888d9b037153fa143d2c913ba4b25503e1d62 ;;
  600080) project=seekdb; entry=600080-seekdb-fts; base=5bce9e06d1281347ad61344e4b01fab9158c58a2 ;;
  *) echo "Unsupported question number: $1" >&2; exit 2 ;;
esac

here="$(cd "$(dirname "$0")" && pwd)"
target="$2"
mkdir -- "$target"
git -C "$target" init -q
git -C "$target" fetch --depth="$depth" "https://github.com/oceanbase/$project.git" "$base"
git -C "$target" update-ref HEAD "$base"
git -C "$target" read-tree "$base"
git -C "$target" apply --cached "$here/$entry/changes.patch"
git -C "$target" -c user.name='Local reproduction' -c user.email='reproduction@example.invalid' -c commit.gpgSign=false \
  commit -qm "Apply competition source changes for question $1"
git -C "$target" checkout-index --all
git -C "$target" status --short
