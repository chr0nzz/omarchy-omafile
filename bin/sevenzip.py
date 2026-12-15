import atexit
import bisect
import ctypes
import os
import re
import select
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
import zlib
from contextlib import contextmanager
from tarfile import TarInfo, HeaderError
from pathlib import Path


PASSWORD_PROMPTS = ("Enter password:", "Enter password (will not be echoed):")
_PROGRESS = re.compile(rb"(?:^|[\x08\r\n])\s{0,4}(\d{1,3})% *(?:\d+ *)?(?:([+=!*]) ([^\x08\r\n]*))?")


class ArchiveError(ValueError):
    pass


class ArchiveStale(ArchiveError):
    pass


def identity(version):
    return dict(zip(("dev", "ino", "size", "mtimeNs"), map(str, version[:4])))


def require_identity(req, version):
    if not isinstance(req.get("identity"), dict):
        raise ArchiveStale("List the archive before changing it")
    if req["identity"] != identity(version):
        raise ArchiveStale("The archive changed since it was listed; nothing was changed")


def member(name):
    if os.sep == "\\":
        name = name.replace("\\", "/")
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        reason = "it has a line break or control character"
    elif not name or len(name) > 4096 or name.count("/") > 512:
        reason = "it is empty, longer than 4096 characters or deeper than 512 folders"
    elif (os.sep == "\\" and "\\" in name) or re.match(r"^[A-Za-z]:", name) or any(p in ("", ".", "..") for p in name.split("/")):
        reason = "it has an empty, . or .. part or a drive letter"
    else:
        return name
    raise ArchiveError("Cannot safely address archive member %r: %s" % (name, reason))


def stamp(path):
    s = path.lstat()
    if not stat.S_ISREG(s.st_mode):
        raise ArchiveError("Choose a regular archive file")
    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def checked(event):
    if event.is_set():
        raise ArchiveError("Cancelled")


@contextmanager
def checked_handle(name, parent_fd, expected, flags, follow=False):
    nofollow = 0 if follow else getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(name, flags | nofollow | getattr(os, "O_NONBLOCK", 0)
                 | getattr(os, "O_BINARY", 0), dir_fd=parent_fd)
    try:
        opened = os.fstat(fd)
        if not os.path.samestat(opened, expected) or stat.S_IFMT(opened.st_mode) != stat.S_IFMT(expected.st_mode):
            raise ArchiveError("Source changed while preparing archive")
        yield fd
    finally:
        os.close(fd)


def copy_file(source, target, event):
    with open(source, "rb") as src, open(target, "xb") as out:
        while block := src.read(1 << 20):
            checked(event)
            out.write(block)
    shutil.copystat(source, target)


def copy_snapshot(name, parent_fd, expected, target, event, follow=False):
    with checked_handle(name, parent_fd, expected, os.O_RDONLY, follow) as fd, target.open("xb") as output:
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


_scratch_name = re.compile(r"^\.omafile-(?:7z|input|inside|repack|extract)-(\d+)-")
_scratch_live = set()
_scratch_lock = threading.Lock()


def _abandoned(entry):
    found = _scratch_name.match(entry.name)
    if not found or entry.name in _scratch_live:
        return False
    pid = int(found[1])
    if pid != os.getpid():
        try:
            os.kill(pid, 0)
            return False
        except ProcessLookupError:
            return True
        except OSError:
            return False
    try:
        return time.time() - entry.stat().st_mtime > 120
    except OSError:
        return False


def claim_scratch(parent, prefix):
    for entry in parent.iterdir():
        if _abandoned(entry):
            shutil.rmtree(entry, ignore_errors=True)
    made = tempfile.TemporaryDirectory(prefix=prefix + str(os.getpid()) + "-", dir=parent, ignore_cleanup_errors=True)
    made.omafile_tag = Path(made.name).name
    with _scratch_lock:
        _scratch_live.add(made.omafile_tag)
    return made


def release_scratch(made):
    tag = getattr(made, "omafile_tag", "")
    with _scratch_lock:
        _scratch_live.discard(tag)
    made.omafile_tag = ""
    made.cleanup()


@contextmanager
def scratch_dir(parent, prefix):
    made = claim_scratch(parent, prefix)
    try:
        yield made.name
    finally:
        release_scratch(made)


try:
    _PRCTL = ctypes.CDLL(None, use_errno=True).prctl
    _PRCTL.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    _PRCTL.restype = ctypes.c_int
except (OSError, AttributeError, TypeError):
    _PRCTL = None
PR_SET_PDEATHSIG = 1
_children = set()
_children_lock = threading.Lock()


