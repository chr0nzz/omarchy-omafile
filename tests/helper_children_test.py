import json
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

HELPER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin", "omafile-helper")
RUNNER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "helper_runner.py")

PARENT = textwrap.dedent("""
    import importlib.machinery, importlib.util, sys, threading
    spec = importlib.util.spec_from_loader("omafile_helper", importlib.machinery.SourceFileLoader("omafile_helper", sys.argv[1]))
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    script = "echo $$ > %s; exec sleep 30" % sys.argv[2]
    getattr(helper, sys.argv[3])(["/bin/sh", "-c", script], [], threading.Event(), 60)
""")


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        with open("/proc/%d/stat" % pid) as f:
            return f.read().split(") ", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def dead_pid():
    proc = subprocess.Popen(["/bin/true"])
    proc.wait()
    return proc.pid


class ChildLifetimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def child_of_killed_helper(self, runner):
        pidfile = os.path.join(self.tmp.name, "child.pid")
        parent = subprocess.Popen([sys.executable, "-c", PARENT, HELPER, pidfile, runner])
        deadline = time.monotonic() + 10
        while not os.path.exists(pidfile) and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.2)
        with open(pidfile) as f:
            child = int(f.read())
        parent.kill()
        parent.wait()
        deadline = time.monotonic() + 5
        while alive(child) and time.monotonic() < deadline:
            time.sleep(0.05)
        if alive(child):
            os.kill(child, signal.SIGKILL)
            return True
        return False

    def test_a_media_tool_dies_with_a_helper_killed_outright(self):
        self.assertFalse(self.child_of_killed_helper("run_media"))


class AbandonedWorkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.helper = subprocess.Popen([sys.executable, RUNNER, "{}"], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)

    def tearDown(self):
        self.helper.stdin.close()
        self.helper.wait(timeout=15)
        self.helper.stdout.close()
        self.tmp.cleanup()

    def call(self, req):
        self.helper.stdin.write(json.dumps(req) + "\n")
        self.helper.stdin.flush()
        while True:
            msg = json.loads(self.helper.stdout.readline())
            if msg.get("id") == req["id"] and msg.get("t") in ("done", "error"):
                return msg

    def test_work_left_by_a_killed_helper_is_removed_and_live_work_is_kept(self):
        dest = os.path.join(self.root, "dest")
        os.makedirs(dest)
        gone = dead_pid()
        stale_part = os.path.join(dest, ".omafile-part-%d.abc" % gone)
        stale_dir = os.path.join(dest, ".omafile-extract-%d.abc" % gone)
        live_part = os.path.join(dest, ".omafile-part-%d.abc" % os.getpid())
        other = os.path.join(dest, ".omafile-extract-%d-7zip" % gone)
        for path in (stale_part, live_part):
            with open(path, "w") as f:
                f.write("x")
        os.makedirs(os.path.join(stale_dir, "inner"))
        os.makedirs(other)
        src = os.path.join(self.root, "a.txt")
        with open(src, "w") as f:
            f.write("a")
        done = self.call({"id": 1, "op": "copy", "sources": [src], "dest": dest, "conflict": "ask"})
        self.assertEqual(done["t"], "done")
        self.assertFalse(os.path.exists(stale_part))
        self.assertFalse(os.path.exists(stale_dir))
        self.assertTrue(os.path.exists(live_part), "work of a helper that is still running is kept")
        self.assertTrue(os.path.exists(other), "7-Zip scratch folders are left to the 7-Zip cleanup")
        self.assertTrue(os.path.exists(os.path.join(dest, "a.txt")))


if __name__ == "__main__":
    unittest.main()
