import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path


class ArchiveError(ValueError):
    pass


def member(name):
    if os.sep == "\\":
        name = name.replace("\\", "/")
    if (not name or len(name) > 4096 or name.count("/") > 512 or "\\" in name or re.match(r"^[A-Za-z]:", name)
            or any(ord(c) < 32 or ord(c) == 127 for c in name)
            or any(p in ("", ".", "..") for p in name.split("/"))):
        raise ArchiveError("Cannot safely address archive member: %r" % name)
    return name


def stamp(path):
    s = path.lstat()
    if not stat.S_ISREG(s.st_mode):
        raise ArchiveError("Choose a regular archive file")
    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def checked(event):
    if event.is_set():
        raise ArchiveError("Cancelled")


@contextmanager
def checked_handle(name, parent_fd, expected, flags):
    fd = os.open(name, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                 | getattr(os, "O_BINARY", 0), dir_fd=parent_fd)
    try:
        opened = os.fstat(fd)
        if not os.path.samestat(opened, expected) or stat.S_IFMT(opened.st_mode) != stat.S_IFMT(expected.st_mode):
            raise ArchiveError("Source changed while preparing archive")
        yield fd
    finally:
        os.close(fd)


def copy_snapshot(name, parent_fd, expected, target, event):
    with checked_handle(name, parent_fd, expected, os.O_RDONLY) as fd, target.open("xb") as output:
        while True:
            checked(event)
            block = os.read(fd, 1 << 20)
            if not block:
                break
            output.write(block)
        if output.tell() != expected.st_size or os.fstat(fd).st_mtime_ns != expected.st_mtime_ns:
            raise ArchiveError("Source changed while preparing archive")
    target.chmod(stat.S_IMODE(expected.st_mode) & 0o777)
    os.utime(target, ns=(expected.st_atime_ns, expected.st_mtime_ns))


def run(exe, args, event, cwd=None, output=None, limit=32 << 20, header_only=False, password=""):
    checked(event)
    secret = password.encode("utf-8")
    if len(secret) > 1024 or any(c in secret for c in (0, 10, 13)):
        raise ArchiveError("Invalid archive password")
    with subprocess.Popen([exe, *args], cwd=cwd, stdin=subprocess.PIPE if secret else subprocess.DEVNULL,
                          stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env={k: v for k,v in dict(PATH=os.defpath, LC_ALL="C.UTF-8",
                          SYSTEMROOT=os.environ.get("SYSTEMROOT"), TZ=os.environ.get("TZ")).items() if v}) as proc:
        out, err, overflow, identified = bytearray(), bytearray(), threading.Event(), threading.Event()
        failures = []

        def drain(pipe, buf, cap, stdout=False):
            try:
                with pipe:
                    count = 0
                    while chunk := pipe.read1(65536):
                        count += len(chunk)
                        if count > cap:
                            overflow.set()
                            proc.kill()
                            return
                        if stdout and output is not None:
                            output.write(chunk)
                        else:
                            buf.extend(chunk)
                        if stdout and header_only and (re.search(rb"\r?\n----------\r?\n", buf) or b"Enter password (will not be echoed):" in buf):
                            identified.set()
                            proc.kill()
                            return
            except OSError as e:
                failures.append(e)
                proc.kill()

        threads = [threading.Thread(target=drain, args=(proc.stderr, err, 65536))]
        threads.append(threading.Thread(target=drain, args=(proc.stdout, out, limit, True)))
        for thread in threads:
            thread.start()
        try:
            if secret:
                try:
                    proc.stdin.write((secret + b"\n") * 2)
                    proc.stdin.close()
                except BrokenPipeError:
                    pass
            while proc.poll() is None:
                try:
                    proc.wait(.15)
                except subprocess.TimeoutExpired:
                    checked(event)
        finally:
            if proc.poll() is None:
                proc.kill()
            for thread in threads:
                thread.join()
        if failures:
            raise failures[0]
        if overflow.is_set():
            raise ArchiveError("7-Zip output exceeds the listing limit")
        if identified.is_set():
            return "archive"
        if proc.returncode:
            raise ArchiveError(err.decode("utf-8", "replace").strip() or "7-Zip exited with code %d" % proc.returncode)
        return out.decode("utf-8") if out else ""