def _orphan_guard(parent):
    def arm():
        if _PRCTL(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != parent:
            os._exit(127)
    return arm


def stop(proc):
    if proc.returncode is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            try:
                os.kill(proc.pid, signal.SIGKILL)
            except OSError:
                pass


@atexit.register
def stop_all():
    with _children_lock:
        for proc in _children:
            stop(proc)


def settle(proc, event):
    try:
        handle = os.pidfd_open(proc.pid)
    except (AttributeError, OSError):
        while proc.poll() is None:
            try:
                proc.wait(.15)
            except subprocess.TimeoutExpired:
                checked(event)
        return
    try:
        while not select.select([handle], [], [], .15)[0]:
            checked(event)
    finally:
        os.close(handle)


def environment():
    return {k: v for k, v in dict(PATH=os.defpath, LC_ALL="C.UTF-8", SYSTEMROOT=os.environ.get("SYSTEMROOT"),
                                  TZ=os.environ.get("TZ")).items() if v}


def run(exe, args, event, cwd=None, consume=None, limit=32 << 20, header_only=False, password="", recover=None, diagnostic=None, stdin=None, stdout=None, progress=None):
    checked(event)
    secret = password.encode("utf-8")
    if len(secret) > 1024 or any(c in secret for c in (0, 10, 13)):
        raise ArchiveError("Invalid archive password")
    guard = _orphan_guard(os.getpid()) if _PRCTL is not None and os.name == "posix" else None
    with subprocess.Popen([exe, *args], cwd=cwd, stdin=stdin if stdin is not None else subprocess.PIPE if secret else subprocess.DEVNULL,
                          stdout=stdout if stdout is not None else subprocess.DEVNULL if args[0] == "x" else subprocess.PIPE,
                          stderr=subprocess.PIPE, env=environment(), start_new_session=os.name == "posix",
                          preexec_fn=guard) as proc:
        with _children_lock:
            _children.add(proc)
        out, err, overflow, identified = bytearray(), bytearray(), threading.Event(), threading.Event()
        failures = []
        reported = [None]

        def report(chunk):
            found = None
            for scan in _PROGRESS.finditer(chunk):
                percent = int(scan[1])
                if percent <= 100:
                    found = (percent, (scan[3] or b"").decode("utf-8", "replace").strip())
            if found and found != reported[0]:
                reported[0] = found
                progress(found[0], found[1])

        def drain(pipe, buf, cap, stdout=False):
            try:
                with pipe:
                    if not stdout and diagnostic:
                        for raw in pipe:
                            buf.extend(raw[:max(0, cap - len(buf))])
                            diagnostic(raw.decode("utf-8", "replace").strip())
                        return
                    if stdout and consume is not None:
                        consume(pipe)
                        return
                    count = 0
                    while chunk := pipe.read1(65536):
                        count += len(chunk)
                        if not stdout:
                            buf.extend(chunk[:max(0, cap - len(buf))])
                            continue
                        if count > cap:
                            overflow.set()
                            stop(proc)
                            return
                        buf.extend(chunk)
                        if progress is not None:
                            try:
                                report(chunk)
                            except OSError:
                                pass
                        if stdout and header_only and (re.search(rb"\r?\n----------\r?\n", buf) or any(p.encode() in buf for p in PASSWORD_PROMPTS)):
                            identified.set()
                            stop(proc)
                            return
            except Exception as e:
                failures.append(e)
                stop(proc)

        threads = [threading.Thread(target=drain, args=(proc.stderr, err, 65536))]
        if proc.stdout is not None:
            threads.append(threading.Thread(target=drain, args=(proc.stdout, out, limit, True)))
        try:
            for thread in threads:
                thread.start()
            if secret:
                try:
                    proc.stdin.write((secret + b"\n") * 2)
                    proc.stdin.close()
                except BrokenPipeError:
                    pass
            settle(proc, event)
        finally:
            with _children_lock:
                stop(proc)
                _children.discard(proc)
            proc.wait()
            for thread in threads:
                if thread.ident is not None:
                    thread.join()
        if overflow.is_set():
            raise ArchiveError("7-Zip output exceeds the listing limit")
        if identified.is_set():
            return "archive"
        if proc.returncode and (err or not failures):
            message = err.decode("utf-8", "replace").strip() or "7-Zip exited with code %d" % proc.returncode
            if not recover or failures or not recover(proc.returncode, message):
                raise ArchiveError(clip(message, MESSAGE_CHARS))
        if failures:
            raise failures[0]
        return out.decode("utf-8") if out else ""


def formats(exe, event):
    readable, writable = set(), {}
    for line in run(exe, ["i", "-sccUTF-8"], event).splitlines():
        match = re.match(r"^\s*(?:\d+\s+)?([\w.+-]{12,})(?: [.a-z0-9]{5})?\s{2,}(\S+)\s+(.+)", line)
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
    return dict(extensions=sorted(readable), formats=writable, streams=sorted(writable.keys() & STREAM_TYPES))


STREAM_TYPES = {"gzip", "bzip2", "xz", "zstd", "lzma", "lzip"}
TAR_ALIASES = {".tgz", ".tbz", ".tbz2", ".txz", ".tzst", ".tlz"}


class ArchiveDirectory(dict):
    filtered = False
    ambiguous = False
    damaged = False


def special_entry(rec, mode, tar):
    if mode and mode[1] in "lbcps":
        return {"l": "symbolic link", "b": "block device", "c": "character device", "p": "FIFO", "s": "socket"}[mode[1]]
    if tar:
        flag = rec.get("Characteristics", "").partition(" ")[0]
        reason = {"1": "hard link", "2": "symbolic link", "3": "character device", "4": "block device", "6": "FIFO"}.get(flag)
        if reason:
            return reason
    for field in ("Symbolic Link", "Hard Link", "Alternate Stream", "Anti"):
        if rec.get(field, "") not in ("", "-"):
            return field.lower()
    for key in ("Device Major", "Device Minor"):
        number = rec.get(key)
        if number not in (None, "", "-", "0") and not re.fullmatch(r"(?:0[xX])?0+", number):
            return "device"
    return ""


BROWSE_ROWS = 100000
EXTRACT_ROWS = 250000
NAME_CHARS = 64 << 20


def listing(exe, path, event, password="", large=False, warn=None):
    before = stamp(path)
    rows = ArchiveDirectory()
    header = []
    notices = {}
    unaddressable = Tally()
    duplicates = Tally()
    limit = EXTRACT_ROWS if large else BROWSE_ROWS
    size = 0

    def grow(name):
        nonlocal size
        size += len(name)
        if len(rows) >= limit or size > NAME_CHARS:
            raise ArchiveError("Too many archive members to " + ("extract" if large else "browse or edit"))

    def read(pipe):
        rec = {}
        body = False
        diagnostic = False
        while raw := pipe.readline(1 << 20):
            if not raw.endswith(b"\n") and len(raw) == 1 << 20:
                raise ArchiveError("Archive metadata line is too long")
            line = raw.decode("utf-8").rstrip("\r\n")
            if not body:
                if line == "----------":
                    body = True
                elif line in ("WARNINGS:", "ERRORS:"):
                    diagnostic = True
                    if line == "ERRORS:":
                        rows.damaged = True
                elif diagnostic and line and " = " not in line:
                    notices[line] = True
                elif line.startswith(("Type = ", "Volumes = ", "Multi-Volume = ")) or any(p in line for p in PASSWORD_PROMPTS):
                    header.append(line)
                    diagnostic = False
                else:
                    diagnostic = False
            elif not line:
                if rec:
                    record(rec)
                    rec = {}
            else:
                key, eq, val = line.partition(" = ")
                if not eq and re.fullmatch(r"(?:Warnings|Errors): \d+", line):
                    continue
                if not eq or key in rec:
                    raise ArchiveError("Ambiguous multiline archive metadata")
                rec[key] = val
        if rec:
            record(rec)
        if not body:
            raise ArchiveError("7-Zip did not return an archive directory")

    def record(rec):
        if not rec.get("Path") and not rows and any(line.startswith("Type = ") and line[7:].lower() in STREAM_TYPES for line in header):
            rec["Path"] = (path.stem if path.suffix else path.name + "~") + (".tar" if path.suffix.lower() in TAR_ALIASES else "")
        if "Path" not in rec:
            raise ArchiveError("Invalid archive directory")
        attrs = rec.get("Attributes", "")
        directory = rec.get("Folder") == "+" or attrs.startswith("D") or bool(re.search(r"(?:^| )d[rwx-]{9}", attrs))
        stored = rec["Path"].replace(os.sep, "/")
        name = stored
        while name.startswith("./"):
            name = name[2:]
        if directory and name in ("", "."):
            return
        try:
            member(name)
        except ArchiveError:
            if not warn:
                raise
            unaddressable.add(name)
            rows.filtered = True
            return
        mode = re.search(r"(?:^| )([-0dlbcps])([rwxStTs-]{9})(?:$| )", attrs + " " + rec.get("Mode", ""))
        reason = special_entry(rec, mode, "Type = tar" in header)
        if name in rows:
            if warn is None:
                raise ArchiveError("Archive contains duplicate member names")
            duplicates.add(name)
            rows.ambiguous = True
            if reason or rows[name]["folder"] != directory:
                rows[name]["special"] = True
                rows[name]["skipReason"] = "conflicting member types"
            return
        grow(name)
        rows[name] = dict(folder=directory, special=bool(reason), encrypted=rec.get("Encrypted") == "+")
        if reason:
            rows[name]["skipReason"] = reason
        if rows.damaged:
            rows[name].update(crc=rec.get("CRC", ""), size=int(rec["Size"]) if rec.get("Size") else None)
        if not large:
            rows[name].update(path=name, size=int(rec["Size"]) if rec.get("Size") else None,
                              packed=rec.get("Packed Size", ""), modified=rec.get("Modified", ""),
                              method=rec.get("Method", ""), crc=rec.get("CRC", ""))
            if mode:
                rows[name]["permissions"] = sum(1 << (8-i) for i,c in enumerate(mode[2]) if c not in "-ST")
        if name != stored:
            rows[name]["stored"] = stored
    def recover(code, message):
        if not warn:
            return False
        if (code == 2 and rows and rows.damaged and notices and not unaddressable.count and not duplicates.count
                and set(notices) <= {"Unexpected end of archive", "Headers Error"}):
            return message == "7-Zip exited with code 2" or all(s.strip() in ("", "ERRORS:", *notices) for s in message.splitlines())
        if code != 1:
            return False
        notices[message] = True
        return True
    run(exe, ["l", "-slt", "-spd", "-sccUTF-8", "--", str(path)], event, password=password, consume=read, recover=recover)
    if warn:
        for message in notices:
            warn(message)
        if unaddressable.count:
            warn("Skipping name 7-Zip cannot address (%d): %s" % (unaddressable.count, sample_names(unaddressable.names, unaddressable.count)))
        if duplicates.count:
            warn("Duplicate members, keeping the first (%d): %s" % (duplicates.count, sample_names(duplicates.names, duplicates.count)))
    header = "\n".join(header)
    kind = re.search(r"^Type = (.+)$", header, re.M)
    if not kind:
        raise ArchiveError("7-Zip did not return an archive type")
    for name in tuple(rows):
        checked(event)
        for parent in parents(name):
            if parent in rows:
                break
            grow(parent)
            rows[parent] = dict(path=parent, folder=True, implicit=True)
    for name in sorted(rows, key=lambda n: n.count("/")):
        checked(event)
        parent = rows.get(name.rpartition("/")[0])
        if parent and (not parent["folder"] or parent.get("special")):
            if warn is None:
                raise ArchiveError("Conflicting directory entries in archive")
            parent["special"] = True
            parent.setdefault("skipReason", "conflicting member types")
            rows[name].update(special=True, skipReason="unsafe parent directory")
    if stamp(path) != before:
        raise ArchiveError("Archive changed while reading; reopen it")
    multipart = bool(re.search(r"^(?:Volumes = (?!1$)\d+|Multi-Volume = \+)$", header, re.M))
    protected = any(p in header for p in PASSWORD_PROMPTS) or any(r.get("encrypted") for r in rows.values())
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
        if kind == "zip" and req.get("aes", True) is not False:
            flags.append("-mem=AES256")
    return flags


def selected(rows, names, prefix, event):
    if prefix:
        member(prefix)
    if names is None:
        return [n for n in rows if not prefix or n.startswith(prefix + "/")]
    roots = set(names)
    if not roots or not roots <= rows.keys() or any(prefix and not n.startswith(prefix + "/") for n in roots):
        raise ArchiveError("Select members in the current archive folder")
    if all(not rows[n]["folder"] for n in roots):
        return list(dict.fromkeys(names))
    ordered = sorted(rows)
    chosen = set(roots)
    for root in roots:
        head = root + "/"
        for i in range(bisect.bisect_left(ordered, head), len(ordered)):
            if not ordered[i].startswith(head):
                break
            if not i % 4096:
                checked(event)
            chosen.add(ordered[i])
    checked(event)
    return [n for n in rows if n in chosen]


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


def thread_switch(value):
    if value in (None, "", 0, "0"):
        return "-mmt=on"
    if not str(value).isascii() or not str(value).isdecimal() or not 1 <= int(value) <= 256:
        raise ArchiveError("Invalid extraction thread count")
    return "-mmt=" + str(int(value))


INSIDE_RESERVE = 64 << 20
TRAILING_DATA = ("ERROR: There are some data after the end of the payload data", "ERROR: There are data after the end of archive")


def staging_budget(folder):
    info = os.statvfs(folder)
    free = info.f_bavail * info.f_frsize
    total = info.f_blocks * info.f_frsize
    return max(0, free - max(INSIDE_RESERVE, total // 10))


def unpack_one(exe, source, rows, name, target, event, threads, password, budget):
    row = rows[name]
    declared = row.get("size")
    too_large = ArchiveError("Too large to open inside: %s unpacks to more than the %s free for it"
                             % (shown(name), format_bytes(budget)))
    if declared is not None and declared > budget:
        raise too_large
    cap = budget if declared is None else declared
    target.parent.mkdir(parents=True, exist_ok=True)
    selectors = target.parent / (".omafile-member-%s" % os.urandom(6).hex())
    with selectors.open("x", encoding="utf-8", newline="\n") as f:
        f.write(list_line(row.get("stored", name)))
    over = [False]
    written = [0]
    out_fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)

    def consume(pipe):
        with os.fdopen(out_fd, "wb") as out:
            while chunk := pipe.read1(1 << 20):
                written[0] += len(chunk)
                if written[0] > cap:
                    over[0] = True
                    raise too_large
                out.write(chunk)

    notes = {"seen": False, "bad": False}

    def diagnostic(line):
        if not line:
            return
        category = line.partition(" : ")[0]
        if category in TRAILING_DATA or category.upper().startswith("WARNING"):
            notes["seen"] = True
        else:
            notes["bad"] = True

    def recover(code, message):
        return code in (1, 2) and not notes["bad"] and not over[0] and (code == 1 or notes["seen"])

    args = ["e", "-so", "-y", "-bb0", "-bsp0", "-spd", "-ssc", "-sccUTF-8", "-scsUTF-8", threads,
            str(source), "@" + selectors.name]
    try:
        run(exe, args, event, cwd=target.parent, consume=consume, password=password,
            recover=recover, diagnostic=diagnostic)
    except BaseException:
        target.unlink(missing_ok=True)
        if over[0]:
            raise too_large from None
        raise
    finally:
        selectors.unlink(missing_ok=True)
    if (declared is not None or row.get("crc")) and not intact(target, written[0], row, event):
        target.unlink(missing_ok=True)
        raise ArchiveError("%s did not unpack cleanly" % shown(name))


def format_bytes(count):
    for unit in ("bytes", "KB", "MB", "GB"):
        if count < 1024 or unit == "GB":
            return "%d %s" % (count, unit) if unit == "bytes" else "%.1f %s" % (count, unit)
        count /= 1024


def unpack(exe, source, rows, names, root, event, threads, password, warn=None):
    root.mkdir()
    if not names:
        return set()
    skipped = {n: rows[n]["skipReason"] for n in names if rows[n].get("special")}
    with tempfile.NamedTemporaryFile(prefix="Case-", dir=root.parent) as probe:
        insensitive = Path(probe.name).with_name(Path(probe.name).name.swapcase()).exists()
    if insensitive:
        spelling = {}
        for n in sorted(names):
            checked(event)
            for part in (*reversed(tuple(parents(n))), n):
                if spelling.setdefault(part.casefold(), part) != part:
                    skipped.setdefault(n, "conflicting spelling")
                    break
    if skipped:
        groups = {}
        for n, reason in skipped.items():
            groups.setdefault(reason, []).append(n)
        message = "\n".join("Skipping %s (%d): %s" % (reason, len(group), sample_names(group)) for reason, group in groups.items())
        if not warn:
            raise ArchiveError(message)
        warn(message)
        names = [n for n in names if n not in skipped]
        if not names:
            return set()
    filtered = skipped or getattr(rows, "filtered", False)
    subset = bool(filtered) or len(names) != len(rows)
    expected = set(names)
    if subset:
        walked = set()
        for name in names:
            checked(event)
            for parent in parents(name):
                if parent in walked:
                    break
                walked.add(parent)
        expected |= walked
    args = ["x", "-y", "-aos", "-bb0", "-bso0", "-bsp0", "-spd", "-ssc", "-sccUTF-8", "-scsUTF-8", threads, "-o" + root.name, str(source)]
    if subset:
        selectors = root.with_suffix(".members")
        chosen_dirs = {n for n in names if rows[n]["folder"] and not rows[n].get("implicit") and "stored" not in rows[n]} if not filtered else set()
        with selectors.open("x", encoding="utf-8", newline="\n") as f:
            for name in names:
                checked(event)
                if rows[name].get("implicit") or (filtered and rows[name]["folder"]):
                    continue
                if "stored" in rows[name] or not any(p in chosen_dirs for p in parents(name)):
                    f.write(list_line(rows[name].get("stored", name)))
        args.append("@" + selectors.name)
    if skipped:
        exclude = root.with_suffix(".excluded")
        with exclude.open("x", encoding="utf-8", newline="\n") as f:
            for name in sorted(skipped):
                f.write(list_line(rows[name].get("stored", name)))
        args.append("-x@" + exclude.name)
    failed = set()
    diagnostics = {}
    unknown = False
    def diagnostic(line):
        nonlocal unknown
        if not line:
            return
        if rows.damaged and line in ("ERRORS:", "Unexpected end of archive", "Headers Error"):
            if line != "ERRORS:":
                diagnostics.setdefault(line, [1, [line]])
            return
        category, sep, stored = line.partition(" : ")
        if category.startswith("ERROR: "):
            if category not in ("ERROR: There are some data after the end of the payload data", "ERROR: There are data after the end of archive"):
                name = stored.replace(os.sep, "/").removeprefix("./")
                if sep and name in expected and not rows[name]["folder"]:
                    failed.add(name)
                else:
                    unknown = True
        elif not category.upper().startswith("WARNING"):
            unknown = True
        record = diagnostics.setdefault(clip(category, 200), [0, []])
        record[0] += 1
        if len(record[1]) < 3:
            record[1].append(clip(line, 300))

    def recover(code, message):
        if not warn or code not in (1, 2) or (code == 2 and (unknown or not diagnostics)):
            return False
        for count, examples in diagnostics.values():
            warn("\n".join(examples) + (" (+%d more)" % (count - len(examples)) if count > len(examples) else ""))
        if not diagnostics:
            warn(message)
        return True
    if not filtered or selectors.stat().st_size:
        run(exe, args, event, cwd=root.parent, password=password, recover=recover, diagnostic=diagnostic)
    extracted = set()
    unverified = []
    def inspect(folder, prefix):
        with os.scandir(folder) as entries:
            for entry in entries:
                checked(event)
                name = prefix + entry.name
                info = os.lstat(entry.path) if os.name == "nt" else entry.stat(follow_symlinks=False)
                directory = stat.S_ISDIR(info.st_mode)
                if (name not in expected or directory != rows[name]["folder"]
                        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                        or not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1)):
                    raise ArchiveError("Unexpected extracted member: " + name)
                expected.remove(name)
                if (not directory and rows.damaged and name not in failed
                        and not intact(entry.path, info.st_size, rows[name], event)):
                    failed.add(name)
                    unverified.append(name)
                if name in failed:
                    os.unlink(entry.path)
                    continue
                extracted.add(name)
                if info.st_mode & 0o7000:
                    os.chmod(entry.path, info.st_mode & 0o777)
                if directory:
                    inspect(entry.path, name + "/")
    inspect(root, "")
    if unverified and warn:
        warn("Skipping unverified member (%d): %s" % (len(unverified), sample_names(unverified)))
    if filtered:
        for name in sorted(expected.copy()):
            if rows[name]["folder"]:
                (root / name).mkdir(parents=True, exist_ok=True)
                extracted.add(name)
                expected.remove(name)
    if expected - failed:
        message = "7-Zip did not extract: " + sample_names(expected - failed)
        if not warn:
            raise ArchiveError(message)
        warn(message)
    return extracted


def intact(path, size, row, event):
    expected = row.get("size")
    crc = row.get("crc")
    if expected is not None and size != expected:
        return False
    if not crc:
        return expected is not None
    value = 0
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            checked(event)
            value = zlib.crc32(chunk, value)
    return "%08X" % value == crc.upper()


def list_line(name):
    return '"' + name + '"\n'


def clip(text, limit):
    text = str(text)
    return text if len(text) <= limit else text[:limit] + "…"


def shown(name):
    if not name.isprintable():
        name = name.encode("unicode_escape", "backslashreplace").decode("ascii", "replace")
    return name if len(name) <= 100 else name[:48] + "…" + name[-48:]


class Tally:
    def __init__(self):
        self.count = 0
        self.names = []

    def add(self, name):
        self.count += 1
        if len(self.names) < 64:
            self.names.append(name)


def sample_names(names, total=None):
    total = len(names) if total is None else total
    first = sorted(names)[:8]
    return ", ".join(map(shown, first)) + (" (+%d more)" % (total - len(first)) if total > len(first) else "")


def wrapped_tar(archive, payload):
    if archive.suffix.lower() in TAR_ALIASES or Path(archive.stem).suffix.lower() == ".tar" or payload.suffix.lower() == ".tar":
        return True
    with payload.open("rb") as f:
        header = f.read(512)
    try:
        TarInfo.frombuf(header, "utf-8", "surrogateescape")
        return True
    except HeaderError:
        return False


def edit(exe, path, version, kind, event, update):
    with scratch_dir(path.parent, ".omafile-7z-") as d:
        working = Path(d) / ("edit." + kind)
        if version is not None:
            if stamp(path) != version:
                raise ArchiveError("Archive changed; original left untouched")
            original = path.lstat()
            copy_snapshot(path, None, original, working, event)
        update(working)
        checked(event)
        if version is None:
            os.link(working, path)
        elif stamp(path) == version:
            os.chmod(working, stat.S_IMODE(original.st_mode) & 0o777)
            os.replace(working, path)
        else:
            raise ArchiveError("Archive changed; original left untouched")


def compress_tar(exe, stage, output, inner_name, codec, req, event):
    options = opts(codec, req)
    read_fd, write_fd = os.pipe()
    errors = []
    def tar():
        try:
            with os.fdopen(write_fd, "wb") as sink:
                run(exe, ["a", "-ttar", "-so", "-spd", "-ssc", "--", str(output.parent / "input.tar"), "."],
                    event, cwd=stage, stdout=sink)
        except Exception as exc:
            errors.append(exc)
    producer = threading.Thread(target=tar)
    with os.fdopen(read_fd, "rb") as source:
        producer.start()
        try:
            run(exe, ["a", "-sae", "-si" + inner_name, *options, "-w" + str(output.parent), "-spd", "--", str(output)],
                event, stdin=source)
        finally:
            source.close()
            producer.join()
    if errors:
        raise errors[0]


def remove_members(exe, working, names, event, rows):
    if not names:
        return
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=working.parent, delete=False) as f:
        f.writelines(list_line(rows[n].get("stored", member(n))) for n in names)
    run(exe, ["d", "-w" + str(working.parent), "-spd", "-ssc", "-scsUTF-8", str(working), "@" + f.name], event)


