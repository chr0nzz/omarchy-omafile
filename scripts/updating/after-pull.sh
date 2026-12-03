#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
exec python3 - <<'PY'
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sys

root = Path.cwd().resolve()
base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
cache = (base / "omafile").resolve()
watched = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "omarchy/plugins"
if not base.is_absolute() or any(cache.is_relative_to(p) for p in (root, watched.resolve())):
    sys.exit("Set an absolute cache path outside the plugin tree.")
sys.pycache_prefix = str(cache / "pycache")
version = json.loads((root / "manifest.json").read_text())["version"]
cache.mkdir(mode=0o700, parents=True, exist_ok=True)
stamp = cache / "after-pull.version"
previous = stamp.read_text().strip() if stamp.is_file() else "unrecorded"
source = root / "bin/__pycache__"
if source.is_dir() and source.resolve() == source:
    for old in source.iterdir():
        m = re.fullmatch(r"(linkoding|sevenzip(?:_layers)?)\.[\w-]+(?:\.opt-\d+)?\.pyc", old.name)
        if not m or old.is_symlink() or not old.is_file():
            continue
        module = source.parent / (m[1] + ".py")
        dest = Path(importlib.util.cache_from_source(str(module))).with_name(old.name)
        if not module.is_file() or dest.resolve() != dest:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.is_file():
            old.unlink()
        else:
            shutil.move(str(old), str(dest))
    if not any(source.iterdir()):
        source.rmdir()
if previous != version:
    stamp.write_text(version + "\n")
    print(f"Omafile cache layout: {previous} -> {version}")
PY
