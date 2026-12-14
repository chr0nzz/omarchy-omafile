import hashlib
import importlib.machinery
import json
import os
import queue
import shlex
import shutil
import signal
import stat
import struct
import pwd
import grp
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import zipfile
import zlib
from unittest import mock

HELPER_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin", "omafile-helper")

class Helper:
    def __init__(self, env=None, overrides=None):
        full_env = dict(os.environ)
        if env:
            full_env.update(env)
        self.proc = subprocess.Popen(
            [sys.executable, os.path.join(os.path.dirname(__file__), "helper_runner.py"),
             json.dumps(overrides or {})],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", bufsize=1, env=full_env,
        )
        self.q = queue.Queue()
        self.stash = {}
        self.stderr_lines = []
        self.reader = threading.Thread(target=self._read_loop, daemon=True)
        self.reader.start()
        self.err_reader = threading.Thread(target=self._read_err_loop, daemon=True)
        self.err_reader.start()

    def _read_loop(self):
        try:
            for line in self.proc.stdout:
                line = line.rstrip("\n")
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                self.q.put(obj)
        except (ValueError, OSError):
            pass

    def _read_err_loop(self):
        try:
            for line in self.proc.stderr:
                self.stderr_lines.append(line)
        except (ValueError, OSError):
            pass

    def send(self, req):
        self.proc.stdin.write(json.dumps(req, ensure_ascii=True) + "\n")
        self.proc.stdin.flush()

    def send_raw(self, line):
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def collect_until(self, req_id, timeout=8):
        msgs = self.stash.pop(req_id, [])
        if msgs and msgs[-1].get("t") in ("done", "error"):
            return msgs
        deadline = time.time() + timeout
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise AssertionError("timeout waiting for response id=%r, got so far=%r" % (req_id, msgs))
            try:
                obj = self.q.get(timeout=remaining)
            except queue.Empty:
                raise AssertionError("timeout waiting for response id=%r, got so far=%r" % (req_id, msgs))
            if obj.get("id") == req_id:
                msgs.append(obj)
                if obj.get("t") in ("done", "error"):
                    return msgs
            else:
                self.stash.setdefault(obj.get("id"), []).append(obj)

    def call(self, req, timeout=8):
        self.send(req)
        return self.collect_until(req["id"], timeout=timeout)

    def close(self):
        try:
            self.proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
        self.reader.join(timeout=5)
        self.err_reader.join(timeout=5)
        for stream in (self.proc.stdout, self.proc.stderr):
            try:
                stream.close()
            except (OSError, ValueError):
                pass

class HelperTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.helper = Helper()
        self._next_id = 1

    def tearDown(self):
        self.helper.close()
        self.tmp.cleanup()

    def next_id(self):
        i = self._next_id
        self._next_id += 1
        return i

    def path(self, *parts):
        return os.path.join(self.root, *parts)

    def terminal(self, msgs):
        return msgs[-1]

    def pin(self, target):
        msgs = self.helper.call({"id": self.next_id(), "op": "stat", "paths": [target], "pin": True})
        return [m for m in msgs if m["t"] == "stat"][0]["items"][0]["pin"]

def is_root():
    return os.getuid() == 0

class ListTests(HelperTestCase):
    def test_list_known_tree(self):
        os.makedirs(self.path("sub"))
        with open(self.path("a.txt"), "w") as f:
            f.write("hello")
        with open(self.path("sub", "b.txt"), "w") as f:
            f.write("world")
        req_id = self.next_id()
        msgs = self.helper.call({"id": req_id, "op": "list", "path": self.root, "hidden": False})
        entries = []
        for m in msgs:
            if m["t"] == "entries":
                entries.extend(m["c"])
        names = sorted(e[0] for e in entries)
        self.assertEqual(names, ["a.txt", "sub"])
        done = self.terminal(msgs)
        self.assertEqual(done["t"], "done")
        self.assertEqual(done["total"], 2)
        by_name = {e[0]: e for e in entries}
        self.assertEqual(by_name["a.txt"][1], "f")
        self.assertEqual(by_name["a.txt"][2], 5)
        self.assertEqual(by_name["sub"][1], "d")
        self.assertEqual(by_name["sub"][2], 0)

    def test_hidden_filtering(self):
        with open(self.path(".hidden"), "w") as f:
            f.write("x")
        with open(self.path("visible"), "w") as f:
            f.write("y")
        msgs = self.helper.call({"id": self.next_id(), "op": "list", "path": self.root, "hidden": False})
        entries = [e for m in msgs if m["t"] == "entries" for e in m["c"]]
        self.assertEqual([e[0] for e in entries], ["visible"])
        msgs2 = self.helper.call({"id": self.next_id(), "op": "list", "path": self.root, "hidden": True})
        entries2 = [e for m in msgs2 if m["t"] == "entries" for e in m["c"]]
        self.assertEqual(sorted(e[0] for e in entries2), [".hidden", "visible"])

    def test_chunking(self):
        for i in range(7):
            with open(self.path("f%02d" % i), "w") as f:
                f.write("x")
        req_id = self.next_id()
        msgs = self.helper.call({"id": req_id, "op": "list", "path": self.root, "hidden": False, "chunk": 3})
        chunk_msgs = [m for m in msgs if m["t"] == "entries"]
        self.assertEqual(len(chunk_msgs), 3)
        sizes = [len(m["c"]) for m in chunk_msgs]
        self.assertEqual(sizes, [3, 3, 1])
        total_entries = sum(sizes)
        self.assertEqual(total_entries, 7)
        done = self.terminal(msgs)
        self.assertEqual(done["total"], 7)

    def test_non_utf8_filename(self):
        bad_bytes = b"bad-\xff-name.txt"
        full = os.path.join(os.fsencode(self.root), bad_bytes)
        fd = os.open(full, os.O_CREAT | os.O_WRONLY, 0o644)
        os.close(fd)
        expected_name = os.fsdecode(bad_bytes)
        req_id = self.next_id()
        msgs = self.helper.call({"id": req_id, "op": "list", "path": self.root, "hidden": False})
        entries = [e for m in msgs if m["t"] == "entries" for e in m["c"]]
        names = [e[0] for e in entries]
        self.assertIn(expected_name, names)

    def test_enoent(self):
        msgs = self.helper.call({"id": self.next_id(), "op": "list", "path": self.path("does-not-exist"), "hidden": False})
        err = self.terminal(msgs)
        self.assertEqual(err["t"], "error")
        self.assertEqual(err["code"], "ENOENT")

    @unittest.skipIf(is_root(), "permission checks bypassed as root")
    def test_eacces(self):
        blocked = self.path("blocked")
        os.makedirs(blocked)
        with open(os.path.join(blocked, "secret.txt"), "w") as f:
            f.write("x")
        os.chmod(blocked, 0)
        try:
            msgs = self.helper.call({"id": self.next_id(), "op": "list", "path": blocked, "hidden": False})
            err = self.terminal(msgs)
            self.assertEqual(err["t"], "error")
            self.assertEqual(err["code"], "EACCES")
        finally:
            os.chmod(blocked, 0o700)

class StatTests(HelperTestCase):
    def test_stat_file_and_symlink(self):
        target = self.path("target.txt")
        with open(target, "w") as f:
            f.write("hello world")
        link = self.path("link.txt")
        os.symlink(target, link)
        msgs = self.helper.call({"id": self.next_id(), "op": "stat", "paths": [target, link]})
        stat_msg = [m for m in msgs if m["t"] == "stat"][0]
        items = stat_msg["items"]
        self.assertEqual(items[0]["kind"], "f")
        self.assertEqual(items[0]["size"], 11)
        self.assertEqual(items[1]["kind"], "l")
        self.assertEqual(items[1]["linkTarget"], target)

class PermissionTests(HelperTestCase):
    def test_chmod_sets_and_clears_bits(self):
        target = self.path("script.sh")
        with open(target, "w") as f:
            f.write("x")
        os.chmod(target, 0o644)
        msgs = self.helper.call({"id": self.next_id(), "op": "chmod", "path": target,
                                 "set": 0o111, "clear": 0o022, "pin": self.pin(target)})
        self.assertEqual(msgs[-1]["t"], "done")
        self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o755 & ~0o022 | 0o644 & 0o4)

    def test_chmod_recursive_keeps_other_bits(self):
        folder = self.path("tree")
        os.makedirs(os.path.join(folder, "sub"))
        inner = os.path.join(folder, "sub", "a.txt")
        with open(inner, "w") as f:
            f.write("x")
        os.chmod(inner, 0o640)
        self.helper.call({"id": self.next_id(), "op": "chmod", "path": folder,
                          "set": 0o004, "clear": 0, "recursive": True, "pin": self.pin(folder)})
        self.assertEqual(stat.S_IMODE(os.stat(inner).st_mode), 0o644)

    def test_chmod_rejects_missing_masks(self):
        msgs = self.helper.call({"id": self.next_id(), "op": "chmod", "path": self.path("x")})
        self.assertEqual(msgs[-1]["code"], "EINVAL")

    def test_chown_to_self_succeeds(self):
        target = self.path("mine.txt")
        with open(target, "w") as f:
            f.write("x")
        user = pwd.getpwuid(os.geteuid()).pw_name
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": target, "owner": user,
                                 "pin": self.pin(target)})
        self.assertEqual(msgs[-1]["t"], "done")

    def test_chown_unknown_user_fails(self):
        target = self.path("mine.txt")
        with open(target, "w") as f:
            f.write("x")
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                 "owner": "no-such-user-here", "pin": self.pin(target)})
        self.assertEqual(msgs[-1]["code"], "EINVAL")

    def test_opener_reports_mime(self):
        target = self.path("notes.txt")
        with open(target, "w") as f:
            f.write("x")
        msgs = self.helper.call({"id": self.next_id(), "op": "opener", "path": target})
        opener = [m for m in msgs if m["t"] == "opener"][0]
        self.assertEqual(opener["mime"], "text/plain")

    def test_setopener_rejects_bad_input(self):
        msgs = self.helper.call({"id": self.next_id(), "op": "setopener",
                                 "mime": "text/plain", "handler": "../evil"})
        self.assertEqual(msgs[-1]["code"], "EINVAL")
        msgs = self.helper.call({"id": self.next_id(), "op": "setopener",
                                 "mime": "inode/directory", "handler": "other.desktop"})
        self.assertEqual(msgs[-1]["code"], "EINVAL", "the folder handler is never changed here")
        msgs = self.helper.call({"id": self.next_id(), "op": "setopener",
                                 "mime": "-x/y", "handler": "app.desktop"})
        self.assertEqual(msgs[-1]["code"], "EINVAL")

    @unittest.skipUnless(os.path.isfile("/usr/bin/gio"), "gio is not installed")
    def test_opener_uses_the_type_gio_open_uses(self):
        target = self.path("readme.md")
        with open(target, "w") as f:
            f.write("# title\n")
        msgs = self.helper.call({"id": self.next_id(), "op": "opener", "path": target})
        opener = [m for m in msgs if m["t"] == "opener"][0]
        self.assertEqual(opener["mime"], "text/markdown")

    @unittest.skipUnless(os.path.isfile("/usr/bin/gio"), "gio is not installed")
    def test_setopener_saves_the_default_where_gio_reads_it(self):
        config = self.path("config")
        apps = self.path("data", "applications")
        os.makedirs(config)
        os.makedirs(apps)
        with open(os.path.join(apps, "omafile-test-viewer.desktop"), "w") as f:
            f.write("[Desktop Entry]\nType=Application\nName=Viewer\nExec=true %f\nMimeType=text/markdown;\n")
        self.helper.close()
        self.helper = Helper(env={"XDG_CONFIG_HOME": config, "XDG_DATA_HOME": self.path("data")})
        msgs = self.helper.call({"id": self.next_id(), "op": "setopener",
                                 "mime": "text/markdown", "handler": "omafile-test-viewer.desktop"})
        self.assertEqual(msgs[-1]["t"], "done", msgs[-1])
        with open(os.path.join(config, "mimeapps.list")) as f:
            self.assertIn("text/markdown=omafile-test-viewer.desktop", f.read())
        target = self.path("readme.md")
        with open(target, "w") as f:
            f.write("# title\n")
        msgs = self.helper.call({"id": self.next_id(), "op": "opener", "path": target})
        self.assertEqual([m for m in msgs if m["t"] == "opener"][0]["handler"], "omafile-test-viewer.desktop")

    def defaultfm_env(self, installed):
        config = self.path("config")
        apps = self.path("data", "applications")
        os.makedirs(config)
        os.makedirs(apps)
        with open(os.path.join(config, "mimeapps.list"), "w") as f:
            f.write("[Default Applications]\ntext/plain=nvim.desktop\n")
        if installed:
            with open(os.path.join(apps, "xyzlab.omafile.desktop"), "w") as f:
                f.write("[Desktop Entry]\nType=Application\nName=Omafile\nExec=true %f\nMimeType=inode/directory;\n")
        self.helper.close()
        self.helper = Helper(env={"XDG_CONFIG_HOME": config, "XDG_DATA_HOME": self.path("data"),
                                  "XDG_CURRENT_DESKTOP": "Hyprland"})
        msgs = self.helper.call({"id": self.next_id(), "op": "defaultfm"})
        with open(os.path.join(config, "mimeapps.list")) as f:
            return msgs[-1], f.read()

    @unittest.skipUnless(os.path.isfile("/usr/bin/gio"), "gio is not installed")
    def test_defaultfm_reclaims_a_lost_default(self):
        done, mimeapps = self.defaultfm_env(installed=True)
        self.assertTrue(done["isOmafile"], done)
        self.assertIn("inode/directory=xyzlab.omafile.desktop", mimeapps)
        self.assertIn("text/plain=nvim.desktop", mimeapps)

    @unittest.skipUnless(os.path.isfile("/usr/bin/gio"), "gio is not installed")
    def test_defaultfm_leaves_the_default_alone_when_turned_off(self):
        done, mimeapps = self.defaultfm_env(installed=False)
        self.assertFalse(done["isOmafile"], done)
        self.assertNotIn("inode/directory", mimeapps)

    def test_recursive_chmod_never_follows_a_symlink(self):
        outside = self.path("outside.txt")
        with open(outside, "w") as f:
            f.write("x")
        os.chmod(outside, 0o600)
        os.makedirs(self.path("tree"))
        with open(self.path("tree", "inner.txt"), "w") as f:
            f.write("x")
        os.chmod(self.path("tree", "inner.txt"), 0o600)
        os.symlink(outside, self.path("tree", "link"))
        msgs = self.helper.call({"id": self.next_id(), "op": "chmod", "path": self.path("tree"),
                                 "set": 0o044, "clear": 0, "recursive": True, "pin": self.pin(self.path("tree"))})
        self.assertEqual(msgs[-1]["t"], "done")
        self.assertEqual(stat.S_IMODE(os.stat(self.path("tree", "inner.txt")).st_mode), 0o644)
        self.assertEqual(stat.S_IMODE(os.stat(outside).st_mode), 0o600)

    def test_stat_reports_disk_usage(self):
        target = self.path("disk.txt")
        with open(target, "w") as f:
            f.write("x")
        msgs = self.helper.call({"id": self.next_id(), "op": "stat", "paths": [target]})
        item = [m for m in msgs if m["t"] == "stat"][0]["items"][0]
        self.assertGreaterEqual(item["disk"], 1)

    def test_identity_lists_groups(self):
        msgs = self.helper.call({"id": self.next_id(), "op": "identity"})
        ident = [m for m in msgs if m["t"] == "identity"][0]
        self.assertEqual(ident["uid"], os.geteuid())
        self.assertIn(grp.getgrgid(os.getegid()).gr_name, ident["groups"])

    def test_identity_lists_every_account_and_group(self):
        msgs = self.helper.call({"id": self.next_id(), "op": "identity"})
        reply = [m for m in msgs if m["t"] == "identity"][0]
        self.assertIn(pwd.getpwuid(os.geteuid()).pw_name, reply["allUsers"])
        self.assertIn(grp.getgrgid(os.getegid()).gr_name, reply["allGroups"])
        self.assertEqual(sorted(set(reply["allGroups"])), reply["allGroups"])

FAKE_PKEXEC = """#!/usr/bin/env python3
import json
import sys
import time
if %(pdeathsig)r:
    import ctypes, signal
    ctypes.CDLL(None).prctl(ctypes.c_int(1), ctypes.c_ulong(signal.SIGTERM), ctypes.c_ulong(0),
                            ctypes.c_ulong(0), ctypes.c_ulong(0))
    with open(%(log)r + ".pid", "w") as out:
        out.write(str(__import__("os").getpid()))
time.sleep(%(delay)s)
with open(%(log)r, "w") as out:
    out.write("\\n".join(sys.argv[1:]))
sys.stderr.write(json.loads(%(stderr)r))
sys.stdout.write("changed from 1000 to 0\\n" * %(lines)d)
raise SystemExit(%(code)d)
"""


SWAPPING_PKEXEC = """#!/bin/sh
set -e
cd %(root)s
mv mine checked
ln -s victim mine
for last; do :; done
stat -L -c "%%d %%i" -- "$last" > swap-item
printf "%%s\\n" "$@" > swap-argv
exec "$@"
"""


def spare_group():
    others = [g for g in os.getgroups() if g != os.getegid()]
    return others[0] if others else None


