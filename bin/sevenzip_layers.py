import atexit
import os
import secrets
import shutil
import stat
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

import sevenzip as z


@dataclass
class Layer:
    storage: tempfile.TemporaryDirectory
    file: Path
    root: Path
    version: tuple
    parent: object
    member: str
    kind: str
    writable: bool

    uses: int = 1
    index: tuple = None


_lock = threading.Lock()
_layers = {}


def release(node):
    while node:
        with _lock:
            node.uses -= 1
            if node.uses:
                return
        try:
            z.release_scratch(node.storage)
        except OSError:
            release(node.parent)
            raise
        node = node.parent


@atexit.register
def close_all():
    z.stop_all()
    with _lock:
        nodes = list(_layers.values())
        _layers.clear()
    for node in nodes:
        release(node)


def private_folder():
    base = Path(os.environ.get("XDG_RUNTIME_DIR") or "/run/user/%d" % os.getuid())
    try:
        info = base.stat()
        if (not base.is_absolute() or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077):
            raise OSError("not private")
        folder = base / "omafile-archives"
        try:
            folder.mkdir(mode=0o700)
        except FileExistsError:
            pass
        info = folder.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise OSError("not private")
    except OSError as err:
        raise z.ArchiveError("Open inside needs a private runtime folder (XDG_RUNTIME_DIR)") from err
    return folder


def stage_file(source, target, event):
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, target)
    except OSError:
        z.copy_file(source, target, event)


def open_inside(exe, req, event, warn, root, parent):
    source = parent.file if parent else root
    version = z.stamp(root)
    password = req.get("password", "")
    kind, rows, before, multi, protected = z.read_index(exe, source, event, password, True, warn, parent)
    member = z.member(req["member"])
    if member not in rows or rows[member]["folder"] or rows[member].get("special"):
        raise z.ArchiveError("Select a regular archive member to open inside")
    folder = private_folder()
    storage = z.claim_scratch(folder, ".omafile-inside-")
    try:
        files = Path(storage.name) / "files"
        payload = files / member
        z.unpack_one(exe, source, rows, member, payload, event, z.thread_switch(req.get("threads")), password,
                     z.staging_budget(folder))
        if not payload.is_file() or not z.process_at(exe, dict(action="identify", path=str(payload)), event, None, None, warn, root)["readable"]:
            raise z.ArchiveError("This member is not a readable archive")
        if z.stamp(source) != before or z.stamp(root) != version:
            raise z.ArchiveError("Archive changed; reopen it")
        writable = (not multi and not protected and not (rows.filtered or rows.ambiguous or rows.damaged) and (not parent or parent.writable)
                    and kind in ("7z", "zip", "tar", "wim", "gzip", "xz", "bzip2"))
        token = "open-" + str(req["id"]) if "id" in req else secrets.token_hex(16)
        with _lock:
            z.checked(event)
            if token in _layers:
                raise z.ArchiveError("Archive handle already in use")
            _layers[token] = Layer(storage, payload, root, version, parent, member, kind, writable)
            if parent:
                parent.uses += 1
        return dict(nested=token, writable=writable)
    except BaseException:
        z.release_scratch(storage)
        raise


def replace_layer(exe, layer, updated, work, event, threads):
    work.mkdir()
    parent = layer.parent.file if layer.parent else layer.root
    output = work / "output"
    output.mkdir()
    packed = output / parent.name
    inputs = work / "input"
    inputs.mkdir()
    source = inputs / layer.member
    stage_file(updated, source, event)
    if layer.kind not in z.STREAM_TYPES:
        z.copy_file(parent, packed, event)
        _, rows, *_ = z.listing(exe, packed, event, large=True)
        z.remove_members(exe, packed, [layer.member], event, rows)
    z.run(exe, ["a", "-w" + str(work), "-sae", "-t" + layer.kind, threads, "-spd", "-ssc", "-bb0", "--", str(packed), layer.member],
          event, cwd=inputs)
    kind, after, *_ = z.listing(exe, packed, event, large=True)
    if kind != layer.kind or (layer.kind not in z.STREAM_TYPES and set(after) != set(rows)):
        raise z.ArchiveError("Repacked archive has unexpected members")
    z.run(exe, ["t", "-spd", "-ssc", "-bb0", "--", str(packed)] + ([] if kind in z.STREAM_TYPES else [layer.member]), event)
    return packed


def move_out(exe, req, event, conflict, deliver, warn, node, progress=None):
    if not node.writable:
        raise z.ArchiveError("This archive chain is read-only; use Copy out")
    z.require_identity(req, node.version)
    with z.scratch_dir(node.root.parent, ".omafile-repack-") as scratch:
        work = Path(scratch)
        local = work / "current" / node.file.name
        stage_file(node.file, local, event)
        version = z.stamp(local)
        result = z.process_at(exe, dict(req, path=str(local), identity=z.identity(version)), event, conflict, deliver, warn,
                              node.root, progress=progress)
        if result.get("errors") or result.get("sourceRetained") or z.stamp(local) == version:
            return result
        layer = node
        try:
            depth = 0
            while layer is not None:
                z.checked(event)
                local = replace_layer(exe, layer, local, work / str(depth), event, z.thread_switch(req.get("threads")))
                depth += 1
                layer = layer.parent
            z.checked(event)
            if z.stamp(node.root) != node.version:
                raise z.ArchiveError("The source changed during the move")
            shutil.copymode(node.root, local)
            os.replace(local, node.root)
        except (ValueError, OSError) as err:
            return z.retained(result, err)
        return dict(result, rewritten=True)


def dispatch(exe, req, event, conflict, deliver, warn, progress=None):
    action = req["action"]
    if action == "probe":
        return z.formats(exe, event)
    root = Path(req["path"])
    if not root.is_absolute():
        raise z.ArchiveError("Choose an absolute archive path")
    token = req.get("nested", "")
    with _lock:
        node = _layers.get(token)
        if node and node.root != root:
            raise z.ArchiveError("Archive handle belongs to a different file")
        if action == "closeInside":
            _layers.pop(token, None)
        elif node:
            node.uses += 1
    try:
        if action == "closeInside":
            return {}
        if token and (not node or z.stamp(root) != node.version):
            raise z.ArchiveError("Archive changed or closed; reopen it")
        if action == "openInside":
            return open_inside(exe, req, event, warn, root, node)
        if node:
            if action == "move":
                return move_out(exe, req, event, conflict, deliver, warn, node, progress)
            if action not in ("list", "extract"):
                raise z.ArchiveError("Choose Copy out or Move out inside a nested archive")
            req = dict(req, path=str(node.file))
        return z.process_at(exe, req, event, conflict, deliver, warn, root, node, progress)
    finally:
        release(node)