_cache_lock = threading.Lock()
_directory = None
PAGE_SIZE = 256


def release(path):
    global _directory
    with _cache_lock:
        if _directory and str(_directory[0]) == path:
            _directory = None


def root_index(exe, path, password, event, warn):
    global _directory
    before = stamp(path)
    with _cache_lock:
        index = _directory[1] if not password and _directory and _directory[0] == path and _directory[1][2] == before else None
    if index is None:
        notices = []
        index = listing(exe, path, event, password, warn=notices.append)
        for message in notices:
            warn(message)
        checked(event)
        if not notices and not password and not index[4] and len(index[1]) <= 20000:
            with _cache_lock:
                _directory = (path, index)
    return index


def directory_page(exe, path, req, event, warn, layer):
    password = req.get("password", "")
    index = read_index(exe, path, event, password, False, warn, layer) if layer else root_index(exe, path, password, event, warn)
    kind, rows, version, multi, protected = index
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
                pages=last+1, total=total, multipart=multi, protected=protected,
                identity=identity(layer.version if layer else version))


WARNING_LIMIT = 50
WARNING_CHARS = 16384
MESSAGE_CHARS = 2048


def retained(result, err):
    result["sourceRetained"] = True
    result["warnings"] = result.get("warnings", []) + ["Archive left unchanged: " + clip(err, MESSAGE_CHARS)]
    return result


