#!/usr/bin/env bash
set -euo pipefail
repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
pin=768ae3ba424ef34c3ca15d4c8e55d19248b8c06b
want_worker=5cc7a0e14c3da529749443ee663f208565aaa26396d5a1f702565dba9b389a52
want_wasm=423e448df9da108db4807d443a729752651667e06477392fa16545b5277f7caa
if ! command -v bun > /dev/null; then
  printf 'tst_linkoder_build needs bun to rebuild linkoder\n' >&2
  exit 1
fi
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
git clone -q https://github.com/CommanderTurtle/linkoder "$stage/linkoder"
git -C "$stage/linkoder" checkout -q "$pin"
(
  cd "$stage/linkoder"
  bun install --frozen-lockfile > /dev/null
  bun build.mjs --out "$stage/dist" > /dev/null
  bun build.mjs --verify
)
for name in worker.cjs 7zz.wasm; do
  want=$want_worker
  [ "$name" = 7zz.wasm ] && want=$want_wasm
  built=$(sha256sum "$stage/dist/$name" | cut -d' ' -f1)
  shipped=$(sha256sum "$repo_root/bin/linkoding/$name" | cut -d' ' -f1)
  if [ "$built" != "$want" ] || [ "$shipped" != "$want" ]; then
    printf 'FAILED %s\n  rebuilt at %s  %s\n  committed here       %s\n  expected             %s\n' \
      "$name" "${pin:0:9}" "$built" "$shipped" "$want" >&2
    exit 1
  fi
  printf '%s  bin/linkoding/%s\n' "$want" "$name"
done
printf 'Linkoder %s rebuilds bin/linkoding byte for byte: passed\n' "${pin:0:9}"
