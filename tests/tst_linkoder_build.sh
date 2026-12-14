#!/usr/bin/env bash
set -euo pipefail
repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
pin=768ae3ba424ef34c3ca15d4c8e55d19248b8c06b
want_worker=5cc7a0e14c3da529749443ee663f208565aaa26396d5a1f702565dba9b389a52
want_wasm=423e448df9da108db4807d443a729752651667e06477392fa16545b5277f7caa
if ! command -v bun > /dev/null; then
  printf 'tst_linkoder_build needs bun to rebuild worker.cjs\n' >&2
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
)
hash() { sha256sum "$1" | cut -d' ' -f1; }
compare() {
  local label=$1 theirs=$2 ours=$3 want=$4
  if [ "$theirs" != "$want" ] || [ "$ours" != "$want" ]; then
    printf 'FAILED %s\n  %-28s %s\n  committed here               %s\n  expected                     %s\n' \
      "$label" "$5" "$theirs" "$ours" "$want" >&2
    exit 1
  fi
}
compare worker.cjs "$(hash "$stage/dist/worker.cjs")" "$(hash "$repo_root/bin/linkoding/worker.cjs")" "$want_worker" \
  "rebuilt at ${pin:0:9}"
printf '%s  bin/linkoding/worker.cjs  rebuilt from source at %s, byte for byte\n' "$want_worker" "${pin:0:9}"
compare 7zz.wasm "$(hash "$stage/linkoder/wasm/pkg/7zz.wasm")" "$(hash "$repo_root/bin/linkoding/7zz.wasm")" "$want_wasm" \
  "upstream wasm/pkg at ${pin:0:9}"
printf '%s  bin/linkoding/7zz.wasm  same as upstream wasm/pkg/7zz.wasm at %s, not rebuilt\n' "$want_wasm" "${pin:0:9}"
for name in License.txt unRarLicense.txt; do
  if ! cmp -s "$stage/linkoder/wasm/pkg/$name" "$repo_root/bin/linkoding/$name"; then
    printf 'FAILED bin/linkoding/%s differs from upstream wasm/pkg/%s at %s\n' "$name" "$name" "${pin:0:9}" >&2
    exit 1
  fi
  printf 'bin/linkoding/%s  same as upstream wasm/pkg/%s at %s\n' "$name" "$name" "${pin:0:9}"
done
printf 'Linkoder %s: worker.cjs rebuilt byte for byte; 7zz.wasm and its licences match upstream: passed\n' "${pin:0:9}"