def process(exe, req, event, conflict, deliver, confirm=None, progress=None):
    from sevenzip_layers import dispatch
    seen = set()
    kept = []
    size = dropped = 0
    def keep(message):
        nonlocal size, dropped
        if len(kept) < WARNING_LIMIT and size + len(message) <= WARNING_CHARS:
            kept.append(message)
            size += len(message)
        else:
            dropped += 1
    def warn(message):
        checked(event)
        message = clip(message, MESSAGE_CHARS)
        if message in seen:
            return
        if len(seen) < 4096:
            seen.add(message)
        if req["action"] != "list":
            if confirm is None:
                raise ArchiveError(message)
            if not confirm(message):
                raise ArchiveError("Cancelled")
        keep(message)
    result = dispatch(exe, req, event, conflict, deliver, warn, progress)
    for message in result.pop("warnings", []):
        keep(clip(message, MESSAGE_CHARS))
    if dropped:
        kept.append("(+%d more warnings)" % dropped)
    if kept:
        result["warnings"] = kept
    return result


def read_index(exe, path, event, password, large, warn, layer):
    if layer is None or password:
        return listing(exe, path, event, password, large=large, warn=warn)
    index = layer.index
    if index is not None and index[2] == stamp(path):
        return index
    if large:
        return listing(exe, path, event, large=True, warn=warn)
    notices = []
    index = listing(exe, path, event, warn=notices.append)
    for message in notices:
        warn(message)
    if not notices and not index[4] and not index[1].damaged:
        layer.index = index
    return index