class HeldItemChangeTests(HelperTestCase):
    def file(self, name, data="x", mode=0o640):
        target = self.path(name)
        with open(target, "w") as f:
            f.write(data)
        os.chmod(target, mode)
        return target

    def mode(self, name):
        return stat.S_IMODE(os.lstat(self.path(name)).st_mode)

    def replace(self, name, data="replacement", mode=0o600):
        os.rename(self.path(name), self.path("shown-" + name))
        if mode is None:
            os.makedirs(self.path(name))
            return self.path(name)
        return self.file(name, data, mode)

    def chmod(self, target, pin, **extra):
        req = {"id": self.next_id(), "op": "chmod", "path": target, "set": 0o004, "clear": 0, "pin": pin}
        req.update(extra)
        return self.terminal(self.helper.call(req))

    def test_a_permission_change_without_the_held_item_is_refused(self):
        target = self.file("mine.txt")
        err = self.terminal(self.helper.call({"id": self.next_id(), "op": "chmod", "path": target,
                                              "set": 0o004, "clear": 0}))
        self.assertEqual(err["code"], "EINVAL")
        self.assertEqual(self.mode("mine.txt"), 0o640)

    def test_a_permission_change_for_a_replaced_item_is_refused(self):
        target = self.file("mine.txt")
        pin = self.pin(target)
        self.replace("mine.txt")
        err = self.chmod(target, pin)
        self.assertEqual(err["code"], "ESTALE")
        self.assertEqual(err["message"], "the item changed since Properties showed it")
        self.assertEqual(self.mode("mine.txt"), 0o600, "the replacement is left alone")
        self.assertEqual(self.mode("shown-mine.txt"), 0o640)

    def test_a_permission_change_for_a_released_item_is_refused(self):
        target = self.file("mine.txt")
        pin = self.pin(target)
        self.helper.call({"id": self.next_id(), "op": "unpin", "pin": pin})
        self.assertEqual(self.chmod(target, pin)["code"], "ESTALE")
        self.assertEqual(self.mode("mine.txt"), 0o640)

    def test_a_permission_change_lands_on_the_held_item(self):
        target = self.file("mine.txt")
        done = self.chmod(target, self.pin(target))
        self.assertEqual(done["t"], "done")
        self.assertEqual(done["changed"], 1)
        self.assertEqual(self.mode("mine.txt"), 0o644)

    def test_bits_are_put_back_on_the_held_item_after_a_replace(self):
        target = self.file("mine.txt")
        pin = self.pin(target)
        self.assertEqual(self.chmod(target, pin)["t"], "done")
        self.assertEqual(self.mode("mine.txt"), 0o644)
        self.replace("mine.txt")
        done = self.terminal(self.helper.call({"id": self.next_id(), "op": "chmod", "path": target,
                                               "set": 0, "clear": 0o004, "pin": pin, "restore": True}))
        self.assertEqual(done["t"], "done")
        self.assertEqual(self.mode("shown-mine.txt"), 0o640, "the item that was changed gets its bits back")
        self.assertEqual(self.mode("mine.txt"), 0o600, "the replacement is left alone")

    def test_bits_are_put_back_on_the_item_itself_only(self):
        os.makedirs(self.path("tree"))
        self.file("tree/inner.txt")
        err = self.chmod(self.path("tree"), self.pin(self.path("tree")), restore=True, recursive=True)
        self.assertEqual(err["code"], "EINVAL")
        self.assertEqual(self.mode("tree/inner.txt"), 0o640)

    def test_a_tree_change_for_a_replaced_folder_is_refused(self):
        os.makedirs(self.path("tree"))
        self.file("tree/inner.txt")
        pin = self.pin(self.path("tree"))
        self.replace("tree", mode=None)
        self.file("tree/decoy.txt")
        err = self.chmod(self.path("tree"), pin, recursive=True)
        self.assertEqual(err["code"], "ESTALE")
        self.assertEqual(self.mode("tree/decoy.txt"), 0o640)
        self.assertEqual(self.mode("shown-tree/inner.txt"), 0o640)

    def test_a_tree_change_walks_the_held_folder(self):
        os.makedirs(self.path("tree", "sub"))
        self.file("tree/sub/inner.txt")
        self.file("outside.txt")
        os.symlink(self.path("outside.txt"), self.path("tree", "link"))
        done = self.chmod(self.path("tree"), self.pin(self.path("tree")), recursive=True)
        self.assertEqual(done["t"], "done")
        self.assertEqual(self.mode("tree/sub/inner.txt"), 0o644)
        self.assertEqual(self.mode("outside.txt"), 0o640, "links are not followed")

    def test_an_ownership_change_without_the_held_item_is_refused(self):
        target = self.file("mine.txt")
        err = self.terminal(self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                              "group": str(os.getegid())}))
        self.assertEqual(err["code"], "EINVAL")

    def test_an_ownership_change_for_a_replaced_item_is_refused(self):
        group = spare_group()
        target = self.file("mine.txt")
        pin = self.pin(target)
        self.replace("mine.txt")
        err = self.terminal(self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                              "group": str(os.getegid() if group is None else group),
                                              "pin": pin}))
        self.assertEqual(err["code"], "ESTALE")
        self.assertEqual(os.lstat(target).st_gid, os.getegid(), "the replacement is left alone")

    def test_an_ownership_change_lands_on_the_held_item(self):
        group = spare_group()
        if group is None:
            self.skipTest("needs a second group")
        target = self.file("mine.txt")
        done = self.terminal(self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                               "group": str(group), "pin": self.pin(target)}))
        self.assertEqual(done["t"], "done")
        self.assertEqual(os.lstat(target).st_gid, group)

    def test_an_ownership_change_for_a_link_is_refused(self):
        self.file("real.txt")
        os.symlink(self.path("real.txt"), self.path("link"))
        err = self.terminal(self.helper.call({"id": self.next_id(), "op": "chown", "path": self.path("link"),
                                              "group": str(os.getegid()), "pin": self.pin(self.path("link"))}))
        self.assertEqual(err["code"], "EINVAL")

    def links_of_every_kind(self):
        os.makedirs(self.path("real"))
        os.chmod(self.path("real"), 0o750)
        self.file("real.txt")
        os.mkfifo(self.path("fifo"))
        os.chmod(self.path("fifo"), 0o640)
        links = {"dirlink": "real", "filelink": "real.txt", "broken": "missing", "fifolink": "fifo"}
        for name, target in links.items():
            os.symlink(self.path(target), self.path(name))
        return sorted(links)

    def test_a_permission_change_for_a_link_of_any_kind_is_refused(self):
        for name in self.links_of_every_kind():
            for recursive in (False, True):
                err = self.chmod(self.path(name), self.pin(self.path(name)), recursive=recursive)
                self.assertEqual(err["t"], "error", name)
                self.assertEqual(err["code"], "EINVAL", name)
                self.assertEqual(err["message"], "a link is not changed here, open its target instead")
        self.assertEqual(self.mode("real"), 0o750)
        self.assertEqual(self.mode("real.txt"), 0o640)
        self.assertEqual(self.mode("fifo"), 0o640)

    def test_a_permission_change_after_the_bits_changed_is_refused(self):
        target = self.file("mine.txt")
        pin = self.pin(target)
        os.chmod(target, 0o600)
        err = self.chmod(target, pin)
        self.assertEqual(err["code"], "ESTALE")
        self.assertEqual(err["message"], "the permissions changed since Properties showed them")
        self.assertEqual(self.mode("mine.txt"), 0o600)
        os.makedirs(self.path("tree"))
        self.file("tree/inner.txt")
        pin = self.pin(self.path("tree"))
        os.chmod(self.path("tree"), 0o700)
        self.assertEqual(self.chmod(self.path("tree"), pin, recursive=True)["code"], "ESTALE")
        self.assertEqual(self.mode("tree/inner.txt"), 0o640)

    def tree(self):
        for folder in ("tree/a/deep", "tree/b"):
            os.makedirs(self.path(folder))
        for folder in ("tree", "tree/a", "tree/a/deep", "tree/b"):
            os.chmod(self.path(folder), 0o755)
        for name in ("tree/a/one", "tree/a/deep/two", "tree/b/three"):
            self.file(name, mode=0o600)

    def test_a_tree_change_that_takes_away_read_and_search_reaches_everything(self):
        self.tree()
        done = self.terminal(self.helper.call({"id": self.next_id(), "op": "chmod", "path": self.path("tree"),
                                               "set": 0, "clear": 0o500, "recursive": True,
                                               "pin": self.pin(self.path("tree"))}))
        self.assertEqual(done["t"], "done", done)
        self.assertEqual(done["changed"], 7)
        self.assertEqual(done["skipped"], 0)
        for folder in ("tree", "tree/a", "tree/a/deep", "tree/b"):
            self.assertEqual(stat.S_IMODE(os.lstat(self.path(folder)).st_mode), 0o255, folder)
            os.chmod(self.path(folder), 0o755)
        for name in ("tree/a/one", "tree/a/deep/two", "tree/b/three"):
            self.assertEqual(self.mode(name), 0o200, name)

    def test_a_tree_change_names_the_folders_it_could_not_open(self):
        self.tree()
        os.chmod(self.path("tree", "a"), 0o300)
        done = self.terminal(self.helper.call({"id": self.next_id(), "op": "chmod", "path": self.path("tree"),
                                               "set": 0o044, "clear": 0, "recursive": True,
                                               "pin": self.pin(self.path("tree"))}))
        self.assertEqual(done["t"], "done", done)
        self.assertEqual(done["skipped"], 1)
        self.assertEqual(done["skippedPaths"], [self.path("tree", "a")])
        self.assertEqual(self.mode("tree/b/three"), 0o644)
        os.chmod(self.path("tree", "a"), 0o700)
        self.assertEqual(self.mode("tree/a/one"), 0o600, "what is inside is left as it was")

    def test_an_ownership_change_of_a_tree_names_the_folders_it_could_not_open(self):
        self.tree()
        os.chmod(self.path("tree", "a"), 0o300)
        done = self.terminal(self.helper.call({"id": self.next_id(), "op": "chown", "path": self.path("tree"),
                                               "group": str(os.getegid()), "recursive": True,
                                               "pin": self.pin(self.path("tree"))}))
        self.assertEqual(done["t"], "done", done)
        self.assertEqual(done["skipped"], 1)
        self.assertEqual(done["skippedPaths"], [self.path("tree", "a")])
        os.chmod(self.path("tree", "a"), 0o755)

    def test_a_tree_change_gives_the_special_bits_only_where_they_belong(self):
        os.makedirs(self.path("tree", "sub"))
        os.chmod(self.path("tree"), 0o755)
        os.chmod(self.path("tree", "sub"), 0o755)
        self.file("tree/tool", mode=0o755)
        self.file("tree/sub/inner", mode=0o644)
        done = self.terminal(self.helper.call({"id": self.next_id(), "op": "chmod", "path": self.path("tree"),
                                               "set": 0o7020, "clear": 0, "recursive": True,
                                               "pin": self.pin(self.path("tree"))}))
        self.assertEqual(done["t"], "done", done)
        self.assertEqual(self.mode("tree"), 0o7775, "the folder itself gets what was chosen")
        self.assertEqual(self.mode("tree/sub"), 0o3775, "a folder inside never gets setuid")
        self.assertEqual(self.mode("tree/tool"), 0o775, "a file inside gets none of the special bits")
        self.assertEqual(self.mode("tree/sub/inner"), 0o664)


class PrivilegedOwnershipTests(HelperTestCase):
    def swap(self):
        for top in ("mine", "victim"):
            os.makedirs(self.path(top, "dir", "in"))
            for name in ("f.txt", "dir/one", "dir/in/two"):
                with open(self.path(top, name), "w") as f:
                    f.write("x")
            os.symlink(self.path("outside"), self.path(top, "link"))
            os.symlink(self.path("outside"), self.path(top, "dir", "inlink"))
        with open(self.path("outside"), "w") as f:
            f.write("x")
        script = self.path("swapping-pkexec")
        with open(script, "w") as f:
            f.write(SWAPPING_PKEXEC % {"root": shlex.quote(self.root)})
        os.chmod(script, 0o755)
        self.helper.close()
        self.helper = Helper(overrides={"programs": {"pkexec": script}})

    def chown_during_a_swap(self, name, recursive=False):
        self.swap()
        before = os.lstat(self.path("mine", name))
        group = spare_group()
        gid = os.getegid() if group is None else group
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": self.path("mine", name),
                                 "group": str(gid), "privileged": True, "recursive": recursive, "pin": self.pin(self.path("mine", name))})
        self.assertEqual(self.terminal(msgs)["t"], "done")
        with open(self.path("swap-item")) as f:
            self.assertEqual(f.read().split(), [str(before.st_dev), str(before.st_ino)],
                             "the elevated command reaches the item that was checked")
        with open(self.path("swap-argv")) as f:
            self.assertNotIn(self.root, f.read(), "no path is looked up again")
        for top, _, names in os.walk(self.path("victim")):
            for path in [top] + [os.path.join(top, n) for n in names]:
                self.assertEqual(os.lstat(path).st_gid, os.getegid(), "the swapped in item is left alone")
        self.assertEqual(os.stat(self.path("outside")).st_gid, os.getegid(), "links are not followed")
        return gid

    def checked_gids(self, *names):
        return [os.lstat(self.path("checked", name)).st_gid for name in names]

    def test_a_folder_swapped_during_the_prompt_does_not_redirect_a_file(self):
        gid = self.chown_during_a_swap("f.txt")
        self.assertEqual(self.checked_gids("f.txt"), [gid])

    def test_an_authenticated_change_of_a_link_is_refused_before_any_prompt(self):
        self.fake()
        os.makedirs(self.path("real"))
        self.file("real.txt")
        os.symlink(self.path("real"), self.path("dirlink"))
        os.symlink(self.path("real.txt"), self.path("filelink"))
        os.symlink(self.path("missing"), self.path("broken"))
        for name in ("dirlink", "filelink", "broken"):
            msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": self.path(name),
                                     "group": str(os.getegid()), "privileged": True,
                                     "pin": self.pin(self.path(name))})
            err = self.terminal(msgs)
            self.assertEqual(err["code"], "EINVAL", name)
            self.assertEqual(err["message"], "a link is not changed here, open its target instead")
        self.assertFalse(os.path.exists(self.log), "pkexec was never asked")

    def guard(self, target):
        msgs = self.helper.call({"id": self.next_id(), "op": "guard", "path": target})
        self.assertEqual(self.terminal(msgs)["t"], "done", msgs)
        return [m for m in msgs if m["t"] == "guard"][0]["folder"]

    def test_the_folder_guard_names_the_first_folder_others_can_change(self):
        os.makedirs(self.path("open", "inner"))
        target = self.file("open/inner/mine.txt")
        self.assertIsNone(self.guard(target))
        os.chmod(self.path("open"), 0o777)
        self.assertEqual(self.guard(target), os.path.realpath(self.path("open")))
        os.chmod(self.path("open"), 0o1777)
        self.assertIsNone(self.guard(target), "a sticky folder is one we control")

    def test_the_folder_guard_checks_the_folders_a_link_leads_through(self):
        os.makedirs(self.path("shared"))
        self.file("shared/mine.txt")
        os.symlink(self.path("shared"), self.path("via"))
        os.chmod(self.path("shared"), 0o777)
        self.assertEqual(self.guard(self.path("via", "mine.txt")), os.path.realpath(self.path("shared")))
        os.chmod(self.path("shared"), 0o755)
        self.assertIsNone(self.guard(self.path("via", "mine.txt")), "the link's own bits do not count")

    def test_a_folder_swapped_during_the_prompt_does_not_redirect_a_folder(self):
        gid = self.chown_during_a_swap("dir")
        self.assertEqual(self.checked_gids("dir", "dir/one"), [gid, os.getegid()])

    def test_a_change_that_needs_authentication_is_refused_for_a_whole_tree(self):
        os.makedirs(self.path("dir", "in"))
        with open(self.path("dir", "in", "two"), "w") as f:
            f.write("x")
        self.fake()
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": self.path("dir"),
                                 "group": str(os.getegid()), "privileged": True, "recursive": True})
        self.assertEqual(self.terminal(msgs)["code"], "EINVAL")
        self.assertFalse(os.path.exists(self.log), "pkexec was never asked")

    def fake(self, code=0, lines=1, stderr="", delay=0, pdeathsig=False, **options):
        self.log = self.path("pkexec-argv")
        script = self.path("fake-pkexec")
        with open(script + ".py", "w") as f:
            f.write(FAKE_PKEXEC % {"log": self.log, "stderr": json.dumps(stderr), "lines": lines, "code": code,
                                   "delay": delay, "pdeathsig": pdeathsig})
        with open(script, "w") as f:
            f.write("#!/bin/sh\nexec python3 %s.py \"$@\" < /dev/null\n" % shlex.quote(script))
        os.chmod(script, 0o755)
        self.helper.close()
        options["programs"] = {"pkexec": script, "chown": script}
        self.helper = Helper(overrides=options)

    def argv(self):
        with open(self.log) as f:
            return f.read().split("\n")

    def file(self, name):
        target = self.path(name)
        with open(target, "w") as f:
            f.write("x")
        return target

    def file(self, name, data="x"):
        target = self.path(name)
        with open(target, "w") as f:
            f.write(data)
        return target

    def test_privileged_chown_runs_chown_through_pkexec(self):
        target = self.file("mine.txt")
        self.fake(lines=2)
        uid = os.geteuid()
        gid = grp.getgrgid(os.getegid()).gr_gid
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                 "owner": str(uid), "group": str(gid), "privileged": True, "pin": self.pin(target)})
        done = self.terminal(msgs)
        self.assertEqual(done["t"], "done")
        self.assertEqual(done["changed"], 2, "the tool reports how many paths changed")
        self.assertEqual(self.argv(), [self.path("fake-pkexec"), "-c",
                                       "--from=%d:%d" % (os.geteuid(), os.getegid()),
                                       "%d:%d" % (uid, gid), "--", "/proc/self/fd/0"])

    def test_privileged_chown_of_a_group_alone_names_only_the_group(self):
        target = self.path("folder")
        os.mkdir(target)
        self.fake()
        gid = grp.getgrgid(os.getegid()).gr_gid
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                 "group": str(gid), "privileged": True, "pin": self.pin(target)})
        self.assertEqual(self.terminal(msgs)["t"], "done")
        self.assertEqual(self.argv(), [self.path("fake-pkexec"), "-c",
                                       "--from=%d:%d" % (os.geteuid(), os.getegid()),
                                       ":%d" % gid, "--", "/proc/self/fd/0"],
                         "a folder is changed through its handle like a file, never walked by name")

    def test_a_prompt_left_unanswered_times_out(self):
        target = self.file("mine.txt")
        self.fake(delay=30, pkexec_timeout=1)
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                 "owner": str(os.geteuid()), "privileged": True, "pin": self.pin(target)})
        self.assertEqual(self.terminal(msgs)["code"], "ETIMEDOUT")
        self.assertFalse(os.path.exists(self.log), "the stopped prompt ran nothing")

    def test_a_change_already_running_as_root_at_the_deadline_reports_its_real_result(self):
        target = self.file("mine.txt")
        self.fake(delay=2, pkexec_timeout=1, unstoppable=True)
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                 "owner": str(os.geteuid()), "privileged": True, "pin": self.pin(target)})
        done = self.terminal(msgs)
        self.assertEqual(done["t"], "done", "a process that can no longer be stopped is waited for")
        self.assertEqual(done["changed"], 1)

    def test_a_cancelled_authentication_is_reported_as_such(self):
        target = self.file("mine.txt")
        self.fake(code=126, stderr="pkexec: did not authenticate\n", lines=0)
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                 "owner": "root", "privileged": True, "pin": self.pin(target)})
        err = self.terminal(msgs)
        self.assertEqual(err["code"], "EAUTH")
        self.assertIn("Authentication", err["message"])

    def test_a_chown_failure_keeps_the_tools_message(self):
        target = self.file("mine.txt")
        self.fake(code=1, stderr="chown: invalid user: 'nobody'\n", lines=0)
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                 "owner": "1000", "privileged": True, "pin": self.pin(target)})
        err = self.terminal(msgs)
        self.assertEqual(err["code"], "EPERM")
        self.assertEqual(err["message"], "chown: invalid user: 'nobody'")

    def test_a_chown_failure_names_the_item_rather_than_the_handle(self):
        target = self.file("mine.txt")
        self.fake(code=1, stderr="chown: changing ownership of '/proc/self/fd/0': Read-only file system\n", lines=0)
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                 "owner": "1000", "privileged": True, "pin": self.pin(target)})
        self.assertEqual(self.terminal(msgs)["message"],
                         "chown: changing ownership of '%s': Read-only file system" % target)
        folder = self.path("folder")
        os.mkdir(folder)
        self.fake(code=1, stderr="chown: changing ownership of '/proc/self/fd/0': Read-only file system\n", lines=0)
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": folder,
                                 "owner": "1000", "privileged": True, "pin": self.pin(folder)})
        self.assertEqual(self.terminal(msgs)["message"],
                         "chown: changing ownership of '%s': Read-only file system" % folder)

    def test_an_unknown_owner_is_refused_before_any_prompt(self):
        target = self.file("mine.txt")
        self.fake()
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                 "owner": "no-such-user-here", "privileged": True, "pin": self.pin(target)})
        self.assertEqual(self.terminal(msgs)["code"], "EINVAL")
        self.assertFalse(os.path.exists(self.log), "pkexec was never asked")

    def test_the_privileged_route_asks_only_for_the_item_that_was_checked(self):
        target = self.file("mine.txt")
        self.fake()
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                 "owner": str(os.geteuid()), "privileged": True, "pin": self.pin(target)})
        self.assertEqual(self.terminal(msgs)["t"], "done")
        self.assertIn("--from=%d:%d" % (os.geteuid(), os.getegid()), self.argv(),
                      "the current owner comes from the item's own handle")

    def test_a_missing_path_still_reports_enoent(self):
        target = self.file("gone.txt")
        pin = self.pin(target)
        os.unlink(target)
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                 "owner": str(os.geteuid()), "pin": pin})
        self.assertEqual(self.terminal(msgs)["code"], "ENOENT")

    def test_a_missing_path_reports_enoent_on_the_privileged_route_too(self):
        target = self.file("gone.txt")
        self.fake()
        pin = self.pin(target)
        os.unlink(target)
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                 "owner": str(os.geteuid()), "privileged": True, "pin": pin})
        self.assertEqual(self.terminal(msgs)["code"], "ENOENT")
        self.assertFalse(os.path.exists(self.log), "pkexec was never asked")

    def test_the_privileged_route_refuses_a_folder_others_can_write(self):
        target = self.file("mine.txt")
        self.fake()
        os.chmod(self.root, 0o777)
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                 "owner": str(os.geteuid()), "privileged": True, "pin": self.pin(target)})
        err = self.terminal(msgs)
        self.assertEqual(err["code"], "EPERM")
        self.assertFalse(os.path.exists(self.log), "pkexec was never asked")

    def test_stat_can_hold_the_item_it_describes(self):
        target = self.file("mine.txt")
        msgs = self.helper.call({"id": self.next_id(), "op": "stat", "paths": [target], "pin": True})
        item = [m for m in msgs if m["t"] == "stat"][0]["items"][0]
        self.assertRegex(item["pin"], "^[0-9a-f]{32}$")
        st = os.lstat(target)
        self.assertEqual((item["dev"], item["inode"], item["uid"], item["gid"]),
                         (st.st_dev, st.st_ino, st.st_uid, st.st_gid))
        msgs = self.helper.call({"id": self.next_id(), "op": "stat", "paths": [target, target], "pin": True})
        items = [m for m in msgs if m["t"] == "stat"][0]["items"]
        self.assertTrue(all("pin" not in i for i in items), "only a single item is held")

    def test_a_change_that_needs_authentication_needs_a_held_item(self):
        target = self.file("mine.txt")
        self.fake()
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                 "owner": str(os.geteuid()), "privileged": True})
        self.assertEqual(self.terminal(msgs)["code"], "EINVAL")
        self.assertFalse(os.path.exists(self.log), "pkexec was never asked")

    def test_an_item_replaced_after_it_was_shown_is_refused(self):
        target = self.file("mine.txt")
        self.fake()
        pin = self.pin(target)
        os.rename(target, self.path("shown.txt"))
        self.file("mine.txt", "replacement")
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                 "owner": str(os.geteuid()), "privileged": True, "pin": pin})
        err = self.terminal(msgs)
        self.assertEqual(err["code"], "ESTALE")
        self.assertEqual(err["message"], "the item changed since Properties showed it")
        self.assertFalse(os.path.exists(self.log), "pkexec was never asked")

    def test_an_item_whose_group_changed_after_it_was_shown_is_refused(self):
        group = spare_group()
        if group is None:
            self.skipTest("needs a second group")
        target = self.file("mine.txt")
        self.fake()
        pin = self.pin(target)
        os.chown(target, -1, group)
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                 "owner": str(os.geteuid()), "privileged": True, "pin": pin})
        self.assertEqual(self.terminal(msgs)["code"], "ESTALE")
        self.assertFalse(os.path.exists(self.log), "pkexec was never asked")

    def test_a_released_item_cannot_be_changed(self):
        target = self.file("mine.txt")
        self.fake()
        pin = self.pin(target)
        self.helper.call({"id": self.next_id(), "op": "unpin", "pin": pin})
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                 "owner": str(os.geteuid()), "privileged": True, "pin": pin})
        self.assertEqual(self.terminal(msgs)["code"], "ESTALE")
        self.assertFalse(os.path.exists(self.log), "pkexec was never asked")

    def test_only_the_newest_held_items_are_kept(self):
        target = self.file("mine.txt")
        self.fake()
        first = self.pin(target)
        for _ in range(8):
            self.pin(target)
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                 "owner": str(os.geteuid()), "privileged": True, "pin": first})
        self.assertEqual(self.terminal(msgs)["code"], "ESTALE")

    def test_an_owner_changed_while_the_prompt_was_open_is_reported(self):
        target = self.file("mine.txt")
        self.fake(lines=0)
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                 "owner": str(os.geteuid()), "privileged": True, "pin": self.pin(target)})
        err = self.terminal(msgs)
        self.assertEqual(err["code"], "ESTALE")
        self.assertIn("nothing changed", err["message"])

    def close_input_during_the_prompt(self, **options):
        target = self.file("mine.txt")
        self.fake(**options)
        req_id = self.next_id()
        self.helper.send({"id": req_id, "op": "chown", "path": target, "owner": str(os.geteuid()),
                          "privileged": True, "pin": self.pin(target)})
        time.sleep(1)
        started = time.monotonic()
        self.helper.proc.stdin.close()
        msgs = self.helper.collect_until(req_id, timeout=12)
        self.helper.proc.wait(timeout=12)
        return self.terminal(msgs), time.monotonic() - started

    def test_closing_the_helper_stops_an_open_prompt(self):
        err, took = self.close_input_during_the_prompt(delay=30)
        self.assertEqual(err["code"], "ECANCELED")
        self.assertLess(took, 8, "the helper does not wait out the prompt")
        time.sleep(1)
        self.assertFalse(os.path.exists(self.log), "the stopped prompt ran nothing")

    def test_closing_the_helper_waits_for_a_change_already_running_as_root(self):
        done, _ = self.close_input_during_the_prompt(delay=2, unstoppable=True)
        self.assertEqual(done["t"], "done", "the real result is still reported")
        self.assertEqual(done["changed"], 1)

    def test_a_prompt_does_not_outlive_a_helper_killed_outright(self):
        target = self.file("mine.txt")
        self.fake(delay=30, pdeathsig=True)
        self.helper.send({"id": self.next_id(), "op": "chown", "path": target, "owner": str(os.geteuid()),
                          "privileged": True, "pin": self.pin(target)})
        deadline = time.monotonic() + 10
        while not os.path.exists(self.log + ".pid") and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.2)
        with open(self.log + ".pid") as f:
            prompt = int(f.read())
        self.helper.proc.kill()
        self.helper.proc.wait()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                os.kill(prompt, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        with self.assertRaises(ProcessLookupError):
            os.kill(prompt, 0)
        self.assertFalse(os.path.exists(self.log), "the prompt ran nothing")

    def test_a_sticky_shared_folder_may_be_used(self):
        target = self.file("mine.txt")
        self.fake()
        os.chmod(self.root, 0o1777)
        msgs = self.helper.call({"id": self.next_id(), "op": "chown", "path": target,
                                 "owner": str(os.geteuid()), "privileged": True, "pin": self.pin(target)})
        self.assertEqual(self.terminal(msgs)["t"], "done")

    def test_identity_lists_every_account_and_group(self):
        msgs = self.helper.call({"id": self.next_id(), "op": "identity"})
        reply = [m for m in msgs if m["t"] == "identity"][0]
        self.assertIn(pwd.getpwuid(os.geteuid()).pw_name, reply["allUsers"])
        self.assertIn(grp.getgrgid(os.getegid()).gr_name, reply["allGroups"])
        self.assertEqual(sorted(set(reply["allGroups"])), reply["allGroups"])

class PeekTests(HelperTestCase):
    def peek(self, path, limit=None):
        req = {"id": self.next_id(), "op": "peek", "path": path}
        if limit:
            req["limit"] = limit
        return self.helper.call(req)

    def test_peek_text(self):
        target = self.path("config.yml")
        with open(target, "w") as f:
            f.write("name: omafile\nlist:\n  - one\n")
        msgs = self.peek(target)
        peek = [m for m in msgs if m["t"] == "peek"][0]
        self.assertFalse(peek["binary"])
        self.assertFalse(peek["truncated"])
        self.assertEqual(peek["text"], "name: omafile\nlist:\n  - one\n")

    def test_peek_truncates(self):
        target = self.path("long.txt")
        with open(target, "w") as f:
            f.write("x" * 100)
        peek = [m for m in self.peek(target, 10) if m["t"] == "peek"][0]
        self.assertTrue(peek["truncated"])
        self.assertEqual(peek["text"], "x" * 10)

    def test_peek_binary(self):
        target = self.path("blob.bin")
        with open(target, "wb") as f:
            f.write(b"\x7fELF\x00\x01\x02")
        peek = [m for m in self.peek(target) if m["t"] == "peek"][0]
        self.assertTrue(peek["binary"])
        self.assertEqual(peek["text"], "")

    def test_peek_directory_errors(self):
        msgs = self.peek(self.root)
        self.assertEqual([m for m in msgs if m["t"] == "error"][0]["code"], "EISDIR")

FAKE_THUMBNAILER = """#!/usr/bin/env python3
import struct, sys, zlib
with open(sys.argv[3], "a") as log:
    log.write(sys.argv[1] + "\\n")
if sys.argv[4] == "fail":
    sys.exit(1)
if sys.argv[4] == "slow":
    import time
    time.sleep(30)
def chunk(kind, body):
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xffffffff)
data = b"\\x89PNG\\r\\n\\x1a\\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
data += chunk(b"IDAT", zlib.compress(b"\\x00\\x00\\x00\\x00\\x00")) + chunk(b"IEND", b"")
with open(sys.argv[2], "wb") as out:
    out.write(data)
"""

def png_meta(path):
    with open(path, "rb") as f:
        data = f.read()[8:]
    meta = {}
    while data:
        length = int.from_bytes(data[:4], "big")
        kind = data[4:8]
        body = data[8:8 + length]
        if kind == b"tEXt":
            key, value = body.split(b"\0", 1)
            meta[key.decode("latin-1")] = value.decode("latin-1")
        data = data[12 + length:]
        if kind == b"IEND":
            break
    return meta

FAKE_WL_PASTE = """#!/usr/bin/env python3
import os, sys
root = os.environ["FAKE_CLIP_DIR"]
args = sys.argv[1:]
if "--list-types" in args:
    sys.stdout.write("\\n".join(sorted(n.replace("%", "/") for n in os.listdir(root))) + "\\n")
    sys.exit(0)
mime = args[args.index("--type") + 1]
path = os.path.join(root, mime.replace("/", "%"))
if not os.path.exists(path):
    sys.exit(1)
sys.stdout.buffer.write(open(path, "rb").read())
"""

class ClipboardImageTests(HelperTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "files")
        os.makedirs(self.root)
        self.clip = os.path.join(self.tmp.name, "clip")
        os.makedirs(self.clip)
        bindir = os.path.join(self.tmp.name, "bin")
        os.makedirs(bindir)
        tool = os.path.join(bindir, "wl-paste")
        with open(tool, "w") as f:
            f.write(FAKE_WL_PASTE.replace('os.environ["FAKE_CLIP_DIR"]', repr(self.clip)))
        os.chmod(tool, 0o755)
        self.helper = Helper(overrides={"programs": {"wl-paste": tool}})
        self._next_id = 1

    def offer(self, mime, data):
        with open(os.path.join(self.clip, mime.replace("/", "%")), "wb") as f:
            f.write(data)

    def read(self):
        msgs = self.helper.call({"id": self.next_id(), "op": "clipget"})
        self.assertEqual(msgs[-1]["t"], "done", msgs)
        return [m for m in msgs if m["t"] == "done"][0]

    def test_gnome_cut_list(self):
        self.offer("x-special/gnome-copied-files", b"cut\nfile:///tmp/a%20b.txt\nfile:///tmp/c")
        self.offer("text/uri-list", b"file:///tmp/ignored\r\n")
        clip = self.read()
        self.assertEqual(clip["mode"], "cut")
        self.assertEqual(clip["paths"], ["/tmp/a b.txt", "/tmp/c"])

    def test_plain_uri_list_is_a_copy(self):
        self.offer("text/uri-list", b"file://localhost/tmp/one\r\nfile://elsewhere/tmp/two\r\n")
        clip = self.read()
        self.assertEqual(clip["mode"], "copy")
        self.assertEqual(clip["paths"], ["/tmp/one"])

    def test_image_is_offered_and_saved_with_a_unique_name(self):
        self.offer("image/png", b"\\x89PNG fake")
        self.offer("text/plain", b"hello")
        clip = self.read()
        self.assertEqual(clip["paths"], [])
        self.assertEqual(clip["image"], "image/png")
        open(os.path.join(self.root, "Pasted image.png"), "w").close()
        msgs = self.helper.call({"id": self.next_id(), "op": "clipimage", "dest": self.root, "type": "image/png"})
        saved = [m for m in msgs if m["t"] == "clipimage"][0]["path"]
        self.assertEqual(saved, os.path.join(self.root, "Pasted image 2.png"))
        with open(saved, "rb") as f:
            self.assertEqual(f.read(), b"\\x89PNG fake")

    def test_empty_clipboard(self):
        clip = self.read()
        self.assertEqual(clip["paths"], [])
        self.assertEqual(clip["image"], "")

class ThumbnailTests(HelperTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "files")
        os.makedirs(self.root)
        self.cache = os.path.join(self.tmp.name, "cache")
        data = os.path.join(self.tmp.name, "data")
        os.makedirs(os.path.join(data, "thumbnailers"))
        self.log = os.path.join(self.tmp.name, "runs.log")
        script = os.path.join(self.tmp.name, "fake-thumbnailer")
        with open(script, "w") as f:
            f.write(FAKE_THUMBNAILER)
        os.chmod(script, 0o755)
        for name, mime, mode in (("ok", "video/mp4", "ok"), ("bad", "video/x-msvideo", "fail"),
                                ("slow", "video/webm", "slow")):
            with open(os.path.join(data, "thumbnailers", name + ".thumbnailer"), "w") as f:
                f.write("[Thumbnailer Entry]\nTryExec=%s\nExec=%s %%i %%o %s %s\nMimeType=%s;\n"
                        % (script, script, self.log, mode, mime))
        self.helper = Helper(env={"XDG_CACHE_HOME": self.cache, "XDG_DATA_HOME": data,
                                  "XDG_DATA_DIRS": os.path.join(self.tmp.name, "none")},
                             overrides={"thumbnailers": os.path.join(data, "thumbnailers"),
                                        "programs": {"fake-thumbnailer": script}})
        self._next_id = 1

    def runs(self):
        try:
            with open(self.log) as f:
                return len(f.read().splitlines())
        except FileNotFoundError:
            return 0

    def thumb(self, path, size="large"):
        return self.helper.call({"id": self.next_id(), "op": "thumb", "path": path, "size": size})

    def make(self, name):
        target = self.path(name)
        with open(target, "wb") as f:
            f.write(b"not really a video")
        return target

    def uri(self, path):
        return "file://" + urllib.parse.quote(path, safe="/!$&'()*+,;=:@")

    def test_thumbtypes_lists_supported_extensions(self):
        msgs = self.helper.call({"id": self.next_id(), "op": "thumbtypes"})
        exts = [m for m in msgs if m["t"] == "thumbtypes"][0]["exts"]
        self.assertIn("mp4", exts)
        self.assertIn("avi", exts)
        self.assertNotIn("txt", exts)

    def test_generates_once_and_caches(self):
        target = self.make("my clip #1.mp4")
        msgs = self.thumb(target)
        self.assertEqual(msgs[-1]["t"], "done", msgs)
        out = [m for m in msgs if m["t"] == "thumb"][0]["thumb"]
        uri = self.uri(target)
        self.assertEqual(out, os.path.join(self.cache, "thumbnails", "large",
                                           hashlib.md5(uri.encode()).hexdigest() + ".png"))
        meta = png_meta(out)
        self.assertEqual(meta["Thumb::URI"], uri)
        self.assertIn("%20clip%20%231.mp4", uri)
        self.assertEqual(meta["Thumb::MTime"], str(int(os.stat(target).st_mtime)))
        self.assertEqual(stat.S_IMODE(os.stat(out).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.cache, "thumbnails")).st_mode), 0o700)
        self.assertEqual([m for m in self.thumb(target) if m["t"] == "thumb"][0]["thumb"], out)
        self.assertEqual(self.runs(), 1)

    def test_reuses_larger_thumbnail_from_other_apps(self):
        target = self.make("clip.mp4")
        first = [m for m in self.thumb(target, "x-large") if m["t"] == "thumb"][0]["thumb"]
        self.assertIn("/x-large/", first)
        again = [m for m in self.thumb(target, "large") if m["t"] == "thumb"][0]["thumb"]
        self.assertEqual(again, first)
        self.assertEqual(self.runs(), 1)

    def test_changed_file_is_thumbnailed_again(self):
        target = self.make("clip.mp4")
        self.thumb(target)
        os.utime(target, (1000000000, 1000000000))
        out = [m for m in self.thumb(target) if m["t"] == "thumb"][0]["thumb"]
        self.assertEqual(png_meta(out)["Thumb::MTime"], "1000000000")
        self.assertEqual(self.runs(), 2)

    def test_failure_is_remembered(self):
        target = self.make("broken.avi")
        msgs = self.thumb(target)
        self.assertEqual(msgs[-1]["code"], "EUNSUPPORTED")
        self.assertEqual(self.thumb(target)[-1]["code"], "EUNSUPPORTED")
        self.assertEqual(self.runs(), 1)
        fail_dir = os.path.join(self.cache, "thumbnails", "fail")
        self.assertEqual(len(os.listdir(fail_dir)), 1)

    def test_unknown_type_is_unsupported(self):
        target = self.make("notes.xyz123")
        self.assertEqual(self.thumb(target)[-1]["code"], "EUNSUPPORTED")
        self.assertEqual(self.runs(), 0)

    def test_cancel_stops_the_thumbnailer(self):
        target = self.make("long.webm")
        req_id = self.next_id()
        self.helper.send({"id": req_id, "op": "thumb", "path": target, "size": "large"})
        deadline = time.time() + 5
        while self.runs() == 0 and time.time() < deadline:
            time.sleep(0.05)
        self.helper.send({"id": self.next_id(), "op": "cancel", "target": req_id})
        start = time.time()
        msgs = self.helper.collect_until(req_id, timeout=5)
        self.assertEqual(msgs[-1]["code"], "ECANCELED")
        self.assertLess(time.time() - start, 3)
        self.assertFalse(os.path.exists(os.path.join(self.cache, "thumbnails", "fail")))

    def test_relative_path_is_rejected(self):
        self.assertEqual(self.thumb("clip.mp4")[-1]["code"], "EINVAL")