def formats(exe, event):
    readable, writable = set(), {}
    for line in run(exe, ["i", "-sccUTF-8"], event).splitlines():
        match = re.match(r"^\s*(?:\d+\s+)?([\w.+-]{12,})(?:\s+[.a-z0-9]{5})?\s{2,}(\S+)\s+(.+)", line)
        if not match:
            continue
        flags, kind, tail = match.groups()
        extensions = []
        for token in re.split(r"\s{2,}", tail, maxsplit=1)[0].split():
            if token == "(.tar)":
                continue
            if not re.fullmatch(r"[a-z0-9]+", token) or (len(token) == 1 and token != "a"):
                break
            extensions.append(token)
        readable.update(extensions)
        if flags.startswith("C") and extensions and kind.lower() != "hash":
            writable[kind.lower()] = extensions[0]
    return dict(extensions=sorted(readable), formats=writable)


def listing(exe, path, event, password=""):
    before = stamp(path)
    text = run(exe, ["l", "-slt", "-sccUTF-8", "--", str(path)], event, password=password).replace("\r\n", "\n")
    header, sep, body = text.partition("\n----------\n")
    kind = re.search(r"^Type = (.+)$", header, re.M)
    if not sep or not kind:
        raise ArchiveError("7-Zip did not return an archive directory")
    body = re.sub(r"\n\n\nWarnings: \d+\s*$", "", body)
    rows = {}
    for block in body.strip("\n").split("\n\n"):
        if not block:
            continue
        rec = {}
        for line in block.split("\n"):
            key, eq, val = line.partition(" = ")
            if not eq or key in rec:
                raise ArchiveError("Ambiguous multiline archive metadata")
            rec[key] = val
        if "Path" not in rec or len(rows) >= 100000:
            raise ArchiveError("Invalid or oversized archive directory")
        attrs = rec.get("Attributes", "")
        directory = rec.get("Folder") == "+" or attrs.startswith("D") or bool(re.search(r"(?:^| )d[rwx-]{9}", attrs))
        stored = rec["Path"].replace(os.sep, "/")
        name = stored
        while name.startswith("./"):
            name = name[2:]
        if directory and name in ("", "."):
            continue
        member(name)
        if name in rows:
            raise ArchiveError("Archive contains duplicate member names")
        unix_mode = re.search(r"(?:^| )[-0dlbcps]([rwxStTs-]{9})(?:$| )", attrs + " " + rec.get("Mode",""))
        special = any(rec.get(k, "") not in ("", "-") for k in ("Symbolic Link", "Hard Link", "Alternate Stream", "Anti", "Device Major", "Device Minor")) or bool(re.search(r"(?:^| )[lbcps][rwxStTs-]{9}", attrs + " " + rec.get("Mode","")))
        rows[name] = dict(path=name, folder=directory, special=special, size=int(rec.get("Size") or 0),
                          packed=rec.get("Packed Size", ""), modified=rec.get("Modified", ""),
                          method=rec.get("Method", ""), crc=rec.get("CRC", ""), encrypted=rec.get("Encrypted") == "+")
        if name != stored:
            rows[name]["stored"] = stored
        if unix_mode:
            rows[name]["permissions"] = sum(1 << (8-i) for i,c in enumerate(unix_mode[1]) if c not in "-ST")
    for name in tuple(rows):
        parts = name.split("/")
        for i in range(1, len(parts)):
            parent = "/".join(parts[:i])
            row = rows.setdefault(parent, dict(path=parent, folder=True, implicit=True))
            if len(rows) > 100000:
                raise ArchiveError("Too many archive members")
            if not row["folder"] or row.get("special"):
                raise ArchiveError("Conflicting directory entries in archive")
    if stamp(path) != before:
        raise ArchiveError("Archive changed while reading; reopen it")
    multipart = bool(re.search(r"^(?:Volumes = (?!1$)\d+|Multi-Volume = \+)$", header, re.M))
    protected = "Enter password (will not be echoed):" in header or any(r.get("encrypted") for r in rows.values())
    return kind[1].lower(), rows, before, multipart, protected


