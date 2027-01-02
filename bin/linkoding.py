import ctypes
import ipaddress
import json
import os
from pathlib import Path
import resource
import signal
import stat
import subprocess
import threading
import time
from urllib.parse import urlsplit

WORKER = Path(__file__).resolve().parent / "linkoding" / "worker.cjs"
CAP = 1_000_000
SOURCE_CAP = 16_000_000
LIMIT = 15
CPU_LIMIT = 60
MEMORY_STOPS = (1024, 1536, 2048, 3072, 4096)
DEFAULT_MEMORY_MB = MEMORY_STOPS[0]
SHARED_MEMORY = MEMORY_STOPS[-1] << 20
MEMORY_SIGNS = ("out of memory", "MemoryExhaustion", "Check failed: (result.ptr) != nullptr", "Allocation failed",
                "Array buffer allocation failed", "Cannot allocate memory", "bad_alloc")
OVERSIZE = "!oversize"
PR_SET_PDEATHSIG = 1
LIBC = ctypes.CDLL(None, use_errno=True)


class Pool:
    def __init__(self, workers, memory):
        self.changed = threading.Condition()
        self.workers = workers
        self.memory = memory

    def acquire(self, memory, timeout):
        with self.changed:
            if not self.changed.wait_for(lambda: self.workers > 0 and self.memory >= memory, timeout):
                return False
            self.workers -= 1
            self.memory -= memory
            return True

    def release(self, memory):
        with self.changed:
            self.workers += 1
            self.memory += memory
            self.changed.notify_all()


POOL = Pool(2, SHARED_MEMORY)


def loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def base(value, default=""):
    value = str(value or "").strip().rstrip("/") or default
    if not value:
        raise ValueError("Set the viewer URL in Settings > Linkoder")
    url = value if "://" in value else "https://" + value
    parts = urlsplit(url)
    if (len(url) > 4096 or parts.scheme not in ("https", "http") or not parts.hostname or parts.username is not None
            or parts.password is not None or any(c.isspace() or ord(c) < 32 or c in "\\?#" for c in url)):
        raise ValueError("Enter a host and optional path, without a query or fragment")
    _ = parts.port
    if parts.scheme == "http" and not loopback(parts.hostname):
        raise ValueError("Use https, plain http only works for localhost")
    return url + "/"


def oversize(code):
    return code == OVERSIZE or len(code.encode("utf-8")) > CAP


def dispatch(mode, version, attempt):
    note = ""
    try:
        if mode == "make":
            code = attempt({"make": True})
        else:
            primary = {mode: True, "version": version}
            try:
                code = attempt(primary)
            except InterruptedError:
                raise
            except subprocess.TimeoutExpired:
                if version == 4:
                    raise
                code = attempt(dict(primary, version=4))
                note = "v%d took too long, so v4 was used" % version
            except (OSError, RuntimeError):
                code = attempt(primary)
            else:
                if oversize(code):
                    code = attempt(dict(primary, version=3, b64Src=True))
                    note = "v%d was too long, so %s was used" % (
                        version, "a Make link" if code.startswith("#share:") else "v3 base64")
    except subprocess.TimeoutExpired:
        raise ValueError("Encoding took longer than %d seconds" % LIMIT) from None
    if oversize(code):
        raise ValueError("Encoded link exceeds 1,000,000 bytes")
    if not code.startswith("#") or "\n" in code:
        raise ValueError("Encoder did not return a fragment")
    return code, note


def check_cancelled(event):
    if event.is_set():
        raise InterruptedError("Link encoding cancelled")