class PollWatchTests(HelperTestCase):
    def setUp(self):
        super().setUp()
        self.helper.close()
        self.helper = Helper(overrides={"force_poll": True})

    def test_poll_watch_names_what_changed(self):
        keep = self.path("keep.txt")
        grow = self.path("grow.bin")
        for p in (keep, grow):
            with open(p, "w") as f:
                f.write("x")
        req = self.next_id()
        self.helper.send({"id": req, "op": "watch", "path": self.root})
        time.sleep(2.3)
        with open(grow, "a") as f:
            f.write("more data")
        with open(self.path("new.txt"), "w") as f:
            f.write("n")
        deadline = time.time() + 6
        changed = None
        while time.time() < deadline and changed is None:
            try:
                obj = self.helper.q.get(timeout=0.5)
            except queue.Empty:
                continue
            if obj.get("id") == req and obj.get("t") == "changed":
                changed = obj
        self.assertIsNotNone(changed, "poll watch reported a change")
        self.assertEqual(changed["names"], ["grow.bin", "new.txt"])
        self.helper.send({"id": self.next_id(), "op": "unwatch", "path": self.root})

class GvfsTests(HelperTestCase):
    def setUp(self):
        super().setUp()
        self.helper.close()
        self.share = self.path("gvfs", "smb-share:server=nas,share=media")
        os.makedirs(os.path.join(self.share, "sub"))
        with open(os.path.join(self.share, "a.txt"), "w") as f:
            f.write("hello")
        os.symlink("a.txt", os.path.join(self.share, "link"))
        self.helper = Helper(env={"XDG_RUNTIME_DIR": self.root}, overrides={"force_poll": True})

    def test_gvfs_listing_skips_the_per_entry_stat(self):
        msgs = self.helper.call({"id": self.next_id(), "op": "list", "path": self.share, "hidden": False})
        entries = {e[0]: e for m in msgs if m["t"] == "entries" for e in m["c"]}
        self.assertEqual(entries["a.txt"][1:4], ["f", 0, 0])
        self.assertEqual(entries["sub"][1:4], ["d", 0, 0])
        self.assertEqual(entries["link"][1], "l")
        self.assertEqual(self.terminal(msgs)["total"], 3)
        local = self.helper.call({"id": self.next_id(), "op": "list", "path": self.root, "hidden": False})
        gvfs = [e for m in local if m["t"] == "entries" for e in m["c"] if e[0] == "gvfs"][0]
        self.assertNotEqual(gvfs[3], 0)

    def test_gvfs_poll_compares_names_only(self):
        req = self.next_id()
        self.helper.send({"id": req, "op": "watch", "path": self.share})
        time.sleep(2.3)
        with open(os.path.join(self.share, "a.txt"), "a") as f:
            f.write("edited in place")
        time.sleep(2.5)
        with open(os.path.join(self.share, "new.txt"), "w") as f:
            f.write("n")
        deadline = time.time() + 6
        changed = None
        while time.time() < deadline and changed is None:
            try:
                obj = self.helper.q.get(timeout=0.5)
            except queue.Empty:
                continue
            if obj.get("id") == req and obj.get("t") == "changed":
                changed = obj
        self.assertIsNotNone(changed)
        self.assertEqual(changed["names"], ["new.txt"])
        self.helper.send({"id": self.next_id(), "op": "unwatch", "path": self.share})