def unique(name, exists):
    path = Path(name)
    i = 2
    while True:
        candidate = str(path.with_name("%s (%d)%s" % (path.stem, i, path.suffix))).replace(os.sep, "/")
        if not exists(candidate):
            return candidate
        i += 1


def opts(kind, req):
    flags = ["-t" + kind]
    for key, switch, upper in (("level", "-mx=", 9), ("threads", "-mmt=", 256)):
        v = str(req.get(key, ""))
        if v:
            if not v.isdecimal() or not (int(key == "threads") <= int(v) <= upper):
                raise ArchiveError("Invalid " + key)
            flags.append(switch + str(int(v)))
    method = req.get("method", "")
    allowed = {"7z": ("LZMA2", "LZMA", "PPMd", "BZip2", "Copy"), "zip": ("Deflate", "Deflate64", "BZip2", "LZMA", "PPMd", "Copy")}
    if method:
        if method not in allowed.get(kind, ()):
            raise ArchiveError("Unsupported compression method")
        flags.append(("-m0=" if kind == "7z" else "-mm=") + method)
    dictionary = str(req.get("dictionary") or "")
    if dictionary:
        if kind != "7z" or method not in ("","LZMA","LZMA2") or dictionary not in ("1m","4m","16m","32m","64m","128m"):
            raise ArchiveError("Unsupported dictionary setting")
        flags.append("-md=" + dictionary)
    if req.get("solid") in ("on","off") and kind == "7z":
        flags.append("-ms=" + req["solid"])
    if req.get("password"):
        if kind not in ("zip","7z"):
            raise ArchiveError("Choose zip or 7z for encryption")
        flags.append("-p")
        if req.get("hideNames") and kind == "7z":
            flags.append("-mhe=on")
        if req.get("aes") and kind == "zip":
            flags.append("-mem=AES256")
    return flags


def selected(rows, names, prefix):
    if prefix:
        member(prefix)
    if names is None:
        return [n for n in rows if not prefix or n.startswith(prefix + "/")]
    roots = set(names)
    if not roots or not roots <= rows.keys() or any(prefix and not n.startswith(prefix + "/") for n in roots):
        raise ArchiveError("Select members in the current archive folder")
    return [n for n in rows if n in roots or any(p in roots for p in parents(n))]


def parents(name):
    while "/" in name:
        name = name.rsplit("/", 1)[0]
        yield name


def still_present(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def restore_metadata(target, rec):
    if "permissions" in rec:
        target.chmod(rec["permissions"])
    if rec.get("modified"):
        try:
            when = datetime.fromisoformat(rec["modified"]).timestamp()
        except (ValueError, OverflowError, OSError):
            return
        os.utime(target, (when, when))


def edit(exe, path, version, kind, event, update):
    with tempfile.TemporaryDirectory(prefix=".omafile-7z-", dir=path.parent) as d:
        working = Path(d) / ("edit." + kind)
        if version is not None:
            if stamp(path) != version:
                raise ArchiveError("Archive changed; original left untouched")
            copy_snapshot(path, None, path.lstat(), working, event)
        update(working)
        checked(event)
        if version is None:
            os.link(working, path)
        elif stamp(path) == version:
            os.replace(working, path)
        else:
            raise ArchiveError("Archive changed; original left untouched")


def remove_members(exe, working, names, event, rows):
    if not names:
        return
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=working.parent, delete=False) as f:
        f.writelines(rows[n].get("stored", member(n)) + "\n" for n in names)
    run(exe, ["d", "-spd", "-ssc", "-scsUTF-8", str(working), "@" + f.name], event)


_cache_lock = threading.Lock()
_directory = None
PAGE_SIZE = 256


def release(path):
    global _directory
    with _cache_lock:
        if _directory and str(_directory[0]) == path:
            _directory = None


