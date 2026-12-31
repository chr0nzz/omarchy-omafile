#!/usr/bin/env bash
set -euo pipefail
repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
shell_root=${OMARCHY_PATH:-/usr/share/omarchy}/shell
if ! command -v qs > /dev/null || [[ ! -d $shell_root/Commons ]]; then
  printf 'linkoder-slider needs Quickshell (qs) and the Omarchy shell in %s\n' "$shell_root" >&2
  exit 1
fi
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
for module in Commons Ui services; do
  ln -s "$shell_root/$module" "$stage/$module"
done
ln -s "$repo_root" "$stage/FilePlugin"
cp "$repo_root/tests/linkoder-slider.qml" "$stage/shell.qml"
status=0
QT_QPA_PLATFORM=offscreen timeout -k 5 15 qs -p "$stage/shell.qml" --no-color > "$stage/output.log" 2>&1 || status=$?
if (( status == 124 || status == 137 )); then
  printf 'OMAFILE_LINKODER_SLIDER_TIMEOUT\n' >> "$stage/output.log"
fi
if (( status != 0 )) || ! grep -q 'OMAFILE_LINKODER_SLIDER_PASSED' "$stage/output.log"; then
  cat "$stage/output.log"
  exit 1
fi
printf 'Linkoder memory slider drag, click, wheel and reset: passed\n'