class FolderConflictTests(HelperTestCase):
    def write(self, spec):
        for name, text in spec.items():
            path = self.path(name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(text)

    def read(self, name):
        with open(self.path(name)) as f:
            return f.read()

    def run_job(self, op, sources, dest, answers):
        req = self.next_id()
        self.helper.send({"id": req, "op": op, "sources": [self.path(s) for s in sources], "dest": self.path(dest), "conflict": "ask"})
        answers = list(answers)
        asked = []
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                msg = self.helper.q.get(timeout=0.5)
            except queue.Empty:
                continue
            if msg.get("id") != req:
                continue
            if msg["t"] == "conflict":
                asked.append(("folders " if msg["folders"] else "") + os.path.basename(msg["dest"]))
                action = answers.pop(0)
                self.helper.send({"id": req, "op": "resolve", "action": action.rstrip("*"), "applyAll": action.endswith("*"), "seq": msg["seq"]})
            elif msg["t"] in ("done", "error"):
                return asked, msg
        self.fail("the job did not finish")

    def two_folders(self):
        self.write({"s/a/one": "src", "s/a/both": "src", "s/a/sub/deep": "src",
                    "d/a/two": "dst", "d/a/both": "dst", "d/a/sub/keep": "dst"})

    def test_merge_copies_into_the_folder_and_asks_only_about_clashes(self):
        self.two_folders()
        asked, end = self.run_job("copy", ["s/a"], "d", ["merge", "overwrite"])
        self.assertEqual(asked, ["folders a", "both"], "the nested folder does not ask again")
        self.assertEqual((self.read("d/a/both"), self.read("d/a/two"), self.read("d/a/one")), ("src", "dst", "src"))
        self.assertEqual((self.read("d/a/sub/deep"), self.read("d/a/sub/keep")), ("src", "dst"))
        self.assertEqual(self.read("s/a/both"), "src")
        self.assertEqual(end["created"], [], "merged folders stay out of undo")

    def test_merge_on_a_move_empties_the_source_folder(self):
        self.two_folders()
        asked, end = self.run_job("move", ["s/a"], "d", ["merge", "overwrite"])
        self.assertEqual(asked, ["folders a", "both"])
        self.assertEqual(self.read("d/a/both"), "src")
        self.assertEqual(self.read("d/a/sub/keep"), "dst")
        self.assertFalse(os.path.exists(self.path("s/a")))
        self.assertEqual(end["errors"], [])

    def test_merge_keeps_the_existing_folders_mode_and_times(self):
        for op in ("copy", "move"):
            for side in ("s", "d"):
                shutil.rmtree(self.path(side), ignore_errors=True)
            self.two_folders()
            os.chmod(self.path("s/a"), 0o777)
            os.utime(self.path("s/a"), (1_500_000_000, 1_500_000_000))
            os.chmod(self.path("d/a"), 0o700)
            self.run_job(op, ["s/a"], "d", ["merge", "skip"])
            st = os.stat(self.path("d/a"))
            self.assertEqual(stat.S_IMODE(st.st_mode), 0o700, op)
            self.assertNotEqual(st.st_mtime, 1_500_000_000, op)

    def test_merge_on_a_move_leaves_what_you_skip_behind(self):
        self.two_folders()
        self.run_job("move", ["s/a"], "d", ["merge", "skip"])
        self.assertEqual(self.read("s/a/both"), "src")
        self.assertEqual(self.read("d/a/both"), "dst")
        self.assertFalse(os.path.exists(self.path("s/a/one")))

    def test_replace_asks_again_and_keep_both_still_works(self):
        self.two_folders()
        asked, _ = self.run_job("copy", ["s/a"], "d", ["overwrite", "rename"])
        self.assertEqual(asked, ["folders a", "a"])
        self.assertEqual(self.read("d/a/two"), "dst")
        self.assertEqual(self.read("d/a (1)/one"), "src")

    def test_replace_takes_the_old_folder_away(self):
        self.two_folders()
        self.run_job("copy", ["s/a"], "d", ["overwrite", "overwrite"])
        self.assertFalse(os.path.exists(self.path("d/a/two")))
        self.assertEqual(self.read("d/a/one"), "src")

    def test_any_other_answer_about_folders_cancels(self):
        self.two_folders()
        for answer in ("cancel", "skip", "rename"):
            asked, end = self.run_job("copy", ["s/a"], "d", [answer])
            self.assertEqual(asked, ["folders a"])
            self.assertEqual(end["code"], "ECANCELED")
        self.assertEqual(self.read("d/a/both"), "dst")

    def test_a_file_clash_does_not_ask_about_folders(self):
        self.write({"s/x.txt": "new", "s/fresh/f": "f", "d/x.txt": "old"})
        asked, _ = self.run_job("copy", ["s/x.txt", "s/fresh"], "d", ["overwrite"])
        self.assertEqual(asked, ["x.txt"])

    def test_skip_for_all_also_skips_a_later_folder_clash(self):
        self.write({"s/x.txt": "new", "s/z/f": "f", "d/x.txt": "old", "d/z/g": "g"})
        asked, end = self.run_job("copy", ["s/x.txt", "s/z"], "d", ["skip*"])
        self.assertEqual(asked, ["x.txt"])
        self.assertEqual(end["skipped"], 2)
        self.assertFalse(os.path.exists(self.path("d/z/f")))

    def test_skip_for_all_inside_a_merge_keeps_merging_later_folders(self):
        self.write({"s/a/m": "new", "s/a/n/new": "new", "d/a/m": "old", "d/a/n/old": "old"})
        asked, _ = self.run_job("copy", ["s/a"], "d", ["merge", "skip*"])
        self.assertEqual(asked, ["folders a", "m"])
        self.assertEqual(self.read("d/a/m"), "old")
        self.assertEqual(self.read("d/a/n/new"), "new")

    def test_replace_for_all_asks_before_a_file_replaces_a_folder(self):
        self.write({"s/a": "new", "s/b": "file", "d/a": "old", "d/b/precious": "keep"})
        asked, _ = self.run_job("copy", ["s/a", "s/b"], "d", ["overwrite*", "skip"])
        self.assertEqual(asked, ["a", "b"])
        self.assertEqual(self.read("d/a"), "new")
        self.assertEqual(self.read("d/b/precious"), "keep")

    def test_cancelling_reports_what_was_already_done(self):
        for op in ("copy", "move"):
            self.write({"s/one": "1", "s/x": "new", "d/x": "old"})
            asked, end = self.run_job(op, ["s/one", "s/x"], "d", ["cancel"])
            self.assertEqual(asked, ["x"], op)
            self.assertEqual(end["code"], "ECANCELED", op)
            self.assertEqual(end["created"], [{"source": self.path("s/one"), "path": self.path("d/one")}], op)
            self.assertEqual(end["copied"], 1, op)
            os.remove(self.path("d/one"))

    def test_a_destination_replaced_during_the_prompt_is_asked_about_again(self):
        self.write({"s/x.txt": "new", "d/x.txt": "old"})
        req = self.next_id()
        self.helper.send({"id": req, "op": "copy", "sources": [self.path("s/x.txt")], "dest": self.path("d"), "conflict": "ask"})
        prompts = 0
        while True:
            msg = self.helper.q.get(timeout=10)
            if msg.get("id") != req or msg["t"] not in ("conflict", "done", "error"):
                continue
            if msg["t"] != "conflict":
                break
            prompts += 1
            if prompts == 1:
                self.write({"d/x.tmp": "theirs"})
                os.replace(self.path("d/x.tmp"), self.path("d/x.txt"))
            self.helper.send({"id": req, "op": "resolve", "action": "overwrite" if prompts == 1 else "skip", "applyAll": False, "seq": msg["seq"]})
        self.assertEqual(prompts, 2)
        self.assertEqual(self.read("d/x.txt"), "theirs", "what was not shown is never replaced")

    def test_replace_for_all_on_a_file_never_replaces_a_folder_without_asking(self):
        self.write({"s/a.txt": "src", "s/DirA/new": "src", "s/DirB/new": "src",
                    "d/a.txt": "dst", "d/DirA/old": "dst", "d/DirB/old": "dst"})
        asked, end = self.run_job("copy", ["s/a.txt", "s/DirA", "s/DirB"], "d", ["overwrite*", "overwrite", "skip", "skip"])
        self.assertEqual(asked, ["a.txt", "folders DirA", "DirA", "DirB"])
        self.assertEqual(self.read("d/a.txt"), "src")
        self.assertEqual((self.read("d/DirA/old"), self.read("d/DirB/old")), ("dst", "dst"))
        self.assertEqual(end["skipped"], 2)

    def test_replace_for_all_on_a_folder_replaces_later_folders(self):
        self.write({"s/DirA/new": "src", "s/DirB/new": "src", "d/DirA/old": "dst", "d/DirB/old": "dst"})
        asked, _ = self.run_job("copy", ["s/DirA", "s/DirB"], "d", ["overwrite", "overwrite*"])
        self.assertEqual(asked, ["folders DirA", "DirA"])
        self.assertEqual(sorted(os.listdir(self.path("d/DirA"))), ["new"])
        self.assertEqual(sorted(os.listdir(self.path("d/DirB"))), ["new"])

    def test_an_unattended_overwrite_move_merges_folders(self):
        self.two_folders()
        msgs = self.helper.call({"id": self.next_id(), "op": "move", "sources": [self.path("s/a")],
                                 "dest": self.path("d"), "conflict": "overwrite"})
        self.assertEqual(self.terminal(msgs)["errors"], [])
        self.assertEqual((self.read("d/a/two"), self.read("d/a/both"), self.read("d/a/sub/keep")), ("dst", "src", "dst"))

    def test_replace_for_all_still_asks_about_a_later_folder(self):
        self.write({"s/a": "new", "s/z/f": "f", "d/a": "old", "d/z/g": "g"})
        asked, _ = self.run_job("copy", ["s/a", "s/z"], "d", ["overwrite*", "merge"])
        self.assertEqual(asked, ["a", "folders z"])
        self.assertEqual(self.read("d/z/g"), "g")

    def test_a_folder_is_not_replaced_by_something_inside_it(self):
        for op in ("copy", "move"):
            self.write({"p/p/data": "only copy", "p/other": "other"})
            asked, end = self.run_job(op, ["p/p"], "", ["overwrite", "overwrite"])
            self.assertEqual(asked, ["folders p", "p"], op)
            self.assertEqual(self.read("p/p/data"), "only copy", op)
            self.assertEqual(self.read("p/other"), "other", op)
            self.assertEqual(len(end["errors"]), 1, op)

    def test_a_file_does_not_replace_the_folder_it_is_in(self):
        self.write({"p/p": "inner", "p/other": "other"})
        asked, end = self.run_job("move", ["p/p"], "", ["overwrite"])
        self.assertEqual(asked, ["p"])
        self.assertEqual(self.read("p/p"), "inner")
        self.assertEqual(len(end["errors"]), 1)

    def test_merging_a_folder_out_of_itself_lifts_its_contents(self):
        self.write({"p/p/data": "inner", "p/other": "other"})
        self.run_job("move", ["p/p"], "", ["merge"])
        self.assertEqual(self.read("p/data"), "inner")
        self.assertEqual(self.read("p/other"), "other")
        self.assertFalse(os.path.exists(self.path("p/p")))

    def test_a_folder_cannot_go_inside_itself(self):
        for op in ("copy", "move"):
            for dest in ("a", "a/a", "a/b"):
                self.write({"a/f": "x", "a/a/g": "y", "a/b/h": "z"})
                asked, end = self.run_job(op, ["a"], dest, [])
                self.assertEqual(asked, [], (op, dest))
                self.assertEqual(end["t"], "done", (op, dest))
                self.assertEqual(end["copied"], 0, (op, dest))
                self.assertEqual(len(end["errors"]), 1, (op, dest))
                self.assertFalse(os.path.exists(self.path("a/a/a")), (op, dest))
                self.assertFalse(os.path.exists(self.path("a/b/a")), (op, dest))

    def test_the_old_merge_of_an_unattended_overwrite_is_unchanged(self):
        self.two_folders()
        msgs = self.helper.call({"id": self.next_id(), "op": "copy", "sources": [self.path("s/a")],
                                 "dest": self.path("d"), "conflict": "overwrite"})
        self.assertEqual(self.terminal(msgs)["t"], "done")
        self.assertEqual(self.read("d/a/two"), "dst")
        self.assertEqual(self.read("d/a/both"), "src")

class BookmarkTests(HelperTestCase):
    def setUp(self):
        super().setUp()
        self.helper.close()
        self.config = tempfile.mkdtemp()
        self.helper = Helper(env={"XDG_CONFIG_HOME": self.config})
        self.file = os.path.join(self.config, "gtk-3.0", "bookmarks")

    def tearDown(self):
        super().tearDown()
        shutil.rmtree(self.config, ignore_errors=True)

    def read(self):
        msgs = self.helper.call({"id": self.next_id(), "op": "bookmarks"})
        return [m for m in msgs if m["t"] == "bookmarks"][0]

    def test_reads_gtk_bookmarks_and_keeps_other_lines(self):
        os.makedirs(os.path.dirname(self.file))
        with open(self.file, "w") as f:
            f.write("file:///home/me/Projects Projects\nsftp://laptop/home/me Laptop\nfile:///tmp/my%20docs\n")
        items = self.read()["items"]
        self.assertEqual(items, [{"path": "/home/me/Projects", "label": "Projects"},
                                 {"path": "/tmp/my docs", "label": ""}])
        msgs = self.helper.call({"id": self.next_id(), "op": "setbookmarks", "items": [
            {"path": "/tmp/my docs", "label": "Docs"}, {"path": "/srv/a b#c", "label": ""}]})
        self.assertEqual(msgs[-1]["t"], "done", msgs)
        with open(self.file) as f:
            self.assertEqual(f.read(), "file:///tmp/my%20docs Docs\nfile:///srv/a%20b%23c\nsftp://laptop/home/me Laptop\n")

    def test_missing_file_is_empty_and_folder_is_created(self):
        info = self.read()
        self.assertEqual(info["items"], [])
        self.assertTrue(os.path.isdir(info["dir"]))

def load_helper_module():
    loader = importlib.machinery.SourceFileLoader("omafile_helper_module", HELPER_PATH)
    module = type(sys)("omafile_helper_module")
    module.__file__ = HELPER_PATH
    loader.exec_module(module)
    return module

class MountTargetTests(unittest.TestCase):
    def setUp(self):
        self.helper = load_helper_module()
        self.tmp = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.tmp, "home", "menno"))
        with open(os.path.join(self.tmp, "home", "menno", "notes.txt"), "w") as f:
            f.write("x")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def fake_gio(self, local):
        class Result:
            returncode = 0
            stdout = "type: directory\nuri: sftp://laptop/x\nlocal path: %s\nattributes:\n" % local
            stderr = ""
        self.helper.run_trusted = lambda name, args, **kw: Result()

    def test_opens_the_folder_in_the_address(self):
        self.fake_gio(os.path.join(self.tmp, "home", "menno"))
        self.assertEqual(self.helper.gio_local_folder("ssh://laptop/home/menno"), os.path.join(self.tmp, "home", "menno"))

    def test_an_address_to_a_file_opens_its_folder(self):
        self.fake_gio(os.path.join(self.tmp, "home", "menno", "notes.txt"))
        self.assertEqual(self.helper.gio_local_folder("ssh://laptop/home/menno/notes.txt"), os.path.join(self.tmp, "home", "menno"))

    def test_unknown_paths_fall_back(self):
        self.fake_gio(os.path.join(self.tmp, "missing"))
        self.assertEqual(self.helper.gio_local_folder("ssh://laptop/missing"), "")

class CountTests(HelperTestCase):
    def test_counts_folder_items(self):
        full = self.path("full")
        os.makedirs(full)
        for name in ("a", "b", ".hidden"):
            open(os.path.join(full, name), "w").close()
        empty = self.path("empty")
        os.makedirs(empty)
        missing = self.path("missing")
        msgs = self.helper.call({"id": self.next_id(), "op": "counts", "paths": [full, empty, missing]})
        counts = [m for m in msgs if m["t"] == "counts"][0]["counts"]
        self.assertEqual(counts, {full: 2, empty: 0, missing: -1})
        msgs = self.helper.call({"id": self.next_id(), "op": "counts", "paths": [full], "hidden": True})
        self.assertEqual([m for m in msgs if m["t"] == "counts"][0]["counts"][full], 3)

class SymlinkTests(HelperTestCase):
    def test_symlink_kinds(self):
        target_dir = self.path("realdir")
        os.makedirs(target_dir)
        target_file = self.path("realfile")
        with open(target_file, "w") as f:
            f.write("x")
        dir_link = self.path("dirlink")
        file_link = self.path("filelink")
        broken_link = self.path("brokenlink")
        os.symlink(target_dir, dir_link)
        os.symlink(target_file, file_link)
        os.symlink(self.path("nowhere"), broken_link)
        msgs = self.helper.call({"id": self.next_id(), "op": "list", "path": self.root, "hidden": False})
        entries = {e[0]: e for m in msgs if m["t"] == "entries" for e in m["c"]}
        self.assertEqual(entries["dirlink"][1], "L")
        self.assertEqual(entries["filelink"][1], "l")
        self.assertEqual(entries["brokenlink"][1], "b")

class DuTests(HelperTestCase):
    def test_du_totals(self):
        os.makedirs(self.path("a", "b"))
        with open(self.path("f1"), "wb") as f:
            f.write(b"x" * 100)
        with open(self.path("a", "f2"), "wb") as f:
            f.write(b"y" * 250)
        with open(self.path("a", "b", "f3"), "wb") as f:
            f.write(b"z" * 50)
        msgs = self.helper.call({"id": self.next_id(), "op": "du", "path": self.root})
        du_msgs = [m for m in msgs if m["t"] == "du"]
        self.assertTrue(du_msgs)
        final = du_msgs[-1]
        self.assertFalse(final["partial"])
        self.assertEqual(final["bytes"], 400)
        self.assertEqual(final["files"], 3)
        self.assertEqual(final["dirs"], 2)
        done = self.terminal(msgs)
        self.assertEqual(done["t"], "done")

class FreespaceTests(HelperTestCase):
    def test_freespace(self):
        msgs = self.helper.call({"id": self.next_id(), "op": "freespace", "path": self.root})
        space = [m for m in msgs if m["t"] == "space"][0]
        self.assertGreaterEqual(space["total"], space["free"])
        self.assertGreaterEqual(space["free"], 0)
        self.assertIsInstance(space["mount"], str)

class MkdirMkfileRenameTests(HelperTestCase):
    def test_mkdir(self):
        newdir = self.path("newdir")
        msgs = self.helper.call({"id": self.next_id(), "op": "mkdir", "path": newdir})
        self.assertEqual(self.terminal(msgs)["t"], "done")
        self.assertTrue(os.path.isdir(newdir))

    def test_mkfile(self):
        newfile = self.path("newfile.txt")
        msgs = self.helper.call({"id": self.next_id(), "op": "mkfile", "path": newfile})
        self.assertEqual(self.terminal(msgs)["t"], "done")
        self.assertTrue(os.path.isfile(newfile))

    def test_mkfile_exists_errors(self):
        newfile = self.path("dup.txt")
        with open(newfile, "w") as f:
            f.write("x")
        msgs = self.helper.call({"id": self.next_id(), "op": "mkfile", "path": newfile})
        err = self.terminal(msgs)
        self.assertEqual(err["t"], "error")
        self.assertEqual(err["code"], "EEXIST")

    def test_symlink_points_at_the_target_given(self):
        target = self.file_target("target.txt")
        link = self.path("link.txt")
        msgs = self.helper.call({"id": self.next_id(), "op": "symlink", "target": target, "path": link})
        done = self.terminal(msgs)
        self.assertEqual(done["t"], "done")
        self.assertEqual(done["path"], link)
        self.assertEqual(os.readlink(link), target)

    def test_symlink_never_replaces_an_existing_name(self):
        target = self.file_target("target.txt")
        link = self.file_target("taken.txt")
        msgs = self.helper.call({"id": self.next_id(), "op": "symlink", "target": target, "path": link})
        err = self.terminal(msgs)
        self.assertEqual(err["code"], "EEXIST")
        self.assertFalse(os.path.islink(link), "the existing file is still itself")

    def file_target(self, name):
        made = self.path(name)
        with open(made, "w") as f:
            f.write("x")
        return made

    def test_rename(self):
        old = self.path("old.txt")
        with open(old, "w") as f:
            f.write("content")
        msgs = self.helper.call({"id": self.next_id(), "op": "rename", "path": old, "newName": "new.txt"})
        done = self.terminal(msgs)
        self.assertEqual(done["t"], "done")
        self.assertTrue(os.path.isfile(self.path("new.txt")))
        self.assertFalse(os.path.exists(old))

    def test_rename_rejects_separator(self):
        old = self.path("old2.txt")
        with open(old, "w") as f:
            f.write("content")
        msgs = self.helper.call({"id": self.next_id(), "op": "rename", "path": old, "newName": "a/b"})
        err = self.terminal(msgs)
        self.assertEqual(err["t"], "error")
        self.assertEqual(err["code"], "EINVAL")
        self.assertTrue(os.path.isfile(old))

class DeleteTests(HelperTestCase):
    def test_delete_file_and_dir(self):
        f1 = self.path("f1.txt")
        with open(f1, "w") as f:
            f.write("x")
        d1 = self.path("d1")
        os.makedirs(d1)
        with open(os.path.join(d1, "inner.txt"), "w") as f:
            f.write("y")
        msgs = self.helper.call({"id": self.next_id(), "op": "delete", "paths": [f1, d1]})
        done = self.terminal(msgs)
        self.assertEqual(done["t"], "done")
        for r in done["results"]:
            self.assertTrue(r["ok"])
        self.assertFalse(os.path.exists(f1))
        self.assertFalse(os.path.exists(d1))

class CopyTests(HelperTestCase):
    def test_copy_with_progress(self):
        src = self.path("src.bin")
        with open(src, "wb") as f:
            f.write(os.urandom(4096))
        dest_dir = self.path("dest")
        os.makedirs(dest_dir)
        req_id = self.next_id()
        msgs = self.helper.call({"id": req_id, "op": "copy", "sources": [src], "dest": dest_dir, "conflict": "overwrite"})
        progress_msgs = [m for m in msgs if m["t"] == "progress"]
        self.assertTrue(progress_msgs)
        done = self.terminal(msgs)
        self.assertEqual(done["t"], "done")
        self.assertEqual(done["copied"], 1)
        self.assertEqual(done["skipped"], 0)
        self.assertEqual(done["errors"], [])
        with open(src, "rb") as f:
            src_data = f.read()
        with open(os.path.join(dest_dir, "src.bin"), "rb") as f:
            dst_data = f.read()
        self.assertEqual(src_data, dst_data)

    def _make_conflict(self):
        src = self.path("file.txt")
        with open(src, "w") as f:
            f.write("new content")
        dest_dir = self.path("dest")
        os.makedirs(dest_dir)
        existing = os.path.join(dest_dir, "file.txt")
        with open(existing, "w") as f:
            f.write("old content")
        return src, dest_dir, existing

    def test_copy_conflict_overwrite(self):
        src, dest_dir, existing = self._make_conflict()
        msgs = self.helper.call({"id": self.next_id(), "op": "copy", "sources": [src], "dest": dest_dir, "conflict": "overwrite"})
        done = self.terminal(msgs)
        self.assertEqual(done["copied"], 1)
        with open(existing) as f:
            self.assertEqual(f.read(), "new content")

    def test_copy_conflict_skip(self):
        src, dest_dir, existing = self._make_conflict()
        msgs = self.helper.call({"id": self.next_id(), "op": "copy", "sources": [src], "dest": dest_dir, "conflict": "skip"})
        done = self.terminal(msgs)
        self.assertEqual(done["copied"], 0)
        self.assertEqual(done["skipped"], 1)
        with open(existing) as f:
            self.assertEqual(f.read(), "old content")

    def test_copy_conflict_rename(self):
        src, dest_dir, existing = self._make_conflict()
        msgs = self.helper.call({"id": self.next_id(), "op": "copy", "sources": [src], "dest": dest_dir, "conflict": "rename"})
        done = self.terminal(msgs)
        self.assertEqual(done["copied"], 1)
        renamed = os.path.join(dest_dir, "file (1).txt")
        self.assertTrue(os.path.isfile(renamed))
        with open(renamed) as f:
            self.assertEqual(f.read(), "new content")
        with open(existing) as f:
            self.assertEqual(f.read(), "old content")

    def test_copy_onto_itself_makes_a_copy_even_when_overwriting(self):
        folder = self.path("same")
        os.makedirs(folder)
        src = os.path.join(folder, "file.txt")
        with open(src, "w") as f:
            f.write("keep me")
        msgs = self.helper.call({"id": self.next_id(), "op": "copy", "sources": [src], "dest": folder, "conflict": "overwrite"})
        self.assertEqual(self.terminal(msgs)["copied"], 1)
        with open(src) as f:
            self.assertEqual(f.read(), "keep me")
        self.assertTrue(os.path.isfile(os.path.join(folder, "file (1).txt")))

    def test_move_onto_itself_is_skipped(self):
        folder = self.path("stay")
        os.makedirs(folder)
        src = os.path.join(folder, "file.txt")
        with open(src, "w") as f:
            f.write("keep me")
        msgs = self.helper.call({"id": self.next_id(), "op": "move", "sources": [src], "dest": folder, "conflict": "overwrite"})
        self.assertEqual(self.terminal(msgs)["t"], "done")
        with open(src) as f:
            self.assertEqual(f.read(), "keep me")
        self.assertEqual(os.listdir(folder), ["file.txt"])

    def test_copy_conflict_ask_resolve_overwrite(self):
        src, dest_dir, existing = self._make_conflict()
        req_id = self.next_id()
        self.helper.send({"id": req_id, "op": "copy", "sources": [src], "dest": dest_dir, "conflict": "ask"})
        msgs = []
        conflict_msg = None
        deadline = time.time() + 8
        while time.time() < deadline:
            obj = self.helper.q.get(timeout=8)
            msgs.append(obj)
            if obj.get("t") == "conflict":
                conflict_msg = obj
                break
        self.assertIsNotNone(conflict_msg)
        self.assertEqual(conflict_msg["source"], src)
        self.helper.send({"id": req_id, "op": "resolve", "action": "overwrite", "applyAll": False, "seq": conflict_msg["seq"]})
        rest = self.helper.collect_until(req_id)
        done = rest[-1]
        self.assertEqual(done["t"], "done")
        self.assertEqual(done["copied"], 1)
        with open(existing) as f:
            self.assertEqual(f.read(), "new content")

    def test_copy_conflict_ask_cancel(self):
        src, dest_dir, existing = self._make_conflict()
        req_id = self.next_id()
        self.helper.send({"id": req_id, "op": "copy", "sources": [src], "dest": dest_dir, "conflict": "ask"})
        conflict_msg = None
        deadline = time.time() + 8
        while time.time() < deadline:
            obj = self.helper.q.get(timeout=8)
            if obj.get("t") == "conflict":
                conflict_msg = obj
                break
        self.assertIsNotNone(conflict_msg)
        self.helper.send({"id": req_id, "op": "resolve", "action": "cancel", "applyAll": False, "seq": conflict_msg["seq"]})
        rest = self.helper.collect_until(req_id)
        err = rest[-1]
        self.assertEqual(err["t"], "error")
        self.assertEqual(err["code"], "ECANCELED")

class MoveTests(HelperTestCase):
    def _cross_device_pair(self):
        candidates = []
        for base in ("/dev/shm", os.path.expanduser("~"), "/var/tmp", "/tmp", tempfile.gettempdir()):
            if os.path.isdir(base) and os.access(base, os.W_OK):
                candidates.append(base)
        devs = {}
        for c in candidates:
            try:
                d = os.stat(c).st_dev
            except OSError:
                continue
            devs.setdefault(d, c)
        if len(devs) < 2:
            return None
        vals = list(devs.values())
        return vals[0], vals[1]

    def test_cross_device_move_fallback(self):
        pair = self._cross_device_pair()
        if pair is None:
            self.skipTest("no two distinct filesystems available for a cross-device move test")
        base_a, base_b = pair
        src_root = tempfile.mkdtemp(dir=base_a)
        dest_root = tempfile.mkdtemp(dir=base_b)
        try:
            src_file = os.path.join(src_root, "moveme.txt")
            with open(src_file, "w") as f:
                f.write("cross device payload")
            msgs = self.helper.call({"id": self.next_id(), "op": "move", "sources": [src_file], "dest": dest_root, "conflict": "overwrite"})
            done = self.terminal(msgs)
            self.assertEqual(done["t"], "done")
            self.assertEqual(done["copied"], 1)
            self.assertFalse(os.path.exists(src_file))
            moved = os.path.join(dest_root, "moveme.txt")
            self.assertTrue(os.path.isfile(moved))
            with open(moved) as f:
                self.assertEqual(f.read(), "cross device payload")
        finally:
            shutil.rmtree(src_root, ignore_errors=True)
            shutil.rmtree(dest_root, ignore_errors=True)