def directory_page(exe, path, req, event):
    global _directory
    password = req.get("password", "")
    before = stamp(path)
    with _cache_lock:
        index = _directory[1] if not password and _directory and _directory[0] == path and _directory[1][2] == before else None
    if index is None:
        index = listing(exe, path, event, password)
        checked(event)
        if not password and not index[4] and len(index[1]) <= 20000:
            with _cache_lock:
                _directory = (path, index)
    kind, rows, _, multi, protected = index
    folder = member(req["folder"]) if req.get("folder") else ""
    if folder and not rows.get(folder, {}).get("folder"):
        folder = ""
    prefix = folder + "/" if folder else ""
    query = str(req.get("query", "")).strip().casefold()
    matches = []
    for name, row in rows.items():
        if name.startswith(prefix):
            relative = name[len(prefix):]
            if (query and query in relative.casefold()) or (not query and "/" not in relative):
                matches.append(row)
    matches.sort(key=lambda row: (not row["folder"], row["path"].casefold(), row["path"]))
    total = len(matches)
    last = max(total - 1, 0) // PAGE_SIZE
    page = max(0, min(int(req.get("page", 0)), last))
    return dict(kind=kind, folder=folder, rows=matches[page*PAGE_SIZE:(page+1)*PAGE_SIZE], page=page,
                pages=last+1, total=total, multipart=multi, protected=protected)