def trusted_runtime(trusted):
    for name in ("bun", "node"):
        try:
            return trusted(name)
        except OSError:
            continue
    owners = {0, os.geteuid()}
    def resolve(path, hops=0):
        if hops > 40 or not path.is_absolute() or ".." in path.parts:
            return None
        current = Path("/")
        for i, part in enumerate(path.parts[1:], 2):
            current /= part
            info = current.lstat()
            if info.st_uid not in owners:
                return None
            if stat.S_ISLNK(info.st_mode):
                target = os.readlink(current)
                return resolve(Path(os.path.normpath(current.parent / target)).joinpath(*path.parts[i:]), hops + 1)
            if info.st_mode & 0o022:
                return None
        return current if current.is_file() and os.access(current, os.X_OK) else None
    for folder in os.get_exec_path():
        for name in ("bun", "node"):
            entry = Path(folder) / name
            try:
                if resolve(entry):
                    return str(entry)
            except OSError:
                continue
    raise ValueError("Install Bun or Node.js to use Linkoder")


def memory_boundary(req):
    value = req.get("memoryMB", DEFAULT_MEMORY_MB)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or value not in MEMORY_STOPS:
        value = DEFAULT_MEMORY_MB
    return value << 20


def confine(parent, memory):
    prctl = LIBC.prctl
    option, kill, zero = ctypes.c_int(PR_SET_PDEATHSIG), ctypes.c_ulong(signal.SIGKILL), ctypes.c_ulong(0)
    limit = (CPU_LIMIT, CPU_LIMIT)
    data = (memory, memory)
    def setup():
        resource.setrlimit(resource.RLIMIT_CPU, limit)
        resource.setrlimit(resource.RLIMIT_DATA, data)
        if prctl(option, kill, zero, zero, zero) != 0 or os.getppid() != parent:
            os._exit(127)
    return setup


def stop(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        proc.kill()
    proc.wait()


def encode(req, env, runtime, fd, event):
    variant, mode = req.get("variant"), req.get("mode")
    if mode not in ("safe", "rich", "make") or variant not in ("v1","v2","v3","v4"):
        raise ValueError("Select a Linkoder mode and version")
    link = base(req.get("linkBase"))
    make = base(req.get("makeBase"))
    if os.fstat(fd).st_size > SOURCE_CAP:
        raise ValueError("Linkoder only links files up to %d MB" % (SOURCE_CAP // 1_000_000))
    memory = memory_boundary(req)
    def attempt(flags):
        check_cancelled(event)
        job = dict(flags, path="/proc/self/fd/%d" % fd, name=os.path.basename(req["path"]), makeBase=make)
        with subprocess.Popen([runtime, str(WORKER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, cwd=WORKER.parent, env=env, pass_fds=(fd,),
                              start_new_session=True, preexec_fn=confine(os.getpid(), memory)) as proc:
            deadline = time.monotonic() + LIMIT
            data = json.dumps(job).encode("ascii")
            try:
                while True:
                    check_cancelled(event)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(proc.args, LIMIT)
                    try:
                        output, err = proc.communicate(data, timeout=min(remaining, 0.25))
                        break
                    except subprocess.TimeoutExpired:
                        data = None
            finally:
                if proc.poll() is None:
                    stop(proc)
            if proc.returncode:
                text = err.decode("utf-8", "replace")
                if any(sign in text for sign in MEMORY_SIGNS):
                    raise RuntimeError("This file needs more than the %d MB of memory Linkoder may use" % (memory >> 20))
                raise RuntimeError(text.strip()[:1000] or "Encoder failed")
            return output.decode("utf-8").rstrip("\n")
    deadline = time.monotonic() + LIMIT
    while not POOL.acquire(memory, 0.25):
        check_cancelled(event)
        if time.monotonic() >= deadline:
            raise ValueError("Linkoder is busy with other files; try again")
    try:
        code, note = dispatch(mode, int(variant[1]), attempt)
    finally:
        POOL.release(memory)
    return code, (make if code.startswith("#share:") else link) + code, note


def deliver(code, url, fragment, copy):
    if fragment or len(url.encode("utf-8")) > 120000:
        copy(code if fragment else url)
        return {"copied": "fragment" if fragment else "url"}
    return {"url": url}