@unittest.skipUnless(os.path.isfile("/usr/bin/bsdtar"), "bsdtar is not installed")
class ExtractTests(HelperTestCase):
    def make_zip(self, name, members):
        path = self.path(name)
        with zipfile.ZipFile(path, "w") as z:
            for member, data in members.items():
                z.writestr(member, data)
        return path

    def extract(self, path):
        return self.terminal(self.helper.call({"id": self.next_id(), "op": "extract", "path": path}, timeout=20))

    def leftovers(self):
        return [n for n in os.listdir(self.root) if n.startswith(".omafile-extract-")]

    def test_single_top_level_item_lands_next_to_the_archive(self):
        archive = self.make_zip("one.zip", {"photos/a.txt": "a", "photos/b.txt": "b"})
        done = self.extract(archive)
        self.assertEqual(done["t"], "done")
        self.assertEqual(done["path"], self.path("photos"))
        self.assertEqual(sorted(os.listdir(self.path("photos"))), ["a.txt", "b.txt"])
        self.assertEqual(self.leftovers(), [])

    def test_several_items_go_into_a_folder_named_after_the_archive(self):
        archive = self.make_zip("Holiday.ZIP", {"a.txt": "a", "b.txt": "b"})
        done = self.extract(archive)
        self.assertEqual(done["t"], "done")
        self.assertEqual(done["path"], self.path("Holiday"))
        self.assertEqual(sorted(os.listdir(self.path("Holiday"))), ["a.txt", "b.txt"])

    def test_existing_names_are_kept(self):
        archive = self.make_zip("notes.zip", {"notes.txt": "new"})
        with open(self.path("notes.txt"), "w") as f:
            f.write("old")
        done = self.extract(archive)
        self.assertEqual(done["path"], self.path("notes (1).txt"))
        with open(self.path("notes.txt")) as f:
            self.assertEqual(f.read(), "old")
        with open(self.path("notes (1).txt")) as f:
            self.assertEqual(f.read(), "new")

    def test_a_broken_archive_errors_and_cleans_up(self):
        with open(self.path("broken.zip"), "w") as f:
            f.write("not an archive")
        err = self.extract(self.path("broken.zip"))
        self.assertEqual(err["t"], "error")
        self.assertEqual(err["code"], "EFAIL")
        self.assertEqual(self.leftovers(), [])

    def test_entries_cannot_escape_the_folder(self):
        os.makedirs(self.path("inside"))
        archive = os.path.join(self.path("inside"), "evil.zip")
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("../escaped.txt", "x")
            z.writestr("/tmp/omafile-absolute-test.txt", "x")
        self.extract(archive)
        self.assertFalse(os.path.exists(self.path("escaped.txt")))
        self.assertFalse(os.path.exists("/tmp/omafile-absolute-test.txt"))

    def test_a_folder_is_rejected(self):
        os.makedirs(self.path("folder.zip"))
        err = self.extract(self.path("folder.zip"))
        self.assertEqual(err["t"], "error")
        self.assertEqual(err["code"], "EINVAL")

FAKE_BSDTAR = """#!/usr/bin/env python3
import os, sys, time
assert sys.argv[2] == "-"
archive, work = os.readlink("/proc/self/fd/0"), sys.argv[4]
os.read(0, os.fstat(0).st_size // 2)
sys.stderr.write("x first.txt\\n")
sys.stderr.flush()
time.sleep(30 if "slow" in archive else 0.8)
while os.read(0, 65536):
    pass
open(os.path.join(work, "first.txt"), "w").close()
sys.stderr.write("x second.txt\\n")
"""


class ExtractProgressTests(HelperTestCase):
    def setUp(self):
        super().setUp()
        script = self.path("fake-bsdtar")
        with open(script, "w") as f:
            f.write(FAKE_BSDTAR)
        os.chmod(script, 0o755)
        self.helper.close()
        self.helper = Helper(overrides={"programs": {"bsdtar": script}})

    def archive(self, name):
        target = self.path(name)
        with open(target, "wb") as f:
            f.write(b"x" * 4096)
        return target

    def test_extraction_reports_how_far_it_has_read(self):
        msgs = self.helper.call({"id": self.next_id(), "op": "extract", "path": self.archive("pack.zip")}, timeout=10)
        progress = [m for m in msgs if m["t"] == "progress"]
        self.assertTrue(progress, "progress is reported while extracting")
        halfway = [m for m in progress if m["bytes"] == 2048]
        self.assertTrue(halfway, "bytes read so far in the archive")
        self.assertEqual(halfway[-1]["total"], 4096)
        self.assertEqual(halfway[-1]["files"], 1)
        self.assertEqual(halfway[-1]["current"], "first.txt")
        self.assertTrue(all(m["bytes"] <= 4096 for m in progress))
        self.assertEqual(msgs[-1]["t"], "done")
        self.assertEqual(msgs[-1]["path"], self.path("first.txt"))

    def test_cancel_stops_the_extraction_and_leaves_nothing(self):
        req_id = self.next_id()
        self.helper.send({"id": req_id, "op": "extract", "path": self.archive("slow.zip")})
        deadline = time.time() + 5
        while time.time() < deadline:
            obj = self.helper.q.get(timeout=5)
            if obj.get("t") == "progress":
                break
        self.helper.send({"id": self.next_id(), "op": "cancel", "target": req_id})
        start = time.time()
        msgs = self.helper.collect_until(req_id, timeout=5)
        self.assertEqual(msgs[-1]["code"], "ECANCELED")
        self.assertLess(time.time() - start, 3)
        self.assertEqual([n for n in os.listdir(self.root) if n.startswith(".omafile-extract-")], [])
        self.assertFalse(os.path.exists(self.path("first.txt")))


@unittest.skipUnless(os.path.isfile("/usr/bin/bsdtar"), "bsdtar is not installed")
class CompressTests(HelperTestCase):
    def setUp(self):
        super().setUp()
        os.makedirs(self.path("photos", "trip"))
        with open(self.path("photos", "trip", "a.txt"), "w") as f:
            f.write("a" * 100)
        with open(self.path("notes.txt"), "w") as f:
            f.write("n" * 50)
        with open(self.path("-rf"), "w") as f:
            f.write("dash")

    def compress(self, paths, name):
        return self.helper.call({"id": self.next_id(), "op": "compress", "paths": paths, "name": name}, timeout=20)

    def listing(self, archive):
        out = subprocess.run(["/usr/bin/bsdtar", "-tf", archive], capture_output=True, text=True, check=True)
        return sorted(line.rstrip("/") for line in out.stdout.splitlines())

    def test_items_go_into_an_archive_next_to_them(self):
        for name in ["Archive.zip", "Archive.tar.xz", "Archive.tar.gz", "Archive.7z"]:
            msgs = self.compress([self.path("photos"), self.path("notes.txt"), self.path("-rf")], name)
            self.assertEqual(msgs[-1]["t"], "done", msgs[-1])
            self.assertEqual(msgs[-1]["path"], self.path(name))
            self.assertEqual(self.listing(self.path(name)),
                             ["-rf", "notes.txt", "photos", "photos/trip", "photos/trip/a.txt"])
        self.assertEqual([n for n in os.listdir(self.root) if n.startswith(".omafile-compress-")], [])

    def test_progress_counts_the_bytes_written(self):
        msgs = self.compress([self.path("photos"), self.path("notes.txt")], "Archive.zip")
        progress = [m for m in msgs if m["t"] == "progress"]
        for m in progress:
            self.assertEqual(m["total"], 150)
            self.assertLessEqual(m["bytes"], 150)

    def test_existing_archives_are_never_replaced(self):
        with open(self.path("Archive.tar.xz"), "w") as f:
            f.write("old")
        msgs = self.compress([self.path("notes.txt")], "Archive.tar.xz")
        self.assertEqual(msgs[-1]["path"], self.path("Archive (1).tar.xz"))
        with open(self.path("Archive.tar.xz")) as f:
            self.assertEqual(f.read(), "old")

    def test_round_trip_through_extract(self):
        self.compress([self.path("photos")], "photos.zip")
        shutil.rmtree(self.path("photos"))
        msgs = self.helper.call({"id": self.next_id(), "op": "extract", "path": self.path("photos.zip")}, timeout=20)
        self.assertEqual(msgs[-1]["path"], self.path("photos"))
        with open(self.path("photos", "trip", "a.txt")) as f:
            self.assertEqual(f.read(), "a" * 100)

    def test_bad_requests_are_rejected(self):
        os.makedirs(self.path("other"))
        with open(self.path("other", "x.txt"), "w") as f:
            f.write("x")
        cases = [
            ([self.path("notes.txt"), self.path("other", "x.txt")], "Archive.zip"),
            ([self.path("notes.txt")], "Archive.rar"),
            ([self.path("notes.txt")], "../Archive.zip"),
            ([self.path("notes.txt")], ".zip"),
            (["notes.txt"], "Archive.zip"),
            ([], "Archive.zip"),
        ]
        for paths, name in cases:
            self.assertEqual(self.compress(paths, name)[-1]["code"], "EINVAL", (paths, name))
        self.assertEqual(self.compress([self.path("missing")], "Archive.zip")[-1]["code"], "ENOENT")


FAKE_SLOW_BSDTAR = """#!/usr/bin/env python3
import sys, time
sys.stdin.buffer.read()
sys.stderr.write("a big.bin\\n")
sys.stderr.flush()
time.sleep(30)
"""


class CompressCancelTests(HelperTestCase):
    def test_cancel_stops_compressing_and_leaves_nothing(self):
        script = self.path("fake-bsdtar")
        with open(script, "w") as f:
            f.write(FAKE_SLOW_BSDTAR)
        os.chmod(script, 0o755)
        self.helper.close()
        self.helper = Helper(overrides={"programs": {"bsdtar": script}})
        with open(self.path("big.bin"), "wb") as f:
            f.write(b"x" * 1000)
        req_id = self.next_id()
        self.helper.send({"id": req_id, "op": "compress", "paths": [self.path("big.bin")], "name": "big.zip"})
        deadline = time.time() + 5
        progress = None
        while time.time() < deadline:
            obj = self.helper.q.get(timeout=5)
            if obj.get("t") == "progress" and obj.get("files"):
                progress = obj
                break
        self.assertEqual(progress["bytes"], 1000)
        self.helper.send({"id": self.next_id(), "op": "cancel", "target": req_id})
        msgs = self.helper.collect_until(req_id, timeout=5)
        self.assertEqual(msgs[-1]["code"], "ECANCELED")
        self.assertEqual(sorted(n for n in os.listdir(self.root) if n != "fake-bsdtar"), ["big.bin"])


class TrashTests(HelperTestCase):
    def setUp(self):
        super().setUp()
        self.helper.close()
        self.data_home = tempfile.mkdtemp()
        self.helper = Helper(env={"XDG_DATA_HOME": self.data_home})

    def tearDown(self):
        super().tearDown()
        shutil.rmtree(self.data_home, ignore_errors=True)

    def test_trash_round_trip(self):
        target = self.path("throwaway.txt")
        with open(target, "w") as f:
            f.write("goodbye")
        msgs = self.helper.call({"id": self.next_id(), "op": "trash", "paths": [target]})
        done = self.terminal(msgs)
        self.assertEqual(done["t"], "done")
        self.assertTrue(done["results"][0]["ok"])
        self.assertFalse(os.path.exists(target))
        files_dir = os.path.join(self.data_home, "Trash", "files")
        info_dir = os.path.join(self.data_home, "Trash", "info")
        trashed = os.path.join(files_dir, "throwaway.txt")
        info_file = os.path.join(info_dir, "throwaway.txt.trashinfo")
        self.assertTrue(os.path.isfile(trashed))
        self.assertTrue(os.path.isfile(info_file))
        with open(info_file) as f:
            content = f.read()
        self.assertIn("[Trash Info]", content)
        self.assertIn("Path=%s" % target, content)
        self.assertRegex(content, r"DeletionDate=\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
        item = dict(done["results"][0]["trash"], name="throwaway.txt.trashinfo")
        restore_msgs = self.helper.call({"id": self.next_id(), "op": "restore", "items": [item]})
        rdone = self.terminal(restore_msgs)
        self.assertEqual(rdone["t"], "done")
        self.assertTrue(rdone["results"][0]["ok"])
        self.assertTrue(os.path.isfile(target))
        with open(target) as f:
            self.assertEqual(f.read(), "goodbye")
        self.assertFalse(os.path.exists(trashed))
        self.assertFalse(os.path.exists(info_file))

    def test_deleting_a_trashed_item_removes_its_trashinfo(self):
        target = self.path("gone.txt")
        with open(target, "w") as f:
            f.write("bye")
        self.helper.call({"id": self.next_id(), "op": "trash", "paths": [target]})
        files_dir = os.path.join(self.data_home, "Trash", "files")
        info_file = os.path.join(self.data_home, "Trash", "info", "gone.txt.trashinfo")
        trashed = os.path.join(files_dir, "gone.txt")
        self.assertTrue(os.path.isfile(info_file))
        loose = os.path.join(self.root, "files")
        os.makedirs(loose)
        other = os.path.join(loose, "keep.txt")
        with open(other, "w") as f:
            f.write("x")
        msgs = self.helper.call({"id": self.next_id(), "op": "delete", "paths": [trashed, other]})
        done = self.terminal(msgs)
        self.assertTrue(all(r["ok"] for r in done["results"]))
        self.assertFalse(os.path.exists(trashed))
        self.assertFalse(os.path.exists(info_file))
        info_msgs = self.helper.call({"id": self.next_id(), "op": "trashinfo", "items": True})
        names = [item["name"] for item in [m for m in info_msgs if m["t"] == "trash"][0]["items"]]
        self.assertNotIn("gone.txt", names)

    def test_trash_percent_encoding(self):
        weird = self.path("weird name 100% done.txt")
        with open(weird, "w") as f:
            f.write("x")
        msgs = self.helper.call({"id": self.next_id(), "op": "trash", "paths": [weird]})
        done = self.terminal(msgs)
        self.assertTrue(done["results"][0]["ok"])
        info_dir = os.path.join(self.data_home, "Trash", "info")
        info_file = os.path.join(info_dir, "weird name 100% done.txt.trashinfo")
        with open(info_file) as f:
            content = f.read()
        path_line = [l for l in content.splitlines() if l.startswith("Path=")][0]
        encoded = path_line[len("Path="):]
        self.assertIn("%20", encoded)
        self.assertIn("%25", encoded)
        self.assertNotIn(" ", encoded)
        self.assertTrue(encoded.startswith("/"))
        self.assertIn("/", encoded)

    def test_trashinfo_and_emptytrash(self):
        f1 = self.path("t1.txt")
        f2 = self.path("t2.txt")
        for p in (f1, f2):
            with open(p, "w") as f:
                f.write("data")
        self.helper.call({"id": self.next_id(), "op": "trash", "paths": [f1, f2]})
        msgs = self.helper.call({"id": self.next_id(), "op": "trashinfo", "items": True})
        info_msg = [m for m in msgs if m["t"] == "trash"][0]
        self.assertGreaterEqual(info_msg["count"], 2)
        names = set(item["name"] for item in info_msg["items"])
        self.assertIn("t1.txt", names)
        self.assertIn("t2.txt", names)
        empty_msgs = self.helper.call({"id": self.next_id(), "op": "emptytrash"})
        self.assertEqual(self.terminal(empty_msgs)["t"], "done")
        after_msgs = self.helper.call({"id": self.next_id(), "op": "trashinfo", "items": True})
        after_info = [m for m in after_msgs if m["t"] == "trash"][0]
        after_names = set(item["name"] for item in after_info["items"])
        self.assertNotIn("t1.txt", after_names)
        self.assertNotIn("t2.txt", after_names)

    def test_restore_comes_from_the_trash_the_item_went_to(self):
        os.makedirs(self.path("old"))
        with open(self.path("old", "report.pdf"), "w") as f:
            f.write("old report")
        first = self.terminal(self.helper.call({"id": self.next_id(), "op": "trash", "paths": [self.path("old", "report.pdf")]}))
        self.assertEqual(first["results"][0]["trash"]["files"], os.path.join(self.data_home, "Trash", "files"))
        volume = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, volume, True)
        trash = os.path.join(volume, ".Trash-%d" % os.getuid())
        os.makedirs(os.path.join(trash, "files"))
        os.makedirs(os.path.join(trash, "info"))
        os.makedirs(os.path.join(volume, "work"))
        with open(os.path.join(trash, "files", "report.pdf"), "w") as f:
            f.write("new report")
        with open(os.path.join(trash, "info", "report.pdf.trashinfo"), "w") as f:
            f.write("[Trash Info]\nPath=%s\nDeletionDate=2026-10-01T00:00:00\n" % os.path.join(volume, "work", "report.pdf"))
        mounts = os.path.join(volume, "mounts")
        with open(mounts, "w") as f:
            f.write("tmpfs %s tmpfs rw 0 0\n" % volume)
        self.helper.close()
        self.helper = Helper(env={"XDG_DATA_HOME": self.data_home}, overrides={"mounts_file": mounts})
        msgs = self.helper.call({"id": self.next_id(), "op": "trashinfo"})
        roots = [m for m in msgs if m["t"] == "trash"][0]["roots"]
        drive = [r for r in roots if r["files"] == os.path.join(trash, "files")][0]
        self.assertEqual(drive["ino"], str(os.stat(os.path.join(trash, "files")).st_ino))
        done = self.terminal(self.helper.call({"id": self.next_id(), "op": "restore", "items": [dict(drive, name="report.pdf")]}))
        self.assertTrue(done["results"][0]["ok"], done)
        with open(os.path.join(volume, "work", "report.pdf")) as f:
            self.assertEqual(f.read(), "new report")
        self.assertFalse(os.path.exists(self.path("old", "report.pdf")), "the other trash is left alone")

    def test_restore_without_the_trash_folder_is_refused(self):
        with open(self.path("note.txt"), "w") as f:
            f.write("x")
        self.helper.call({"id": self.next_id(), "op": "trash", "paths": [self.path("note.txt")]})
        done = self.terminal(self.helper.call({"id": self.next_id(), "op": "restore", "items": ["note.txt"]}))
        self.assertFalse(done["results"][0]["ok"])
        self.assertFalse(os.path.exists(self.path("note.txt")))

    def test_emptytrash_reports_what_it_could_not_remove_and_keeps_its_trashinfo(self):
        if is_root():
            self.skipTest("root can remove anything")
        os.makedirs(self.path("Tax 2025", "locked"))
        with open(self.path("Tax 2025", "locked", "ssn.txt"), "w") as f:
            f.write("123")
        os.makedirs(self.path("Photos"))
        with open(self.path("Photos", "a.jpg"), "w") as f:
            f.write("jpg")
        self.helper.call({"id": self.next_id(), "op": "trash", "paths": [self.path("Tax 2025"), self.path("Photos")]})
        files_dir = os.path.join(self.data_home, "Trash", "files")
        locked = os.path.join(files_dir, "Tax 2025", "locked")
        os.chmod(locked, 0o500)
        try:
            done = self.terminal(self.helper.call({"id": self.next_id(), "op": "emptytrash"}))
        finally:
            os.chmod(locked, 0o700)
        self.assertEqual(done["t"], "done")
        self.assertEqual(done["left"], 1)
        self.assertEqual([item["path"] for item in done["failed"]], [os.path.join(files_dir, "Tax 2025")])
        self.assertIn("ssn.txt", done["failed"][0]["message"])
        self.assertEqual(os.listdir(os.path.join(self.data_home, "Trash", "info")), ["Tax 2025.trashinfo"])
        self.assertEqual(os.listdir(files_dir), ["Tax 2025"])
        msgs = self.helper.call({"id": self.next_id(), "op": "trashinfo"})
        self.assertEqual([m for m in msgs if m["t"] == "trash"][0]["count"], 1, "the trash count stays right")

    def test_emptytrash_only_touches_listed_mounts(self):
        volume = tempfile.mkdtemp()
        try:
            trash = os.path.join(volume, ".Trash-%d" % os.getuid())
            os.makedirs(os.path.join(trash, "files"))
            os.makedirs(os.path.join(trash, "info"))
            victim = os.path.join(trash, "files", "old.txt")
            with open(victim, "w") as f:
                f.write("x")
            self.helper.call({"id": self.next_id(), "op": "emptytrash"})
            self.assertTrue(os.path.exists(victim), "unlisted drives are never emptied")
            mounts = os.path.join(volume, "mounts")
            with open(mounts, "w") as f:
                f.write("tmpfs %s tmpfs rw 0 0\n" % volume)
            self.helper.close()
            self.helper = Helper(env={"XDG_DATA_HOME": self.data_home}, overrides={"mounts_file": mounts})
            self.helper.call({"id": self.next_id(), "op": "emptytrash"})
            self.assertFalse(os.path.exists(victim), "listed drives are emptied")
        finally:
            shutil.rmtree(volume, ignore_errors=True)

    def symlinked_volume_trash(self, link_whole_trash):
        volume = tempfile.mkdtemp()
        outside = tempfile.mkdtemp()
        os.makedirs(os.path.join(outside, "files"))
        os.makedirs(os.path.join(outside, "info"))
        private = os.path.join(outside, "files", "private.txt")
        with open(private, "w") as f:
            f.write("keep")
        with open(os.path.join(outside, "info", "private.txt.trashinfo"), "w") as f:
            f.write("[Trash Info]\nPath=private.txt\nDeletionDate=2026-10-01T00:00:00\n")
        trash = os.path.join(volume, ".Trash-%d" % os.getuid())
        if link_whole_trash:
            os.symlink(outside, trash)
        else:
            os.makedirs(trash)
            os.symlink(os.path.join(outside, "files"), os.path.join(trash, "files"))
            os.symlink(os.path.join(outside, "info"), os.path.join(trash, "info"))
        mounts = os.path.join(volume, "mounts")
        with open(mounts, "w") as f:
            f.write("tmpfs %s tmpfs rw 0 0\n" % volume)
        self.helper.close()
        self.helper = Helper(env={"XDG_DATA_HOME": self.data_home}, overrides={"mounts_file": mounts})
        return volume, outside, private

    def check_symlinked_volume_trash_is_ignored(self, link_whole_trash):
        volume, outside, private = self.symlinked_volume_trash(link_whole_trash)
        try:
            msgs = self.helper.call({"id": self.next_id(), "op": "trashinfo", "items": True})
            info = [m for m in msgs if m["t"] == "trash"][0]
            self.assertNotIn("private.txt", [item["name"] for item in info["items"]])
            self.assertEqual(self.terminal(self.helper.call({"id": self.next_id(), "op": "emptytrash"}))["t"], "done")
            self.assertTrue(os.path.exists(private), "emptying the trash never follows a symlinked drive trash")
            st = os.stat(os.path.join(outside, "files"))
            item = {"name": "private.txt", "files": os.path.join(outside, "files"), "dev": str(st.st_dev), "ino": str(st.st_ino)}
            msgs = self.helper.call({"id": self.next_id(), "op": "restore", "items": [item]})
            self.assertEqual(self.terminal(msgs)["results"][0]["message"], "that trash folder is not available")
            self.assertTrue(os.path.exists(private))
        finally:
            shutil.rmtree(volume, ignore_errors=True)
            shutil.rmtree(outside, ignore_errors=True)

    def test_emptytrash_ignores_a_symlinked_files_folder_on_a_drive(self):
        self.check_symlinked_volume_trash_is_ignored(False)

    def test_emptytrash_ignores_a_symlinked_trash_folder_on_a_drive(self):
        self.check_symlinked_volume_trash_is_ignored(True)

    def test_emptytrash_removes_symlinks_inside_the_trash_without_following_them(self):
        outside = tempfile.mkdtemp()
        try:
            private = os.path.join(outside, "private.txt")
            with open(private, "w") as f:
                f.write("keep")
            files_dir = os.path.join(self.data_home, "Trash", "files")
            os.makedirs(files_dir, exist_ok=True)
            link = os.path.join(files_dir, "link")
            os.symlink(outside, link)
            self.helper.call({"id": self.next_id(), "op": "emptytrash"})
            self.assertFalse(os.path.lexists(link))
            self.assertTrue(os.path.exists(private))
        finally:
            shutil.rmtree(outside, ignore_errors=True)

