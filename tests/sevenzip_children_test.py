import os
from pathlib import Path
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

BIN = Path(__file__).resolve().parents[1] / "bin"
sys.path.insert(0, str(BIN))
import sevenzip as z


def alive(pid):
    try:
        state = Path("/proc/%d/stat" % pid).read_text().rsplit(")", 1)[1].split()[0]
    except (FileNotFoundError, ProcessLookupError):
        return False
    return state != "Z"


def gone(pid, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not alive(pid):
            return True
        time.sleep(0.02)
    return False


def wait_for(path, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            text = path.read_text().strip()
        except FileNotFoundError:
            text = ""
        if text:
            return int(text)
        time.sleep(0.02)
    raise AssertionError("no pid in %s" % path)


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux process handling")
class SevenZipChildren(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.strays = []
        self.addCleanup(self.reap)

    def reap(self):
        for pid in self.strays:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    def fake(self, body):
        exe = self.base / "fake-7z"
        exe.write_text("#!/bin/sh\n" + body, encoding="utf-8")
        exe.chmod(0o755)
        return str(exe)

    def test_a_killed_helper_takes_7zip_with_it(self):
        pid_file = self.base / "pid"
        exe = self.fake("echo $$ > '%s'\nexec sleep 30\n" % pid_file)
        code = ("import sys, threading\nsys.path.insert(0, %r)\nimport sevenzip as z\n"
                "job = threading.Thread(target=z.run, args=(%r, ['x'], threading.Event()))\n"
                "job.start()\njob.join()\n") % (str(BIN), exe)
        helper = subprocess.Popen([sys.executable, "-I", "-c", code], stderr=subprocess.DEVNULL)
        try:
            child = wait_for(pid_file)
            self.strays.append(child)
        finally:
            helper.kill()
            helper.wait()
        self.assertTrue(gone(child), "7-Zip outlived the helper")

    def test_cancel_stops_the_whole_7zip_process_group(self):
        pid_file = self.base / "pid"
        grand_file = self.base / "grand"
        exe = self.fake("sleep 30 &\necho $! > '%s'\necho $$ > '%s'\nwait\n" % (grand_file, pid_file))
        event = threading.Event()
        failures = []
        def job():
            try:
                z.run(exe, ["x"], event)
            except Exception as err:
                failures.append(err)
        worker = threading.Thread(target=job)
        worker.start()
        child = wait_for(pid_file)
        grandchild = wait_for(grand_file)
        self.strays.extend([child, grandchild])
        started = time.monotonic()
        event.set()
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(["Cancelled"], [str(e) for e in failures])
        self.assertTrue(gone(child))
        self.assertTrue(gone(grandchild), "a process 7-Zip started outlived the cancel")
        self.assertFalse(z._children)

    def test_7zip_runs_in_its_own_process_group(self):
        exe = self.fake("read -r pid name state parent group rest < /proc/$$/stat\necho $group $$\n")
        group, own = z.run(exe, ["l"], threading.Event()).split()
        self.assertEqual(group, own)
        self.assertNotEqual(int(group), os.getpgrp())


@unittest.skipUnless(sys.platform.startswith("linux"), "Omafile helper requires Linux")
class HelperLaunch(unittest.TestCase):
    def setUp(self):
        self.handler = runpy.run_path(str(BIN / "omafile-helper"))["op_sevenzip"]
        self.api = self.handler.__globals__
        self.addCleanup(setattr, z, "environment", z.environment)

    def test_7zip_is_found_through_trusted_program(self):
        asked = []
        with patch.dict(self.api, {"trusted_program": lambda name: asked.append(name) or "/usr/bin/7z"}):
            self.assertEqual("/usr/bin/7z", self.api["sevenzip_program"]())
        self.assertEqual(["7z"], asked)

    def test_7zip_runs_with_the_trusted_environment_and_tz(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            dump = base / "env"
            exe = base / "fake-7z"
            exe.write_text("#!/bin/sh\nenv > '%s'\nexit 2\n" % dump, encoding="utf-8")
            exe.chmod(0o755)
            target = base / "a.zip"
            target.write_bytes(b"not an archive")
            events = []
            injected = {"TZ": "America/Toronto", "LD_PRELOAD": "/nonexistent/inject.so", "OMAFILE_INJECTED": "1",
                        "PATH": "/nonexistent/bin:" + os.environ.get("PATH", "")}
            with patch.dict(os.environ, injected), \
                    patch.dict(self.api, {"sevenzip_program": lambda: str(exe), "emit": events.append}):
                self.handler(dict(id=1, op="sevenzip", action="identify", path=str(target)), threading.Event())
                expected = dict(self.api["trusted_env"](), TZ="America/Toronto")
            self.assertEqual([{"id": 1, "t": "done", "readable": False}], events)
            seen = dict(line.split("=", 1) for line in dump.read_text().splitlines() if "=" in line)
            for shell_own in ("PWD", "OLDPWD", "SHLVL", "_"):
                seen.pop(shell_own, None)
            self.assertEqual(expected, seen)


@unittest.skipUnless(os.environ.get("SEVENZIP") or shutil.which("7z"), "7zip required")
class ScratchAfterKill(unittest.TestCase):
    def test_an_extraction_folder_left_by_a_killed_helper_is_removed_by_the_next_extraction(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            archive = base / "a.zip"
            with zipfile.ZipFile(archive, "w") as out:
                out.writestr("item.txt", "item")
            dest = base / "dest"
            dest.mkdir()
            stopped = subprocess.Popen(["true"])
            stopped.wait()
            left = dest / (".omafile-extract-%d-abandoned" % stopped.pid)
            (left / "files").mkdir(parents=True)
            (left / "files" / "secret.txt").write_text("decrypted", encoding="utf-8")
            def deliver(paths, target):
                for path in paths:
                    shutil.move(str(path), str(target))
                return {}
            z.process(os.environ.get("SEVENZIP") or shutil.which("7z"),
                      dict(action="extract", path=str(archive), dest=str(dest)), threading.Event(), None, deliver)
            self.assertEqual(["item.txt"], os.listdir(dest))


if __name__ == "__main__":
    unittest.main()