def process(exe, req, event, conflict, deliver):
    action = req["action"]
    if action == "probe":
        return formats(exe, event)
    path = Path(req["path"])
    if not path.is_absolute():
        raise ArchiveError("Choose an absolute archive path")
    if action == "list":
        return directory_page(exe, path, req, event)
    if action == "identify":
        stamp(path)
        try:
            recognized = run(exe, ["l","-slt","-sccUTF-8","--",str(path)], event, header_only=True, limit=1<<20)
        except ArchiveError:
            checked(event)
            return dict(readable=False)
        return dict(readable=recognized == "archive")
    create = action == "create"
    if create:
        kind, rows, version, multi, protected = req.get("format", "7z"), {}, None, False, False
        if os.path.lexists(path):
            raise ArchiveError("An archive with this name already exists")
    else:
        kind, rows, version, multi, protected = listing(exe, path, event, req.get("password", ""))
    writing = action in ("create", "add", "move")
    if writing and (multi or kind not in formats(exe, event)["formats"]):
        raise ArchiveError("This archive format is read-only")
    if writing and protected:
        raise ArchiveError("Protected archives are read-only; extract or copy members instead")
    if writing and not create and kind not in ("7z", "zip", "tar", "wim"):
        raise ArchiveError("Single-stream formats cannot be edited in place")
    prefix = member(req["folder"]) if req.get("folder") else ""
    if prefix and not rows.get(prefix, {}).get("folder"):
        raise ArchiveError("Archive folder no longer exists")
    if action in ("extract", "move"):
        dest = Path(req["dest"])
        if not dest.is_absolute() or not dest.is_dir():
            raise ArchiveError("Choose an existing destination folder")
        names = selected(rows, req.get("members"), prefix)
        if action == "move" and not req.get("members"):
            raise ArchiveError("Select members to move")
        with tempfile.TemporaryDirectory(prefix=".omafile-extract-", dir=dest) as tmp:
            stage = Path(tmp)
            mapped = {}
            for name in names:
                checked(event)
                rec = rows[name]
                if rec.get("special"):
                    raise ArchiveError("Cannot extract a link or special file: " + name)
                rel = name[len(prefix)+1:] if prefix else name
                target = stage / rel
                head = (dest / rel.split("/")[0]).resolve()
                if path.resolve().is_relative_to(head) or stage.resolve().is_relative_to(head):
                    raise ArchiveError("Choose another destination; a member would overwrite the archive")
                mapped[name] = target
                if rec["folder"]:
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with target.open("xb") as f:
                        run(exe, ["x", "-so", "-spd", "-ssc", "--", str(path), rec.get("stored", name)], event,
                            output=f, limit=rec["size"], password=req.get("password",""))
                    if target.stat().st_size != rec["size"]:
                        raise ArchiveError("Incomplete member: " + name)
            for name in sorted(mapped, key=lambda n: n.count("/"), reverse=True):
                restore_metadata(mapped[name], rows[name])
            if stamp(path) != version:
                raise ArchiveError("Archive changed during extraction")
            result = deliver(list(stage.iterdir()), dest) if mapped else {}
            if action == "move" and not result.get("errors"):
                gone = {n for n in mapped if not still_present(mapped[n])}
                remove = [n for n in gone if not rows[n].get("implicit") and not any(p in gone and not rows[p].get("implicit") for p in parents(n))]
                if remove:
                    def remove_copied(w):
                        remove_members(exe, w, remove, event, rows)
                        remaining = listing(exe, w, event)[1]
                        expected = {n for n in rows if not rows[n].get("implicit") and n not in gone}
                        if expected != {n for n in remaining if not remaining[n].get("implicit")}:
                            raise ArchiveError("7-Zip changed unexpected members; original archive retained")
                    edit(exe, path, version, kind, event, remove_copied)
            return result
    if action not in ("create", "add"):
        raise ArchiveError("Unknown archive action")
    sources = [Path(s) for s in req.get("sources", [])]
    if not sources or any(not s.is_absolute() for s in sources):
        raise ArchiveError("Choose files or folders to add")
    if kind in ("gzip", "bzip2", "xz") and (len(sources) != 1 or not sources[0].is_file()):
        raise ArchiveError("This format stores one file; choose 7z, zip or tar for a folder")
    exists = dict((n, r["folder"]) for n, r in rows.items())
    removed, skipped = set(), 0
    with tempfile.TemporaryDirectory(prefix=".omafile-input-") as tmp:
        stage = Path(tmp)
        def place(src, name, parent_fd=None):
            nonlocal skipped
            checked(event)
            source = src if parent_fd is None else src.name
            s = os.stat(source, dir_fd=parent_fd, follow_symlinks=False)
            folder = stat.S_ISDIR(s.st_mode)
            if not folder and not stat.S_ISREG(s.st_mode):
                raise ArchiveError("Cannot add a link or special file: " + str(src))
            member(name)
            if name in exists:
                choice = conflict(str(src), name, folder and exists[name], exists[name] and not folder)
                if choice == "skip":
                    skipped += 1
                    return
                if choice == "rename":
                    name = unique(name, exists.__contains__)
                elif choice == "overwrite":
                    replaced = [name]
                    if exists[name]:
                        replaced.extend(p for p in exists if p.startswith(name + "/"))
                    for p in replaced:
                        if p in rows:
                            removed.add(p)
                        del exists[p]
                    old = stage / name
                    if old.is_dir():
                        shutil.rmtree(old)
                    elif old.exists():
                        old.unlink()
                elif choice != "merge" or not (exists[name] and folder):
                    raise ArchiveError("Cancelled")
            exists[name] = folder
            target = stage / name
            if folder:
                target.mkdir(parents=True, exist_ok=True)
                if os.listdir in os.supports_fd:
                    with checked_handle(source, parent_fd, s, os.O_RDONLY | os.O_DIRECTORY) as fd:
                        for child in sorted(os.listdir(fd)):
                            place(src / child, name + "/" + child, fd)
                else:
                    for child in sorted(src.iterdir()):
                        place(child, name + "/" + child.name)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.link(source, target, src_dir_fd=parent_fd, follow_symlinks=False)
                except OSError:
                    copy_snapshot(source, parent_fd, s, target, event)
                else:
                    if not os.path.samestat(s, target.lstat()) or not stat.S_ISREG(target.lstat().st_mode):
                        raise ArchiveError("Source changed while preparing archive")
        for src in sources:
            source_root = src.resolve()
            if (src == path or (not create and path.resolve().is_relative_to(source_root))
                    or stage.resolve().is_relative_to(source_root)):
                raise ArchiveError("Cannot include the archive or staging directory in itself")
            place(src, (prefix + "/" if prefix else "") + src.name)
        if not any(stage.iterdir()):
            return dict(skipped=skipped)
        def write(w):
            remove_members(exe, w, [n for n in removed if not rows[n].get("implicit") and not any(p in removed and not rows[p].get("implicit") for p in parents(n))], event, rows)
            options = opts(kind, req) if create else ["-t" + kind]
            run(exe, ["a", *options, "-spd", "-ssc", "--", str(w), "."], event, cwd=stage,
                password=req.get("password","") if create else "")
            if not create:
                updated = listing(exe, w, event)[1]
                if set(updated) != set(exists):
                    raise ArchiveError("7-Zip changed unexpected members; original archive retained")
        edit(exe, path, version, kind, event, write)
    return dict(skipped=skipped)