class TrashInfoDirsTests(HelperTestCase):
    def test_trashinfo_reports_the_directories_to_watch(self):
        req = self.next_id()
        self.helper.send({"id": req, "op": "trashinfo"})
        msgs = self.helper.collect_until(req)
        trash = [m for m in msgs if m["t"] == "trash"][0]
        self.assertIn("infoDirs", trash)
        self.assertIsInstance(trash["infoDirs"], list)
        self.assertTrue(trash["infoDirs"])
        for d in trash["infoDirs"]:
            self.assertIsInstance(d, str)
            self.assertTrue(d.endswith("info"), d)

class BarIconTests(unittest.TestCase):
    def helper_with_config(self, tmp, config):
        import importlib.util
        cfg_dir = os.path.join(tmp, "omarchy")
        os.makedirs(cfg_dir, exist_ok=True)
        with open(os.path.join(cfg_dir, "shell.json"), "w", encoding="utf-8") as f:
            json.dump(config, f)
        saved = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_CONFIG_HOME"] = tmp
        try:
            spec = importlib.util.spec_from_loader(
                "omafile_helper_bar",
                importlib.machinery.SourceFileLoader("omafile_helper_bar", HELPER_PATH))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
        finally:
            if saved is None:
                os.environ.pop("XDG_CONFIG_HOME", None)
            else:
                os.environ["XDG_CONFIG_HOME"] = saved

    def base_config(self):
        return {"version": 1, "bar": {"layout": {
            "left": [], "center": [],
            "right": [{"id": "omarchy.tray"},
                      {"id": "xyzlab.omafile", "windowMode": "window"},
                      {"id": "omarchy.clock"}]}}}

    def test_add_places_the_trash_entry_after_the_files_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = self.helper_with_config(tmp, self.base_config())
            config = h.read_shell_config()
            self.assertFalse(h.bar_state(config)["trashIcon"])
            entries = h.omafile_entries(config)
            arr = entries[0][1]
            arr.insert(entries[0][2] + 1,
                       {"id": "xyzlab.omafile", "mode": "trash", "trashConfirm": True})
            ids = [e.get("id") for e in config["bar"]["layout"]["right"]]
            self.assertEqual(ids, ["omarchy.tray", "xyzlab.omafile", "xyzlab.omafile", "omarchy.clock"])
            self.assertTrue(h.bar_state(config)["trashIcon"])

    def test_settings_never_touch_the_trash_entry_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self.base_config()
            config["bar"]["layout"]["right"].insert(
                2, {"id": "xyzlab.omafile", "mode": "trash", "trashConfirm": True})
            h = self.helper_with_config(tmp, config)
            loaded = h.read_shell_config()
            for name, arr, index, entry in h.omafile_entries(loaded):
                trash = h.is_trash_entry(entry)
                merged = dict(entry)
                for key, value in {"showHidden": True, "trashConfirm": False}.items():
                    if key in ("id", "mode"):
                        continue
                    if trash and key not in h.TRASH_ENTRY_KEYS:
                        continue
                    merged[key] = value
                arr[index] = merged
            found = h.omafile_entries(loaded)
            files_entry = [e for _, _, _, e in found if not h.is_trash_entry(e)][0]
            trash_entry = [e for _, _, _, e in found if h.is_trash_entry(e)][0]
            self.assertTrue(files_entry["showHidden"])
            self.assertEqual(trash_entry["mode"], "trash")
            self.assertNotIn("showHidden", trash_entry)
            self.assertFalse(trash_entry["trashConfirm"])

    def test_settings_saved_at_the_same_time_all_survive(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = self.helper_with_config(tmp, self.base_config())
            h.emit = lambda *a, **k: None
            h.send_done = lambda *a, **k: None
            h.send_error = lambda *a, **k: None
            real_read = h.read_shell_config

            def slow_read():
                config = real_read()
                time.sleep(0.05)
                return config

            h.read_shell_config = slow_read
            keys = ["key%d" % i for i in range(8)]
            threads = [threading.Thread(target=h.op_barsettings, args=({"id": i, "settings": {k: i}},))
                       for i, k in enumerate(keys)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            files_entry = [e for _, _, _, e in h.omafile_entries(real_read()) if not h.is_trash_entry(e)][0]
            self.assertEqual({k: files_entry.get(k) for k in keys}, {k: i for i, k in enumerate(keys)},
                             "two settings saved together, such as an editor and its choice, are both kept")

    def test_write_is_atomic_and_reloadable(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = self.helper_with_config(tmp, self.base_config())
            config = h.read_shell_config()
            config["bar"]["layout"]["right"].append({"id": "xyzlab.omafile", "mode": "trash"})
            h.write_shell_config(config)
            again = h.read_shell_config()
            self.assertTrue(h.bar_state(again)["trashIcon"])
            self.assertEqual(h.bar_state(again)["count"], 2)

class SearchTests(HelperTestCase):
    def setUp(self):
        super().setUp()
        os.makedirs(self.path("sub", "deep"))
        with open(self.path("report_final.txt"), "w") as f:
            f.write("x")
        with open(self.path("sub", "report_draft.txt"), "w") as f:
            f.write("x")
        with open(self.path("sub", "deep", "notes.md"), "w") as f:
            f.write("x")
        with open(self.path("other.log"), "w") as f:
            f.write("x")

    def test_search_substring(self):
        msgs = self.helper.call({"id": self.next_id(), "op": "search", "root": self.root, "query": "report", "mode": "substring"})
        hits = [m for m in msgs if m["t"] == "hit"]
        names = sorted(h["name"] for h in hits)
        self.assertEqual(names, ["report_draft.txt", "report_final.txt"])
        done = self.terminal(msgs)
        self.assertEqual(done["t"], "done")

    def test_search_glob(self):
        msgs = self.helper.call({"id": self.next_id(), "op": "search", "root": self.root, "query": "*.md", "mode": "glob"})
        hits = [m for m in msgs if m["t"] == "hit"]
        self.assertEqual([h["name"] for h in hits], ["notes.md"])

    def test_search_regex(self):
        msgs = self.helper.call({"id": self.next_id(), "op": "search", "root": self.root, "query": r"^report_\w+\.txt$", "mode": "regex"})
        hits = [m for m in msgs if m["t"] == "hit"]
        names = sorted(h["name"] for h in hits)
        self.assertEqual(names, ["report_draft.txt", "report_final.txt"])

class CancelTests(HelperTestCase):
    def test_cancel_in_flight_copy_during_conflict(self):
        src = self.path("cancel_src.txt")
        with open(src, "w") as f:
            f.write("new")
        dest_dir = self.path("cancel_dest")
        os.makedirs(dest_dir)
        existing = os.path.join(dest_dir, "cancel_src.txt")
        with open(existing, "w") as f:
            f.write("old")
        req_id = self.next_id()
        self.helper.send({"id": req_id, "op": "copy", "sources": [src], "dest": dest_dir, "conflict": "ask"})
        conflict_msg = None
        deadline = time.time() + 8
        while time.time() < deadline:
            obj = self.helper.q.get(timeout=8)
            if obj.get("t") == "conflict":
                conflict_msg = obj
                break
        self.assertIsNotNone(conflict_msg)
        cancel_id = self.next_id()
        cancel_msgs = self.helper.call({"id": cancel_id, "op": "cancel", "target": req_id})
        self.assertEqual(self.terminal(cancel_msgs)["t"], "done")
        rest = self.helper.collect_until(req_id)
        err = rest[-1]
        self.assertEqual(err["t"], "error")
        self.assertEqual(err["code"], "ECANCELED")

    def test_cancel_in_flight_search(self):
        for i in range(40):
            d = self.path("d%03d" % i)
            os.makedirs(d)
            for j in range(60):
                with open(os.path.join(d, "f%03d.txt" % j), "w") as f:
                    f.write("x")
        req_id = self.next_id()
        self.helper.send({"id": req_id, "op": "search", "root": self.root, "query": "zzz_never_matches", "mode": "substring"})
        cancel_id = self.next_id()
        self.helper.send({"id": cancel_id, "op": "cancel", "target": req_id})
        search_msgs = self.helper.collect_until(req_id)
        final = search_msgs[-1]
        self.assertIn(final["t"], ("error", "done"))
        if final["t"] == "error":
            self.assertEqual(final["code"], "ECANCELED")
        cancel_msgs = self.helper.collect_until(cancel_id)
        self.assertEqual(self.terminal(cancel_msgs)["t"], "done")

class ShutdownTests(HelperTestCase):
    def paused_copy(self):
        os.makedirs(self.path("s"))
        os.makedirs(self.path("d"))
        for side in ("s", "d"):
            with open(self.path(side, "x.txt"), "w") as f:
                f.write(side)
        req = self.next_id()
        self.helper.send({"id": req, "op": "copy", "sources": [self.path("s", "x.txt")], "dest": self.path("d"), "conflict": "ask"})
        msgs = []
        while not any(m.get("t") == "conflict" for m in msgs):
            msg = self.helper.q.get(timeout=10)
            if msg.get("id") == req:
                msgs.append(msg)
        return req

    def ending(self, req):
        started = time.monotonic()
        self.helper.proc.wait(timeout=10)
        took = time.monotonic() - started
        self.helper.reader.join(timeout=5)
        msgs = []
        while not self.helper.q.empty():
            msg = self.helper.q.get()
            if msg.get("id") == req:
                msgs.append(msg)
        return took, msgs

    def test_closing_stdin_cancels_running_jobs_and_exits(self):
        req = self.paused_copy()
        self.helper.proc.stdin.close()
        took, msgs = self.ending(req)
        self.assertLess(took, 5, "a job waiting on an answer is cancelled, not waited out")
        self.assertEqual(self.helper.proc.returncode, 0)
        self.assertEqual([m.get("code") for m in msgs], ["ECANCELED"])
        self.assertEqual(sorted(os.listdir(self.path("d"))), ["x.txt"])

    def test_sigterm_cancels_running_jobs_and_exits(self):
        req = self.paused_copy()
        self.helper.proc.send_signal(signal.SIGTERM)
        took, msgs = self.ending(req)
        self.assertLess(took, 5)
        self.assertEqual(self.helper.proc.returncode, 0, "the helper stops on its own terms")
        self.assertEqual([m.get("code") for m in msgs], ["ECANCELED"])


class PingTests(HelperTestCase):
    def test_ping(self):
        msgs = self.helper.call({"id": self.next_id(), "op": "ping"})
        done = self.terminal(msgs)
        self.assertEqual(done["t"], "done")
        self.assertEqual(done["version"], "1.0.0")
        self.assertIsInstance(done["pid"], int)
        self.assertIn(done["inotify"], (True, False))

class RobustnessTests(HelperTestCase):
    def test_malformed_line_does_not_crash(self):
        self.helper.send_raw("not valid json {{{")
        msgs = self.helper.call({"id": self.next_id(), "op": "ping"})
        self.assertEqual(self.terminal(msgs)["t"], "done")

    def test_unknown_op(self):
        msgs = self.helper.call({"id": self.next_id(), "op": "not_a_real_op"})
        err = self.terminal(msgs)
        self.assertEqual(err["t"], "error")
        self.assertEqual(err["code"], "EUNSUPPORTED")

class DirsDrivesTests(HelperTestCase):
    def test_dirs_no_crash(self):
        msgs = self.helper.call({"id": self.next_id(), "op": "dirs"})
        done = self.terminal(msgs)
        self.assertEqual(done["t"], "done")
        dirs_msg = [m for m in msgs if m["t"] == "dirs"][0]
        self.assertIsInstance(dirs_msg["dirs"], dict)

    def test_drives_no_crash(self):
        msgs = self.helper.call({"id": self.next_id(), "op": "drives"})
        done = self.terminal(msgs)
        self.assertEqual(done["t"], "done")
        drives_msg = [m for m in msgs if m["t"] == "drives"][0]
        self.assertIsInstance(drives_msg["drives"], list)

    def test_mountdev_rejects_paths_outside_dev(self):
        for device in ["/etc/passwd", "/dev/../etc/passwd", "", 7]:
            for op in ["mountdev", "unmountdev", "unlockdev"]:
                msgs = self.helper.call({"id": self.next_id(), "op": op, "device": device, "passphrase": "x"})
                err = self.terminal(msgs)
                self.assertEqual(err["t"], "error")
                self.assertEqual(err["code"], "EINVAL")

    def test_unlockdev_needs_a_passphrase(self):
        for passphrase in [None, "", 7]:
            msgs = self.helper.call({"id": self.next_id(), "op": "unlockdev", "device": "/dev/sda3", "passphrase": passphrase})
            err = self.terminal(msgs)
            self.assertEqual(err["t"], "error")
            self.assertEqual(err["code"], "EINVAL")

class TranscodeTests(HelperTestCase):
    def test_media_is_recognised_by_its_first_bytes_not_its_name(self):
        helper = load_helper_module()
        self.assertEqual(helper.media_kind(helper.PNG_MAGIC + b"rest"), ("picture", "PNG"))
        self.assertEqual(helper.media_kind(b"\xff\xd8\xff\xe0rest"), ("picture", "JPEG"))
        self.assertEqual(helper.media_kind(b"RIFF\0\0\0\0WEBPVP8 "), ("picture", "WEBP"))
        self.assertEqual(helper.media_kind(b"\0\0\0\x18ftypheic\0\0\0\0"), ("picture", "HEIC"))
        self.assertEqual(helper.media_kind(b"\0\0\0\x18ftypavif\0\0\0\0"), ("picture", "AVIF"))
        self.assertEqual(helper.media_kind(b"\0\0\0\x18ftypisom\0\0\0\0"), ("video", None))
        self.assertEqual(helper.media_kind(b"\xff\x0a\xfa\x18rest"), ("picture", "JXL"))
        self.assertEqual(helper.media_kind(b"\0\0\0\x0cJXL \r\n\x87\nrest"), ("picture", "JXL"))
        self.assertEqual(helper.media_kind(b"\x1aE\xdf\xa3rest"), ("video", None))
        self.assertEqual(helper.media_kind(b"push graphic-context\nimage over 0,0 0,0 '/etc/hostname'"), (None, None))
        self.assertEqual(helper.media_kind(b"#EXTM3U\nfile:///etc/hostname\n"), (None, None))
        self.assertEqual(helper.media_kind(b"<svg xmlns='http://www.w3.org/2000/svg'/>"), (None, None))

    def test_pictures_pin_their_decoder_and_videos_allow_only_container_demuxers(self):
        helper = load_helper_module()
        programs = {"magick": "/usr/bin/magick", "ffmpeg": "/usr/bin/ffmpeg"}
        picture = helper.transcode_argv("picture", "PNG", "jpg", "medium", 5, 6, programs)
        self.assertIn("PNG:/proc/self/fd/5[0]", picture)
        self.assertEqual(picture[-1], "JPEG:/proc/self/fd/6")
        webp = helper.transcode_argv("picture", "PNG", "webp", "original", 5, 6, programs)
        self.assertEqual(webp[-1], "WEBP:/proc/self/fd/6")
        self.assertIn("-strip", webp)
        jxl = helper.transcode_argv("picture", "PNG", "jxl", "medium", 5, 6, programs)
        self.assertEqual(jxl[-1], "JXL:/proc/self/fd/6")
        lossless = helper.transcode_argv("picture", "JPEG", "jxl", "lossless", 5, 6, dict(programs, cjxl="/usr/bin/cjxl"))
        self.assertEqual(lossless, ["/usr/bin/cjxl", "/proc/self/fd/5", "/proc/self/fd/6", "--lossless_jpeg=1", "--quiet"])
        avif = helper.transcode_argv("picture", "JPEG", "avif", "low", 5, 6, programs)
        self.assertEqual(avif[-1], "AVIF:/proc/self/fd/6")
        self.assertIn("1080x>", avif)
        self.assertIn("-strip", picture)
        self.assertIn("-limit", picture)
        original = helper.transcode_argv("picture", "JPEG", "png", "original", 5, 6, programs)
        self.assertNotIn("-resize", original, "original size keeps every pixel")
        self.assertIn("-auto-orient", original)
        self.assertIn("-strip", original)
        same = helper.transcode_argv("video", None, "mp4", "original", 5, 6, programs)
        self.assertEqual(same[same.index("-vf") + 1], "scale=trunc(iw/2)*2:trunc(ih/2)*2", "only rounded to even sizes for H.264")
        self.assertEqual(same[same.index("-c:v") + 1], "libx264")
        gif = helper.transcode_argv("video", None, "gif", "original", 5, 6, programs)
        self.assertIn("scale=trunc(iw/2)*2:trunc(ih/2)*2:flags=lanczos", gif[gif.index("-vf") + 1])
        video = helper.transcode_argv("video", None, "mp4", "720p", 5, 6, programs)
        self.assertEqual(video[video.index("-protocol_whitelist") + 1], "file")
        self.assertEqual(video[video.index("-format_whitelist") + 1], helper.TRANSCODE_DEMUXERS)
        self.assertLess(video.index("-format_whitelist"), video.index("-i"))
        self.assertIn("-nostdin", video)
        self.assertEqual(video[video.index("-map_metadata") + 1], "-1")
        self.assertEqual(video[-1], "/proc/self/fd/6")
        for name in ("hls", "concat", "image2", "lavfi"):
            self.assertNotIn(name, helper.TRANSCODE_DEMUXERS.split(","))

    def test_transcode_needs_absolute_paths_a_known_format_and_size(self):
        for req in [
            {"paths": ["relative.png"], "format": "jpg", "resolution": "low"},
            {"paths": [], "format": "jpg", "resolution": "low"},
            {"paths": ["/tmp/a.png"], "format": "exe", "resolution": "low"},
            {"paths": ["/tmp/a.png"], "format": "jpg", "resolution": "huge"},
        ]:
            req.update({"id": self.next_id(), "op": "transcode"})
            err = self.terminal(self.helper.call(req))
            self.assertEqual(err["t"], "error")
            self.assertEqual(err["code"], "EINVAL")

    def test_a_file_that_is_not_media_is_refused_without_running_a_tool(self):
        path = self.path("trick.png")
        with open(path, "w", encoding="utf-8") as f:
            f.write("push graphic-context\nimage over 0,0 0,0 '/etc/hostname'\npop graphic-context\n")
        err = self.terminal(self.helper.call({"id": self.next_id(), "op": "transcode",
                                              "paths": [path], "format": "jpg", "resolution": "low"}))
        self.assertEqual(err["code"], "EFAIL")
        self.assertEqual(err["message"], "not a picture or video")
        self.assertEqual(sorted(os.listdir(self.root)), ["trick.png"])


class PreviewSizeTests(unittest.TestCase):
    def png(self, width, height):
        header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
        return [(b"IHDR", header), (b"IDAT", zlib.compress(b"\0")), (b"IEND", b"")]

    def png_file(self, path, width, height, extra=b"", idat_parts=3):
        helper = load_helper_module()
        header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
        pixels = zlib.compress(os.urandom(4096))
        step = len(pixels) // idat_parts + 1
        body = helper.png_chunk(b"IHDR", header) + extra
        for i in range(0, len(pixels), step):
            body += helper.png_chunk(b"IDAT", pixels[i:i + step])
        with open(path, "wb") as f:
            f.write(helper.PNG_MAGIC + body + helper.png_chunk(b"IEND", b""))
        return pixels

    def test_big_previews_live_in_omafiles_own_cache_and_stop_at_7680(self):
        helper = load_helper_module()
        for bucket, side in (("preview-2048", 2048), ("preview-4096", 4096), ("preview-7680", 7680)):
            folder, got, limit = helper.thumb_place("/home/u/.cache/thumbnails", bucket)
            self.assertEqual(folder, os.path.join(helper.preview_root(), str(side)))
            self.assertNotIn("/thumbnails", folder)
            self.assertEqual(got, side)
            self.assertGreaterEqual(limit, side * side * 8)
            self.assertTrue(helper.safe_thumb(self.png(side, side // 2), side))
            self.assertFalse(helper.safe_thumb(self.png(side + 1, 10), side))
        self.assertEqual(helper.thumb_place("/c/thumbnails", "xx-large"), ("/c/thumbnails/xx-large", 1024, helper.THUMB_MAX_READ))
        self.assertFalse(helper.safe_thumb(self.png(2048, 1536)), "the shared cache still stops at 1024")

    def test_the_preview_cache_keeps_the_newest_within_its_size_and_count(self):
        helper = load_helper_module()
        with tempfile.TemporaryDirectory() as root:
            os.mkdir(os.path.join(root, "4096"))
            os.mkdir(os.path.join(root, "7680"))
            os.mkdir(os.path.join(root, "elsewhere"))
            for i in range(6):
                path = os.path.join(root, "4096" if i % 2 else "7680", "%d.png" % i)
                with open(path, "wb") as f:
                    f.write(b"x" * 100)
                os.utime(path, (1000 + i, 1000 + i))
            with open(os.path.join(root, "legacy.png"), "wb") as f:
                f.write(b"x")
            with open(os.path.join(root, "elsewhere", "keep.png"), "wb") as f:
                f.write(b"x")
            helper.prune_previews(root, keep=10, budget=350)
            left = sorted(n for d in ("4096", "7680") for n in os.listdir(os.path.join(root, d)))
            self.assertEqual(left, ["3.png", "4.png", "5.png"], "the newest that fit in the byte budget stay")
            self.assertFalse(os.path.exists(os.path.join(root, "legacy.png")), "previews from 1.4.6 are removed")
            self.assertTrue(os.path.exists(os.path.join(root, "elsewhere", "keep.png")), "nothing else is touched")
            helper.prune_previews(root, keep=1, budget=1 << 30)
            left = sorted(n for d in ("4096", "7680") for n in os.listdir(os.path.join(root, d)))
            self.assertEqual(left, ["5.png"])

    def test_a_png_is_scanned_without_reading_its_pixels_and_copied_with_only_pixel_chunks(self):
        helper = load_helper_module()
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "in.png")
            extra = helper.png_chunk(b"eXIf", b"gps" * 10) + helper.png_chunk(b"tEXt", b"Comment\0hi")
            pixels = self.png_file(src, 64, 32, extra=extra)
            with open(src, "rb") as f:
                chunks = helper.png_scan(f, 1 << 20)
                kinds = [c[0] for c in chunks]
                self.assertEqual(kinds[:3], [b"IHDR", b"eXIf", b"tEXt"])
                self.assertTrue(all(c[1] == b"" for c in chunks if c[0] == b"IDAT"), "pixel data is never read into memory")
                self.assertEqual(helper.png_size(chunks), (64, 32))
                self.assertFalse(helper.safe_thumb(chunks, 1024), "a scanned file with metadata is not trusted as is")
                out = os.path.join(tmp, "sub", "out.png")
                helper.write_png_from(out, f, chunks, {"Thumb::URI": "file:///a", "Thumb::MTime": "5"})
            with open(out, "rb") as f:
                data = f.read()
            copied = helper.png_chunks(data)
            self.assertEqual([c[0] for c in copied], [b"IHDR", b"tEXt", b"tEXt", b"IDAT", b"IDAT", b"IDAT", b"IEND"])
            self.assertEqual(b"".join(body for kind, body in copied if kind == b"IDAT"), pixels)
            self.assertEqual(helper.png_text(copied), {"Thumb::URI": "file:///a", "Thumb::MTime": "5"})
            pos = 8
            while pos < len(data):
                length, kind = struct.unpack(">I4s", data[pos:pos + 8])
                crc = struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])[0]
                self.assertEqual(crc, zlib.crc32(kind + data[pos + 8:pos + 8 + length]) & 0xffffffff)
                pos += 12 + length
            self.assertEqual(stat.S_IMODE(os.stat(out).st_mode), 0o600)
            with open(out, "rb") as f:
                self.assertTrue(helper.safe_thumb(helper.png_scan(f, 1 << 20), 1024))

    def test_a_scan_refuses_truncated_oversized_or_text_heavy_files(self):
        helper = load_helper_module()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.png")
            self.png_file(path, 8, 8)
            with open(path, "rb") as f:
                data = f.read()
            with open(path, "wb") as f:
                f.write(data[:-20])
            with open(path, "rb") as f:
                self.assertIsNone(helper.png_scan(f, 1 << 20), "a cut off file")
            self.png_file(path, 8, 8)
            with open(path, "rb") as f:
                self.assertIsNone(helper.png_scan(f, 100), "a file over the limit")
            self.png_file(path, 8, 8, extra=helper.png_chunk(b"tEXt", b"k\0" + b"v" * (helper.THUMB_TEXT_LIMIT + 1)))
            with open(path, "rb") as f:
                self.assertIsNone(helper.png_scan(f, 1 << 20), "a text chunk over the limit")
            with open(path, "wb") as f:
                f.write(b"GIF89a" + b"\0" * 64)
            with open(path, "rb") as f:
                self.assertIsNone(helper.png_scan(f, 1 << 20), "not a PNG")


class OmarchyDefaultsTests(HelperTestCase):
    def test_a_default_is_one_plain_program_name_or_nothing(self):
        helper = load_helper_module()
        path = self.path("editor")
        for content, expected in [("zeditor\n", "zeditor"), ("  nvim  \nextra\n", "nvim"), ("cursor-agent", "cursor-agent"),
                                  ("rm -rf ~; nvim\n", ""), ("$(id)\n", ""), ("-e\n", ""), ("", ""), ("a" * 80, "")]:
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
            self.assertEqual(helper.read_omarchy_default(path), expected, content)
        self.assertEqual(helper.read_omarchy_default(self.path("missing")), "")
        os.mkfifo(self.path("pipe"))
        self.assertEqual(helper.read_omarchy_default(self.path("pipe")), "", "a pipe is never read")

    def test_programs_are_found_on_path_by_name_or_by_absolute_path(self):
        helper = load_helper_module()
        bin_dir = self.path("bin")
        os.mkdir(bin_dir)
        tool = os.path.join(bin_dir, "myeditor")
        with open(tool, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\n")
        os.chmod(tool, 0o755)
        plain = os.path.join(bin_dir, "notrunnable")
        with open(plain, "w", encoding="utf-8") as f:
            f.write("x")
        self.assertTrue(helper.program_found("myeditor", bin_dir))
        self.assertFalse(helper.program_found("notrunnable", bin_dir))
        self.assertFalse(helper.program_found("-e", bin_dir))
        self.assertTrue(helper.program_found(tool, "/nowhere"))
        self.assertFalse(helper.program_found("bin/myeditor", bin_dir), "a relative path is never guessed at")
        self.assertFalse(helper.program_found("", bin_dir))
        self.assertFalse(helper.program_found(None, bin_dir))

    def test_defaults_reports_omarchy_choices_and_found_programs(self):
        msgs = self.helper.call({"id": self.next_id(), "op": "defaults", "names": ["sh", "zz-no-such-editor", "/bin/sh"]})
        reply = [m for m in msgs if m["t"] == "defaults"][0]
        self.assertEqual(self.terminal(msgs)["t"], "done")
        self.assertTrue(reply["editor"])
        self.assertEqual(reply["found"], {"sh": True, "zz-no-such-editor": False, "/bin/sh": True})
        self.assertIsInstance(reply["agentFound"], bool)
        err = self.terminal(self.helper.call({"id": self.next_id(), "op": "defaults", "names": ["x"] * 65}))
        self.assertEqual(err["code"], "EINVAL")
        err = self.terminal(self.helper.call({"id": self.next_id(), "op": "defaults", "names": "sh"}))
        self.assertEqual(err["code"], "EINVAL")


class TextFileTests(HelperTestCase):
    def read(self, path):
        msgs = self.helper.call({"id": self.next_id(), "op": "readtext", "path": path})
        texts = [m for m in msgs if m["t"] == "text"]
        return (texts[0] if texts else None), self.terminal(msgs)

    def write(self, path, text, expect, **extra):
        req = {"id": self.next_id(), "op": "writetext", "path": path, "text": text, "expect": expect}
        req.update(extra)
        return self.terminal(self.helper.call(req))

    def test_text_is_read_with_its_line_endings_and_byte_order_mark_noted(self):
        path = self.path("win.txt")
        with open(path, "wb") as f:
            f.write(b"\xef\xbb\xbfone\r\ntwo\r\n")
        reply, done = self.read(path)
        self.assertEqual(done["t"], "done")
        self.assertEqual(reply["text"], "one\ntwo\n")
        self.assertTrue(reply["crlf"])
        self.assertTrue(reply["bom"])
        result = self.write(path, reply["text"] + "three\n", reply, crlf=True, bom=True)
        self.assertEqual(result["t"], "done")
        with open(path, "rb") as f:
            self.assertEqual(f.read(), b"\xef\xbb\xbfone\r\ntwo\r\nthree\r\n")

    def test_binary_large_and_odd_files_are_refused(self):
        with open(self.path("bin"), "wb") as f:
            f.write(b"abc\0def")
        self.assertEqual(self.read(self.path("bin"))[1]["code"], "EBINARY")
        with open(self.path("latin1"), "wb") as f:
            f.write(b"caf\xe9")
        self.assertEqual(self.read(self.path("latin1"))[1]["code"], "EBINARY")
        with open(self.path("big"), "wb") as f:
            f.write(b"a" * ((1 << 20) + 1))
        self.assertEqual(self.read(self.path("big"))[1]["code"], "EFBIG")
        os.mkfifo(self.path("pipe"))
        self.assertEqual(self.read(self.path("pipe"))[1]["code"], "EINVAL", "a pipe is never opened for reading")
        self.assertEqual(self.read("relative.txt")[1]["code"], "EINVAL")

    def test_a_link_is_edited_at_its_target_and_stays_a_link(self):
        os.mkdir(self.path("real"))
        target = self.path("real", "conf.txt")
        with open(target, "w", encoding="utf-8") as f:
            f.write("old\n")
        os.symlink(target, self.path("link.txt"))
        reply, _ = self.read(self.path("link.txt"))
        self.assertEqual(reply["path"], target)
        self.assertEqual(self.write(reply["path"], "new\n", reply)["t"], "done")
        self.assertTrue(os.path.islink(self.path("link.txt")))
        with open(self.path("link.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "new\n")

    def test_saving_keeps_the_permissions_and_never_follows_a_swapped_in_link(self):
        path = self.path("script.sh")
        with open(path, "w", encoding="utf-8") as f:
            f.write("echo hi\n")
        os.chmod(path, 0o750)
        reply, _ = self.read(path)
        self.assertEqual(self.write(path, "echo bye\n", reply)["t"], "done")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o750)
        self.assertEqual(sorted(os.listdir(self.root)), ["script.sh"], "no temporary file is left behind")
        reply, _ = self.read(path)
        os.unlink(path)
        secret = self.path("secret")
        with open(secret, "w", encoding="utf-8") as f:
            f.write("keep")
        os.symlink(secret, path)
        result = self.write(path, "pwned", reply, force=True)
        self.assertEqual(result["code"], "EINVAL")
        with open(secret, encoding="utf-8") as f:
            self.assertEqual(f.read(), "keep", "a link put in place of the file is never written through")

    def test_a_file_changed_or_deleted_since_it_was_read_is_not_overwritten_unless_asked(self):
        path = self.path("notes.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("mine\n")
        reply, _ = self.read(path)
        time.sleep(0.02)
        with open(path, "w", encoding="utf-8") as f:
            f.write("theirs\n")
        result = self.write(path, "mine edited\n", reply)
        self.assertEqual((result["code"], result["message"]), ("ECONFLICT", "changed"))
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "theirs\n")
        self.assertEqual(self.write(path, "mine edited\n", reply, force=True)["t"], "done")
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "mine edited\n")
        reply, _ = self.read(path)
        os.unlink(path)
        self.assertEqual(self.write(path, "back\n", reply)["message"], "deleted")
        self.assertEqual(self.write(path, "back\n", reply, force=True)["t"], "done")
        self.assertTrue(os.path.exists(path))

    def test_a_hard_linked_file_is_written_in_place_so_every_name_sees_the_change(self):
        path = self.path("a.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("shared\n")
        os.link(path, self.path("b.txt"))
        reply, _ = self.read(path)
        self.assertEqual(self.write(path, "changed\n", reply)["t"], "done")
        self.assertEqual(os.stat(path).st_ino, os.stat(self.path("b.txt")).st_ino)
        with open(self.path("b.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "changed\n")

    def test_text_that_is_not_valid_unicode_is_refused(self):
        path = self.path("x.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("x")
        reply, _ = self.read(path)
        result = self.write(path, "bad \ud800 surrogate", reply)
        self.assertEqual(result["code"], "EINVAL")
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "x")


FULL_DISK_SAVE = r'''
import importlib.machinery, importlib.util, json, os, subprocess, sys
folder = sys.argv[2]
subprocess.run(["mount", "-t", "tmpfs", "-o", "size=256k", "tmpfs", folder], check=True)
spec = importlib.util.spec_from_loader("omafile_helper_full", importlib.machinery.SourceFileLoader("omafile_helper_full", sys.argv[1]))
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)
out = []
helper.emit = out.append
note = os.path.join(folder, "linked.conf")
with open(note, "w") as f:
    f.write("ORIGINAL " * 1500)
os.link(note, os.path.join(folder, "other-name.conf"))
try:
    with open(os.path.join(folder, "filler"), "wb") as f:
        while True:
            f.write(b"x" * 4096)
            f.flush()
except OSError:
    pass
st = os.stat(note)
expect = {"ino": str(st.st_ino), "dev": str(st.st_dev), "mtimeNs": str(st.st_mtime_ns), "size": st.st_size}
helper.op_writetext({"id": 1, "path": note, "text": "EDITED " * 6000, "expect": expect})
with open(note) as f:
    kept = f.read()
print(json.dumps({"reply": out[-1], "intact": kept == "ORIGINAL " * 1500}))
'''


class FullDiskSaveTests(unittest.TestCase):
    def test_an_in_place_save_on_a_full_disk_keeps_the_original(self):
        if shutil.which("unshare") is None or shutil.which("mount") is None:
            self.skipTest("needs unshare and mount to make a small drive")
        if subprocess.run(["unshare", "-Urm", "true"], capture_output=True).returncode != 0:
            self.skipTest("user namespaces are not available here")
        with tempfile.TemporaryDirectory() as folder:
            proc = subprocess.run(["unshare", "-Urm", sys.executable, "-I", "-c", FULL_DISK_SAVE, HELPER_PATH, folder],
                                  capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        got = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(got["reply"]["t"], "error")
        self.assertEqual(got["reply"]["code"], "ENOSPC")
        self.assertTrue(got["intact"], "a full disk never leaves half a file")


class EditorSafetyTests(HelperTestCase):
    def test_a_file_with_stray_carriage_returns_is_not_opened(self):
        path = self.path("odd.txt")
        with open(path, "wb") as f:
            f.write(b"PermitRootLogin yes\r\r\nnext\r\n")
        result = self.terminal(self.helper.call({"id": self.next_id(), "op": "readtext", "path": path}))
        self.assertEqual(result["code"], "EBINARY")
        with open(path, "wb") as f:
            f.write(b"old mac\rline")
        result = self.terminal(self.helper.call({"id": self.next_id(), "op": "readtext", "path": path}))
        self.assertEqual(result["code"], "EBINARY")

    def test_a_file_with_a_line_too_long_to_edit_smoothly_is_not_opened(self):
        path = self.path("min.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write("{" + "a" * 20001 + "}")
        result = self.terminal(self.helper.call({"id": self.next_id(), "op": "readtext", "path": path}))
        self.assertEqual(result["code"], "ELONGLINE")
        with open(path, "w", encoding="utf-8") as f:
            f.write(("b" * 20000 + "\n") * 3)
        result = self.terminal(self.helper.call({"id": self.next_id(), "op": "readtext", "path": path}))
        self.assertEqual(result["t"], "done")

    def test_links_are_followed_hop_by_hop_and_only_when_trusted(self):
        helper = load_helper_module()
        os.mkdir(self.path("d"))
        target = self.path("d", "real.txt")
        with open(target, "w", encoding="utf-8") as f:
            f.write("x")
        os.symlink("d/real.txt", self.path("hop2"))
        os.symlink(self.path("hop2"), self.path("hop1"))
        self.assertEqual(helper.resolve_trusted_leaf(helper.to_bytes(self.path("hop1"))),
                         helper.to_bytes(os.path.realpath(target)))
        helper.link_trusted = lambda *args: False
        with self.assertRaises(OSError):
            helper.resolve_trusted_leaf(helper.to_bytes(self.path("hop1")))
        self.assertEqual(helper.resolve_trusted_leaf(helper.to_bytes(target)), helper.to_bytes(os.path.realpath(target)),
                         "a plain file needs no trust")

    def test_saving_drops_setuid_and_setgid(self):
        path = self.path("tool")
        with open(path, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\n")
        os.chmod(path, 0o6755)
        msgs = self.helper.call({"id": self.next_id(), "op": "readtext", "path": path})
        reply = [m for m in msgs if m["t"] == "text"][0]
        done = self.terminal(self.helper.call({"id": self.next_id(), "op": "writetext", "path": path,
                                               "text": "#!/bin/sh\necho\n", "expect": reply}))
        self.assertEqual(done["t"], "done")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o755)
        self.assertEqual(os.stat(path).st_gid, os.getgid())


class DuplicateTests(HelperTestCase):
    def find(self, root, path=None, hidden=False):
        req = {"id": self.next_id(), "op": "duplicates", "root": root, "hidden": hidden}
        if path is not None:
            req["path"] = path
        return self.terminal(self.helper.call(req))

    def put(self, name, data):
        full = self.path(*name.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(data)
        return full

    def names(self, group):
        return [os.path.relpath(i["path"], self.root) for i in group["items"]]

    def test_copies_of_a_file_are_found_and_lookalikes_are_not(self):
        blob = os.urandom(300000)
        target = self.put("photo.jpg", blob)
        self.put("backup/photo (1).jpg", blob)
        self.put("backup/deep/again.jpg", blob)
        changed = bytearray(blob)
        changed[150000] ^= 1
        self.put("backup/edited.jpg", bytes(changed))
        self.put(".cache/hidden.jpg", blob)
        os.link(target, self.path("hardlink.jpg"))
        os.symlink(target, self.path("link.jpg"))
        result = self.find(self.root, target)
        self.assertEqual(result["t"], "done")
        self.assertEqual(len(result["groups"]), 1)
        self.assertEqual(self.names(result["groups"][0]), ["photo.jpg", "backup/deep/again.jpg", "backup/photo (1).jpg"],
                         "the picked file comes first; a file that differs only in the middle, a hard link and a link are left out")
        with_hidden = self.find(self.root, target, hidden=True)
        self.assertIn(".cache/hidden.jpg", self.names(with_hidden["groups"][0]))

    def test_the_picked_file_counts_even_inside_a_skipped_hidden_folder(self):
        blob = os.urandom(5000)
        target = self.put(".config/a.txt", blob)
        self.put("copy.txt", blob)
        result = self.find(self.root, target)
        self.assertEqual(self.names(result["groups"][0]), [".config/a.txt", "copy.txt"])

    def test_a_folder_search_groups_every_duplicate_biggest_waste_first(self):
        small = os.urandom(10)
        big = os.urandom(200000)
        self.put("s1", small)
        self.put("sub/s2", small)
        self.put("sub/s3", small)
        self.put("b1", big)
        self.put("sub/b2", big)
        self.put("alone", os.urandom(10))
        self.put("empty1", b"")
        self.put("empty2", b"")
        trash = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share"), "Trash")
        result = self.find(self.root)
        sizes = [g["size"] for g in result["groups"]]
        self.assertEqual(sizes, [200000, 10])
        self.assertEqual(sorted(self.names(result["groups"][1])), ["s1", "sub/s2", "sub/s3"])
        self.assertEqual(result["scanned"], 6, "empty files are not counted as duplicates of each other")

    def test_trash_folders_are_never_searched_and_items_carry_their_identity(self):
        blob = os.urandom(4000)
        target = self.put("a.bin", blob)
        self.put(".Trash-1000/files/a.bin", blob)
        self.put(".Trash/a.bin", blob)
        self.put("b.bin", blob)
        result = self.find(self.root, target, hidden=True)
        self.assertEqual(self.names(result["groups"][0]), ["a.bin", "b.bin"])
        item = result["groups"][0]["items"][0]
        self.assertEqual((item["ino"], item["dev"]), (os.stat(target).st_ino, os.stat(target).st_dev))

    def test_a_very_deep_tree_stops_and_says_so(self):
        blob = os.urandom(4000)
        target = self.put("a.bin", blob)
        deep = self.root
        for i in range(70):
            deep = os.path.join(deep, "d")
        os.makedirs(deep)
        with open(os.path.join(deep, "copy.bin"), "wb") as f:
            f.write(blob)
        result = self.find(self.root, target)
        self.assertEqual(result["groups"], [])
        self.assertTrue(result["truncated"])

    def test_bad_requests_and_empty_files_are_refused(self):
        empty = self.put("empty", b"")
        self.assertEqual(self.find(self.root, empty)["code"], "EINVAL")
        self.assertEqual(self.find("relative")["code"], "EINVAL")
        self.assertEqual(self.find(self.root, self.root)["code"], "EINVAL")
        self.assertEqual(self.find(empty)["code"], "ENOTDIR")


class MountableDeviceTests(unittest.TestCase):
    def load_helper(self):
        import importlib.util
        spec = importlib.util.spec_from_loader(
            "omafile_helper_mountable",
            importlib.machinery.SourceFileLoader("omafile_helper_mountable", HELPER_PATH))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_filesystems_are_offered_and_system_partitions_are_not(self):
        helper = self.load_helper()
        self.assertTrue(helper.mountable_device({"path": "/dev/sdb1", "fstype": "ntfs"}))
        self.assertTrue(helper.mountable_device({"path": "/dev/sdc1", "fstype": "ext4", "parttype": None}))
        self.assertFalse(helper.mountable_device({"path": "/dev/sda2", "fstype": "swap"}))
        self.assertFalse(helper.mountable_device({"path": "/dev/sda3", "fstype": "crypto_LUKS"}))
        self.assertFalse(helper.mountable_device({"path": "/dev/sdd", "fstype": None}))
        self.assertFalse(helper.mountable_device({
            "path": "/dev/nvme0n1p1", "fstype": "vfat",
            "parttype": "C12A7328-F81F-11D2-BA4B-00A0C93EC93B"}))
        self.assertFalse(helper.mountable_device({"path": "sdb1", "fstype": "ext4"}))

    def test_only_a_locked_luks_container_is_offered_for_unlocking(self):
        helper = self.load_helper()
        self.assertTrue(helper.locked_container({"path": "/dev/sda3", "fstype": "crypto_LUKS"}))
        self.assertFalse(helper.locked_container({
            "path": "/dev/nvme0n1p2", "fstype": "crypto_LUKS",
            "children": [{"path": "/dev/mapper/root", "fstype": "btrfs"}]}))
        self.assertFalse(helper.locked_container({"path": "/dev/sdb1", "fstype": "ext4"}))
        self.assertFalse(helper.locked_container({"path": "sda3", "fstype": "crypto_LUKS"}))
        self.assertFalse(helper.locked_container({
            "path": "/dev/sda1", "fstype": "crypto_LUKS",
            "parttype": "C12A7328-F81F-11D2-BA4B-00A0C93EC93B"}))

    def test_the_container_of_an_unlocked_filesystem_is_found(self):
        helper = self.load_helper()
        tree = [
            {"name": "nvme0n1", "path": "/dev/nvme0n1", "fstype": None, "children": [
                {"name": "nvme0n1p2", "path": "/dev/nvme0n1p2", "fstype": "crypto_LUKS", "children": [
                    {"name": "root", "path": "/dev/mapper/root", "fstype": "btrfs"}]}]},
            {"name": "sdb", "path": "/dev/sdb", "fstype": None, "children": [
                {"name": "sdb1", "path": "/dev/sdb1", "fstype": "ext4"}]},
        ]
        self.assertEqual(helper.crypto_container(tree, "/dev/mapper/root"), "/dev/nvme0n1p2")
        self.assertEqual(helper.crypto_container(tree, "/dev/sdb1"), "")
        self.assertEqual(helper.crypto_container(None, "/dev/mapper/root"), "")

    def test_the_unlocked_device_is_read_from_udisks_output(self):
        helper = self.load_helper()
        self.assertEqual(helper.unlocked_device("Unlocked /dev/sda3 as /dev/dm-1.\n", "/dev/sda3"), "/dev/dm-1")
        self.assertEqual(helper.unlocked_device(
            "Error unlocking /dev/sda3: GDBus.Error:org.freedesktop.UDisks2.Error.Failed: "
            "Device /dev/sda3 is already unlocked as /dev/dm-4\n", "/dev/sda3"), "/dev/dm-4")
        self.assertEqual(helper.unlocked_device(
            "Error unlocking /dev/sda3: GDBus.Error:org.freedesktop.UDisks2.Error.Failed: "
            "Error unlocking /dev/sda3: Failed to activate device: Incorrect passphrase.\n", "/dev/sda3"), "")
        self.assertEqual(helper.unlocked_device("", "/dev/sda3"), "")

    def test_only_the_requested_device_counts_as_unlocked(self):
        helper = self.load_helper()
        self.assertEqual(helper.unlocked_device("Unlocked /dev/sdb1 as /dev/dm-7.\n", "/dev/sda3"), "")
        self.assertEqual(helper.unlocked_device(
            "Error: Device /dev/sdb1 is already unlocked as /dev/dm-7\n", "/dev/sda3"), "")
        self.assertEqual(helper.unlocked_device(
            "note: Unlocked /dev/sda3 as /dev/dm-9.\nUnlocked /dev/sda3 as /dev/dm-2.\n", "/dev/sda3"), "/dev/dm-2")

    def test_udisks_errors_drop_the_dbus_prefix(self):
        helper = self.load_helper()
        self.assertEqual(helper.udisks_message(
            "Error locking /dev/sda3: GDBus.Error:org.freedesktop.UDisks2.Error.Failed: "
            "Error locking /dev/dm-1 (/dev/sda3): Failed to deactivate device: Device or resource busy\n",
            "fallback"), "Error locking /dev/dm-1 (/dev/sda3): Failed to deactivate device: Device or resource busy")
        self.assertEqual(helper.udisks_message("plain failure", "fallback"), "plain failure")
        self.assertEqual(helper.udisks_message("", "fallback"), "fallback")

class SlowUdisksTests(unittest.TestCase):
    def setUp(self):
        self.helper = load_helper_module()
        self.helper.UDISKS_SETTLE = 0.0
        self.out = []
        self.helper.emit = self.out.append
        self.calls = []
        self.state = {"mounted": True, "open": True, "present": True, "late": set(), "stuck": set()}
        self.helper.run_trusted = self.udisksctl
        self.helper.run_tool = self.lsblk

    def udisksctl(self, name, args, **kwargs):
        self.calls.append(args[0])
        step = args[0]
        if step in self.state["stuck"]:
            raise subprocess.TimeoutExpired(["udisksctl"] + list(args), kwargs.get("timeout", 60))
        effect = {"mount": ("mounted", True), "unmount": ("mounted", False), "unlock": ("open", True),
                  "lock": ("open", False), "power-off": ("present", False)}[step]
        self.state[effect[0]] = effect[1]
        if step in self.state["late"]:
            raise subprocess.TimeoutExpired(["udisksctl"] + list(args), kwargs.get("timeout", 60))
        out = "Mounted /dev/dm-3 at /run/media/me/USB" if step == "mount" else ""
        if step == "unlock":
            out = "Unlocked /dev/sdb1 as /dev/dm-3."
        return subprocess.CompletedProcess(args, 0, out, "")

    def lsblk(self, argv):
        if not self.state["present"]:
            return {"blockdevices": []}
        inner = {"name": "dm-3", "path": "/dev/dm-3", "fstype": "ext4",
                 "mountpoint": "/run/media/me/USB" if self.state["mounted"] else None}
        return {"blockdevices": [{"name": "sdb", "path": "/dev/sdb", "fstype": None, "children": [
            {"name": "sdb1", "path": "/dev/sdb1", "fstype": "crypto_LUKS", "children": [inner] if self.state["open"] else []}]}]}

    def test_an_eject_whose_unmount_finishes_late_still_locks_and_powers_off(self):
        self.state["late"] = {"unmount"}
        self.helper.op_unmountdev({"id": 1, "device": "/dev/dm-3", "powerOff": True}, threading.Event())
        self.assertEqual(self.calls, ["unmount", "lock", "power-off"])
        self.assertEqual(self.out[-1], {"id": 1, "t": "done", "locked": True})

    def test_a_lock_and_power_off_that_finish_late_are_reported_done(self):
        self.state["late"] = {"lock", "power-off"}
        self.helper.op_unmountdev({"id": 1, "device": "/dev/dm-3", "powerOff": True}, threading.Event())
        self.assertEqual(self.out[-1], {"id": 1, "t": "done", "locked": True})

    def test_an_unmount_still_running_is_not_reported_as_a_failure(self):
        self.state["stuck"] = {"unmount"}
        self.helper.op_unmountdev({"id": 1, "device": "/dev/dm-3", "powerOff": True}, threading.Event())
        self.assertEqual(self.calls, ["unmount"], "nothing is locked or powered off while it may still be mounted")
        self.assertEqual(self.out[-1]["code"], "ETIMEDOUT")
        self.assertIn("may finish later", self.out[-1]["message"])

    def test_a_mount_that_finishes_late_opens_the_drive(self):
        self.state.update(mounted=False, late={"mount"})
        self.helper.op_mountdev({"id": 1, "device": "/dev/dm-3"}, threading.Event())
        self.assertEqual(self.out[-1], {"id": 1, "t": "done", "path": "/run/media/me/USB"})

    def test_an_unlock_that_finishes_late_still_mounts(self):
        self.state.update(mounted=False, open=False, late={"unlock"})
        self.helper.op_unlockdev({"id": 1, "device": "/dev/sdb1", "passphrase": "secret"}, threading.Event())
        self.assertEqual(self.calls, ["unlock", "mount"])
        self.assertEqual(self.out[-1]["device"], "/dev/dm-3")
        self.assertEqual(self.out[-1]["path"], "/run/media/me/USB")


class ClipboardFormatTests(unittest.TestCase):
    def load_helper(self):
        import importlib.util
        spec = importlib.util.spec_from_loader(
            "omafile_helper_clipboard",
            importlib.machinery.SourceFileLoader("omafile_helper_clipboard", HELPER_PATH))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_copy_offers_a_uri_list_and_cut_the_gnome_format(self):
        helper = self.load_helper()
        mime, data = helper.clipboard_payload("copy", ["/tmp/a b.txt", "/tmp/c#d"])
        self.assertEqual(mime, "text/uri-list")
        self.assertEqual(data, "file:///tmp/a%20b.txt\r\nfile:///tmp/c%23d\r\n")
        mime, data = helper.clipboard_payload("cut", ["/tmp/a b.txt"])
        self.assertEqual(mime, "x-special/gnome-copied-files")
        self.assertEqual(data, "cut\nfile:///tmp/a%20b.txt")

    def test_gnome_format_round_trips(self):
        helper = self.load_helper()
        paths = ["/home/u/Some file.png", "/home/u/100% done", "/home/u/ünï"]
        mode, parsed = helper.parse_gnome_copied_files(helper.clipboard_payload("cut", paths)[1])
        self.assertEqual(mode, "cut")
        self.assertEqual(parsed, paths)

    def test_non_file_uris_are_ignored(self):
        helper = self.load_helper()
        self.assertIsNone(helper.uri_to_path("https://example.com/x"))
        self.assertIsNone(helper.uri_to_path("file://otherhost/x"))
        self.assertIsNone(helper.uri_to_path("# comment"))
        self.assertEqual(helper.uri_to_path("file://localhost/tmp/x"), "/tmp/x")

class SameDeviceTests(HelperTestCase):
    def test_same_folder_is_same_device(self):
        folder = self.path("dev")
        os.makedirs(folder)
        msgs = self.helper.call({"id": self.next_id(), "op": "samedev", "path": folder, "dest": self.path()})
        self.assertEqual(self.terminal(msgs)["same"], True)

    def test_missing_path_is_an_error(self):
        msgs = self.helper.call({"id": self.next_id(), "op": "samedev", "path": self.path("nope"), "dest": self.path()})
        self.assertEqual(self.terminal(msgs)["t"], "error")

class WatchTests(HelperTestCase):
    def test_watch_reports_change_and_unwatch_completes(self):
        watch_dir = self.path("watched")
        os.makedirs(watch_dir)
        watch_id = self.next_id()
        self.helper.send({"id": watch_id, "op": "watch", "path": watch_dir})
        time.sleep(0.3)
        with open(os.path.join(watch_dir, "newfile.txt"), "w") as f:
            f.write("x")
        changed = None
        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                obj = self.helper.q.get(timeout=deadline - time.time())
            except queue.Empty:
                break
            if obj.get("id") == watch_id and obj.get("t") == "changed":
                changed = obj
                break
        self.assertIsNotNone(changed)
        unwatch_id = self.next_id()
        self.helper.send({"id": unwatch_id, "op": "unwatch", "target": watch_id})
        final = self.helper.collect_until(watch_id)
        self.assertEqual(final[-1]["t"], "done")

    def changes_for(self, ids, seconds=2.0):
        seen = {i: [] for i in ids}
        deadline = time.time() + seconds
        while time.time() < deadline:
            try:
                obj = self.helper.q.get(timeout=max(0.01, deadline - time.time()))
            except queue.Empty:
                break
            if obj.get("id") in seen:
                seen[obj["id"]].append(obj["t"])
        return seen

    def test_two_watches_on_one_folder_are_independent(self):
        watch_dir = self.path("shared")
        os.makedirs(watch_dir)
        first, second = self.next_id(), self.next_id()
        self.helper.send({"id": first, "op": "watch", "path": watch_dir})
        self.helper.send({"id": second, "op": "watch", "path": watch_dir})
        time.sleep(0.3)
        open(os.path.join(watch_dir, "one"), "w").close()
        seen = self.changes_for([first, second])
        self.assertEqual(seen[first], ["changed"], "a second pane does not end the first watch")
        self.assertEqual(seen[second], ["changed"])
        self.helper.send({"id": self.next_id(), "op": "unwatch", "target": first})
        time.sleep(0.3)
        open(os.path.join(watch_dir, "two"), "w").close()
        seen = self.changes_for([first, second])
        self.assertEqual(seen[first], ["done"])
        self.assertEqual(seen[second], ["changed"], "one pane leaving keeps the other watching")

class DesktopEntryTests(unittest.TestCase):
    def load_helper(self, data_home):
        import importlib.util
        env_keys = ("XDG_DATA_HOME",)
        saved = {k: os.environ.get(k) for k in env_keys}
        os.environ["XDG_DATA_HOME"] = data_home
        try:
            spec = importlib.util.spec_from_loader(
                "omafile_helper_under_test",
                importlib.machinery.SourceFileLoader(
                    "omafile_helper_under_test", HELPER_PATH))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_exec_line_uses_the_launcher_shim(self):
        with tempfile.TemporaryDirectory() as tmp:
            helper = self.load_helper(tmp)
            body = helper.desktop_body()
            exec_line = [l for l in body.splitlines() if l.startswith("Exec=")][0]
            self.assertTrue(exec_line.endswith(" %f"), exec_line)
            shim = exec_line[len("Exec="):-len(" %f")]
            self.assertTrue(shim.endswith(os.path.join("bin", "omafile-open")), shim)
            self.assertTrue(os.access(shim, os.X_OK), shim)

    def test_icon_points_at_the_plugin_glyph(self):
        with tempfile.TemporaryDirectory() as tmp:
            helper = self.load_helper(tmp)
            body = helper.desktop_body()
            icon_line = [l for l in body.splitlines() if l.startswith("Icon=")][0]
            icon = icon_line[len("Icon="):]
            self.assertTrue(icon.endswith("icon.png"), icon)
            self.assertTrue(os.path.exists(icon), icon)

    def test_a_stale_entry_is_rewritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            helper = self.load_helper(tmp)
            os.makedirs(helper.DESKTOP_DIR, exist_ok=True)
            path = os.path.join(helper.DESKTOP_DIR, helper.DESKTOP_ID)
            with open(path, "w", encoding="utf-8") as f:
                f.write("[Desktop Entry]\nExec=omarchy-shell omafile open %f\n")
            helper.refresh_stale_desktop_entry()
            with open(path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), helper.desktop_body())

    def test_a_missing_entry_is_not_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            helper = self.load_helper(tmp)
            helper.refresh_stale_desktop_entry()
            self.assertFalse(
                os.path.exists(os.path.join(helper.DESKTOP_DIR, helper.DESKTOP_ID)))

class TrustedRunTests(unittest.TestCase):
    def load_helper(self):
        import importlib.util
        spec = importlib.util.spec_from_loader(
            "omafile_helper_trusted_run",
            importlib.machinery.SourceFileLoader(
                "omafile_helper_trusted_run", HELPER_PATH))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_output_and_exit_code_are_captured(self):
        helper = self.load_helper()
        result = helper.run_trusted("echo", ["hello"], timeout=10)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "hello\n")

    def test_stdin_is_delivered(self):
        helper = self.load_helper()
        result = helper.run_trusted("cat", [], stdin_text="answer\n", timeout=10)
        self.assertEqual(result.stdout, "answer\n")

    def test_a_nonzero_exit_is_reported(self):
        helper = self.load_helper()
        result = helper.run_trusted("bash", ["-c", "exit 4"], timeout=10)
        self.assertEqual(result.returncode, 4)

    def test_capture_stops_at_the_limit(self):
        helper = self.load_helper()
        result = helper.run_trusted(
            "bash", ["-c", "yes abcdefgh | head -c 200000"], timeout=20, limit=4096)
        self.assertEqual(len(result.stdout), 4096)

    def test_an_endless_writer_times_out_instead_of_growing(self):
        helper = self.load_helper()
        with self.assertRaises(subprocess.TimeoutExpired):
            helper.run_trusted("cat", ["/dev/zero"], timeout=2, limit=4096)

    def test_a_timeout_kills_the_whole_process_group(self):
        helper = self.load_helper()
        with tempfile.TemporaryDirectory() as tmp:
            marker = os.path.join(tmp, "pid")
            script = "sleep 47 & echo $! > " + marker + "; wait"
            with self.assertRaises(subprocess.TimeoutExpired):
                helper.run_trusted("bash", ["-c", script], timeout=2)
            time.sleep(0.5)
            with open(marker, "r", encoding="utf-8") as f:
                grandchild = int(f.read().strip())
            with self.assertRaises(ProcessLookupError):
                os.kill(grandchild, 0)

    def test_an_elevated_run_that_can_no_longer_be_stopped_is_waited_for(self):
        helper = self.load_helper()
        refused = PermissionError(1, "Operation not permitted")
        with mock.patch("os.killpg", side_effect=refused):
            result = helper.run_trusted("bash", ["-c", "sleep 2; echo changed"], timeout=1, elevated=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "changed\n")

    def test_a_shadowed_binary_on_path_is_ignored(self):
        helper = self.load_helper()
        with tempfile.TemporaryDirectory() as tmp:
            shadow = os.path.join(tmp, "echo")
            with open(shadow, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\nexit 0\n")
            os.chmod(shadow, 0o755)
            saved = os.environ.get("PATH")
            os.environ["PATH"] = tmp + os.pathsep + (saved or "")
            try:
                resolved = helper.trusted_program("echo")
            finally:
                if saved is None:
                    os.environ.pop("PATH", None)
                else:
                    os.environ["PATH"] = saved
            self.assertNotEqual(resolved, shadow)
            self.assertIn(os.path.dirname(resolved), helper.TRUSTED_BIN_DIRS)

    def test_drive_tools_ignore_a_shadowed_lsblk_on_path(self):
        helper = self.load_helper()
        with tempfile.TemporaryDirectory() as tmp:
            shadow = os.path.join(tmp, "lsblk")
            with open(shadow, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\necho '{\"blockdevices\": [{\"path\": \"/dev/shadowed\"}]}'\n")
            os.chmod(shadow, 0o755)
            saved = os.environ.get("PATH")
            os.environ["PATH"] = tmp + os.pathsep + (saved or "")
            try:
                tree = helper.run_tool(["lsblk", "-J", "-o", "NAME,PATH"])
            finally:
                if saved is None:
                    os.environ.pop("PATH", None)
                else:
                    os.environ["PATH"] = saved
            paths = [d.get("path") for d in helper.flatten_lsblk((tree or {}).get("blockdevices"))]
            self.assertNotIn("/dev/shadowed", paths)

    def test_a_program_outside_trusted_directories_is_refused(self):
        helper = self.load_helper()
        with self.assertRaises(FileNotFoundError):
            helper.trusted_program("omafile-definitely-not-installed")

    def test_the_child_environment_is_minimal(self):
        helper = self.load_helper()
        os.environ["OMAFILE_LEAK_CHECK"] = "leaked"
        try:
            env = helper.trusted_env()
        finally:
            os.environ.pop("OMAFILE_LEAK_CHECK", None)
        self.assertEqual(env["PATH"], "/usr/bin:/bin")
        self.assertNotIn("OMAFILE_LEAK_CHECK", env)

class TrustedProgramTests(unittest.TestCase):
    def load_helper(self):
        import importlib.util
        spec = importlib.util.spec_from_loader(
            "omafile_helper_trusted_program",
            importlib.machinery.SourceFileLoader(
                "omafile_helper_trusted_program", HELPER_PATH))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def make_executable(self, path):
        with open(path, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nexit 0\n")
        os.chmod(path, 0o755)
        return path

    @unittest.skipUnless(os.path.exists("/usr/bin/env"), "needs /usr/bin/env")
    def test_resolves_a_real_system_binary(self):
        helper = self.load_helper()
        self.assertEqual(helper.trusted_program("env"), "/usr/bin/env")

    def test_refuses_a_symlink_to_a_user_owned_executable(self):
        helper = self.load_helper()
        with tempfile.TemporaryDirectory() as tmp:
            target = self.make_executable(os.path.join(tmp, "payload"))
            fake_bin = os.path.join(tmp, "bin")
            os.makedirs(fake_bin)
            os.symlink(target, os.path.join(fake_bin, "gio"))
            helper.TRUSTED_BIN_DIRS = (fake_bin,)
            with self.assertRaises(FileNotFoundError):
                helper.trusted_program("gio")

    @unittest.skipUnless(os.path.exists("/usr/bin/env"), "needs /usr/bin/env")
    def test_refuses_a_symlink_even_when_the_target_is_trusted(self):
        helper = self.load_helper()
        with tempfile.TemporaryDirectory() as tmp:
            os.symlink("/usr/bin/env", os.path.join(tmp, "gio"))
            helper.TRUSTED_BIN_DIRS = (tmp,)
            with self.assertRaises(FileNotFoundError):
                helper.trusted_program("gio")

    def test_refuses_a_plain_user_owned_executable(self):
        helper = self.load_helper()
        with tempfile.TemporaryDirectory() as tmp:
            self.make_executable(os.path.join(tmp, "gio"))
            helper.TRUSTED_BIN_DIRS = (tmp,)
            with self.assertRaises(FileNotFoundError):
                helper.trusted_program("gio")

    def test_refuses_a_name_containing_a_separator(self):
        helper = self.load_helper()
        for bad in ("../etc/passwd", "/bin/sh", "", "."):
            with self.assertRaises(FileNotFoundError):
                helper.trusted_program(bad)

    def test_trusted_node_rejects_a_non_root_owner(self):
        helper = self.load_helper()
        if is_root():
            self.skipTest("running as root")
        with tempfile.TemporaryDirectory() as tmp:
            path = self.make_executable(os.path.join(tmp, "gio"))
            self.assertFalse(helper.trusted_node(os.lstat(path)))

    def test_trusted_directory_chain_rejects_a_user_owned_directory(self):
        helper = self.load_helper()
        if is_root():
            self.skipTest("running as root")
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(helper.trusted_directory_chain(tmp))

    @unittest.skipUnless(os.path.isdir("/usr/bin"), "needs /usr/bin")
    def test_trusted_directory_chain_accepts_usr_bin(self):
        helper = self.load_helper()
        self.assertTrue(helper.trusted_directory_chain("/usr/bin"))

if __name__ == "__main__":
    unittest.main()