def process_at(exe, req, event, conflict, deliver, warn, original, layer=None, progress=None):
    action = req["action"]
    if action == "probe":
        return formats(exe, event)
    path = Path(req["path"])
    if not path.is_absolute():
        raise ArchiveError("Choose an absolute archive path")
    if action == "list":
        return directory_page(exe, path, req, event, warn, layer)
    if action == "identify":
        stamp(path)
        try:
            recognized = run(exe, ["l","-slt","-spd","-sccUTF-8","--",str(path)], event, header_only=True, limit=1<<20)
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
        kind, rows, version, multi, protected = read_index(exe, path, event, req.get("password", ""), action in ("extract", "move"), warn if action in ("list", "extract", "move") else None, layer)
    if action in ("add", "move"):
        require_identity(req, version)
    writing = action in ("create", "add", "move")
    writable = formats(exe, event)["formats"] if writing else {}
    codec = req.get("compression", "")
    if codec and (not create or kind != "tar" or codec not in STREAM_TYPES or codec not in writable):
        raise ArchiveError("Choose a writable TAR compression format")
    if writing and (multi or kind not in writable):
        raise ArchiveError("This archive format is read-only")
    if writing and protected:
        raise ArchiveError("Protected archives are read-only; extract or copy members instead")
    if writing and not create and kind not in ("7z", "zip", "tar", "wim"):
        raise ArchiveError("Single-stream formats cannot be edited in place")
    prefix = member(req["folder"]) if req.get("folder") else ""
    if prefix and not rows.get(prefix, {}).get("folder"):
        raise ArchiveError("Archive folder no longer exists")
    if action in ("extract", "move"):
        tar_mode = req.get("tarMode", "contents")
        if tar_mode not in ("file", "contents"):
            raise ArchiveError("Choose the TAR file or its contents")
        dest = Path(req["dest"])
        if not dest.is_absolute() or not dest.is_dir():
            raise ArchiveError("Choose an existing destination folder")
        names = selected(rows, req.get("members"), prefix, event)
        if action == "move" and not req.get("members"):
            raise ArchiveError("Select members to move")
        threads = thread_switch(req.get("threads"))
        password = req.get("password", "")
        with scratch_dir(dest, ".omafile-extract-") as tmp:
            work = Path(tmp)
            stage = work / "files"
            extracted = unpack(exe, path, rows, names, stage, event, threads, password, warn)
            complete = not (rows.filtered or rows.ambiguous or rows.damaged) and all(n in extracted for n in names)
            if action == "extract" and tar_mode == "contents" and req.get("members") is None and not prefix and kind in STREAM_TYPES:
                payloads = [stage / n for n in extracted if not rows[n]["folder"]]
                if len(payloads) == 1 and wrapped_tar(path, payloads[0]):
                    payload = payloads[0]
                    inner, rows, *_ = listing(exe, payload, event, large=True, warn=warn)
                    if inner != "tar":
                        raise ArchiveError("Compressed stream does not contain a TAR archive")
                    stage = work / "contents"
                    names = list(rows)
                    unpack(exe, payload, rows, names, stage, event, threads, "", warn)
                    payload.unlink()
            if stamp(path) != version:
                raise ArchiveError("Archive changed during extraction")
            checked(event)
            if req.get("members") is None:
                outputs = list((stage / prefix).iterdir()) if (stage / prefix).is_dir() else []
            else:
                picked = set(req["members"])
                outputs = [stage / n for n in dict.fromkeys(req["members"])
                           if not any(p in picked for p in parents(n)) and os.path.lexists(stage / n)]
            archive = path.resolve()
            private = work.resolve()
            for item in outputs:
                head = (dest / item.name).resolve()
                if archive.is_relative_to(head) or private.is_relative_to(head) or original.resolve().is_relative_to(head):
                    raise ArchiveError("Choose another destination; a member would overwrite the archive")
            result = deliver(outputs, dest) if outputs else {"nothingExtracted": True}
            if action == "move" and (not complete or result.get("errors")):
                result["sourceRetained"] = True
            elif action == "move":
                try:
                    gone = set()
                    for n in names:
                        checked(event)
                        if not still_present(stage / n):
                            gone.add(n)
                    remove = []
                    for n in gone:
                        checked(event)
                        if not rows[n].get("implicit") and not any(p in gone and not rows[p].get("implicit") for p in parents(n)):
                            remove.append(n)
                    if remove:
                        def remove_copied(w):
                            remove_members(exe, w, remove, event, rows)
                            remaining = listing(exe, w, event, large=True)[1]
                            expected = {n for n in rows if not rows[n].get("implicit") and n not in gone}
                            if expected != {n for n in remaining if not remaining[n].get("implicit")}:
                                raise ArchiveError("7-Zip changed unexpected members")
                        edit(exe, path, version, kind, event, remove_copied)
                except (ValueError, OSError) as err:
                    retained(result, err)
            return result
    if action not in ("create", "add"):
        raise ArchiveError("Unknown archive action")
    sources = [Path(s) for s in req.get("sources", [])]
    if not sources or any(not s.is_absolute() for s in sources):
        raise ArchiveError("Choose files or folders to add")
    if kind in STREAM_TYPES and (len(sources) != 1 or not sources[0].is_file()):
        raise ArchiveError("This format stores one file; choose 7z, zip or tar for a folder")
    exists = dict((n, r["folder"]) for n, r in rows.items())
    removed, skipped, omitted = set(), 0, {}
    with scratch_dir(path.parent, ".omafile-input-") as tmp:
        stage = Path(tmp)
        def place(src, name, parent_fd=None, chosen=False):
            nonlocal skipped
            checked(event)
            source = src if parent_fd is None else src.name
            entry = os.stat(source, dir_fd=parent_fd, follow_symlinks=False)
            link = stat.S_ISLNK(entry.st_mode)
            s = entry
            if link and chosen:
                try:
                    s = os.stat(source, dir_fd=parent_fd)
                except OSError:
                    raise ArchiveError("That link has no target: " + str(src))
            folder = stat.S_ISDIR(s.st_mode)
            if not folder and not stat.S_ISREG(s.st_mode):
                if chosen:
                    raise ArchiveError("Cannot add a special file: " + str(src))
                skipped += 1
                omitted.setdefault("link" if link else "special file", []).append(name)
                return
            try:
                member(name)
            except ArchiveError:
                if chosen:
                    raise
                skipped += 1
                omitted.setdefault("name 7-Zip cannot address",
                                   []).append(name if name.isprintable() else name.encode("unicode_escape").decode())
                return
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
                    with checked_handle(source, parent_fd, s, os.O_RDONLY | os.O_DIRECTORY, link) as fd:
                        for child in sorted(os.listdir(fd)):
                            place(src / child, name + "/" + child, fd, False)
                else:
                    for child in sorted(src.iterdir()):
                        place(child, name + "/" + child.name, None, False)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                if link:
                    copy_snapshot(source, parent_fd, s, target, event, follow=True)
                else:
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
            place(src, (prefix + "/" if prefix else "") + src.name, None, True)
        for reason, names in sorted(omitted.items()):
            warn("Skipping %s (%d): %s" % (reason, len(names), sample_names(names)))
        if not any(stage.iterdir()):
            return dict(skipped=skipped)
        def write(w):
            if codec:
                inner = path.stem if path.stem.lower().endswith(".tar") else path.stem + ".tar"
                compress_tar(exe, stage, w, member(inner), codec, req, event)
                return
            remove_members(exe, w, [n for n in removed if not rows[n].get("implicit") and not any(p in removed and not rows[p].get("implicit") for p in parents(n))], event, rows)
            options = opts(kind, req) if create else ["-t" + kind]
            shown = ["-bsp1"] if progress else []
            run(exe, ["a", "-w" + str(w.parent), *options, *shown, "-spd", "-ssc", "--", str(w), "."], event, cwd=stage,
                password=req.get("password","") if create else "", progress=progress)
            if not create:
                updated = listing(exe, w, event)[1]
                if set(updated) != set(exists):
                    raise ArchiveError("7-Zip changed unexpected members; original archive retained")
        edit(exe, path, version, kind, event, write)
    return dict(skipped=skipped)
