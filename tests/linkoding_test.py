import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"bin"))
import linkoding as link


def alive(pid):
    try:
        with open("/proc/%d/stat" % pid) as stat:
            return stat.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def wait_for(path, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists() and path.read_text().strip():
            return path.read_text().strip()
        time.sleep(0.05)
    raise AssertionError("%s never appeared" % path)


class Linkoding(unittest.TestCase):
    def ladder(self, mode, answers, version=2):
        calls = []
        def attempt(flags):
            calls.append(flags)
            result = answers.pop(0)
            if isinstance(result, Exception):
                raise result
            return result
        result = link.dispatch(mode, version, attempt)
        self.assertFalse(answers)
        return result, calls

    def test_ladders(self):
        self.assertEqual(self.ladder("rich",[link.OVERSIZE,"#r:abc"]),
                         (("#r:abc", "v2 was too long, so v3 base64 was used"),
                          [{"rich":True,"version":2},{"rich":True,"version":3,"b64Src":True}]))
        self.assertEqual(self.ladder("safe",[link.OVERSIZE,"#share:abc"])[0],
                         ("#share:abc", "v2 was too long, so a Make link was used"))
        self.assertEqual(self.ladder("rich",[RuntimeError(),"#abc"]),
                         (("#abc", ""), [{"rich":True,"version":2}]*2))
        self.assertEqual(self.ladder("make",["#share:abc"]), (("#share:abc", ""), [{"make":True}]))
        with self.assertRaises(ValueError):
            self.ladder("safe",[link.OVERSIZE,link.OVERSIZE])
        with self.assertRaises(ValueError):
            self.ladder("make",[link.OVERSIZE])

    def test_a_timed_out_safe_link_stays_safe_and_says_the_codec_changed(self):
        result, calls = self.ladder("safe",[subprocess.TimeoutExpired("encode",15),"#abc"])
        self.assertEqual(calls, [{"safe":True,"version":2},{"safe":True,"version":4}])
        self.assertEqual(result, ("#abc", "v2 took too long, so v4 was used"))
        result, calls = self.ladder("rich",[subprocess.TimeoutExpired("encode",15),"#r:abc"], version=3)
        self.assertEqual(calls, [{"rich":True,"version":3},{"rich":True,"version":4}])
        with self.assertRaisesRegex(ValueError, "took longer than 15 seconds"):
            self.ladder("safe",[subprocess.TimeoutExpired("encode",15)], version=4)
        with self.assertRaisesRegex(ValueError, "took longer than 15 seconds"):
            self.ladder("safe",[subprocess.TimeoutExpired("encode",15)]*2)

    def test_bases(self):
        for value in ["mk.example.org/make","mk.example.org/make/", "https://mk.example.org/make///"]:
            self.assertEqual(link.base(value,"fallback"),"https://mk.example.org/make/")
        self.assertEqual(link.base("http://localhost:8080/site","fallback"),"http://localhost:8080/site/")
        for value in ["javascript://nowhere","a.example/#fragment","user@host","a.example/?q","bad host"]:
            with self.assertRaises(ValueError):
                link.base(value,"fallback")

    def test_plain_http_is_only_for_this_machine(self):
        for value in ["http://127.0.0.1:4000", "http://127.8.9.10/view", "http://[::1]:8080", "http://LOCALHOST"]:
            self.assertTrue(link.base(value).startswith("http://"))
        for value in ["http://example.org", "http://192.168.1.4:8080", "http://localhost.example.org",
                      "http://[::ffff:8.8.8.8]", "http://10.0.0.1"]:
            with self.assertRaisesRegex(ValueError, "https"):
                link.base(value)

    def test_delivery_keeps_fragment_verbatim_and_limits_browser_by_bytes(self):
        copied = []
        code = "#m:a#b%20/+?"
        url = "https://example.com/" + code
        self.assertEqual(link.deliver(code, url, False, copied.append), {"url": url})
        self.assertEqual(copied, [])
        self.assertEqual(link.deliver(code, url, True, copied.append), {"copied": "fragment"})
        large = url + "é" * 60000
        self.assertEqual(link.deliver(code, large, False, copied.append), {"copied": "url"})
        self.assertEqual(copied, [code, large])

    def test_cancellation_does_not_retry(self):
        from unittest.mock import Mock
        attempt = Mock(side_effect=InterruptedError("cancelled"))
        with self.assertRaises(InterruptedError):
            link.dispatch("safe", 3, attempt)
        self.assertEqual(attempt.call_count, 1)

    def fake_runtime(self, directory, body):
        runtime = Path(directory) / "runtime"
        runtime.write_text("#!/bin/sh\n" + body)
        runtime.chmod(0o700)
        return str(runtime)

    def request(self, directory, name="notes.md"):
        return dict(path=str(Path(directory) / name), mode="safe", variant="v3",
                    linkBase="example.com/ln/", makeBase="example.com/mk/")

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux process control required")
    def test_cancel_stops_the_worker_and_everything_it_started(self):
        with tempfile.TemporaryDirectory() as directory:
            pids = Path(directory) / "pids"
            runtime = self.fake_runtime(directory, 'sleep 60 & echo "$$ $!" > "%s"\nwait\n' % pids)
            source = Path(directory) / "notes.md"
            source.write_text("# Notes")
            event = threading.Event()
            failure = []
            def run():
                with source.open("rb") as opened:
                    try:
                        link.encode(self.request(directory), {"PATH": os.defpath}, runtime, opened.fileno(), event)
                    except InterruptedError as e:
                        failure.append(e)
            worker = threading.Thread(target=run)
            worker.start()
            shell, child = map(int, wait_for(pids).split())
            started = time.monotonic()
            event.set()
            worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertLess(time.monotonic() - started, 2)
            self.assertEqual(len(failure), 1)
            deadline = time.monotonic() + 5
            while (alive(shell) or alive(child)) and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertFalse(alive(shell))
            self.assertFalse(alive(child))

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux process control required")
    def test_worker_dies_with_the_helper_and_has_its_own_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            pid = Path(directory) / "pid"
            limits = Path(directory) / "limits"
            runtime = self.fake_runtime(directory, 'cat /proc/self/limits > "%s"\necho $$ > "%s"\nexec sleep 60\n'
                                        % (limits, pid))
            (Path(directory) / "notes.md").write_text("# Notes")
            script = ("import sys, threading\nsys.path.insert(0, sys.argv[1])\nimport linkoding\n"
                      "with open(sys.argv[3], 'rb') as f:\n"
                      "    linkoding.encode(dict(path=sys.argv[3], mode='safe', variant='v3', linkBase='a.example',"
                      " makeBase='b.example'), {'PATH': '/usr/bin:/bin'}, sys.argv[2], f.fileno(), threading.Event())\n")
            helper = subprocess.Popen([sys.executable, "-I", "-c", script, str(link.WORKER.parents[1]), runtime,
                                       str(Path(directory) / "notes.md")], stderr=subprocess.DEVNULL)
            try:
                worker = int(wait_for(pid))
                self.assertEqual(os.getsid(worker), worker)
                cpu = next(line for line in limits.read_text().splitlines() if line.startswith("Max cpu time"))
                self.assertEqual(cpu.split()[3:5], [str(link.CPU_LIMIT)] * 2)
                data = next(line for line in limits.read_text().splitlines() if line.startswith("Max data size"))
                self.assertEqual(data.split()[3:5], [str(1024 << 20)] * 2, "the worker has a hard memory budget")
                helper.kill()
                helper.wait(5)
                deadline = time.monotonic() + 5
                while alive(worker) and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertFalse(alive(worker))
            finally:
                helper.kill()
                helper.wait(5)
                if pid.exists() and alive(int(pid.read_text())):
                    os.kill(int(pid.read_text()), signal.SIGKILL)

    def test_a_worker_that_runs_out_of_its_memory_budget_says_so(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "notes.md"
            source.write_text("# Notes")
            for crash in ("FATAL ERROR: Reached heap limit Allocation failed - JavaScript heap out of memory",
                          "terminate called after throwing an instance of 'std::bad_alloc'",
                          "terminate called after throwing an instance of 'St9bad_alloc'"):
                runtime = self.fake_runtime(directory, 'echo "%s" >&2\nexit 134\n' % crash)
                with self.subTest(crash=crash), source.open("rb") as opened:
                    with self.assertRaisesRegex(RuntimeError, "^This file needs more than the 1024 MB of memory Linkoder may use$"):
                        link.encode(self.request(directory), {"PATH": os.defpath}, runtime, opened.fileno(), threading.Event())

    def test_a_large_file_still_reaches_the_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            ran = Path(directory) / "ran"
            runtime = self.fake_runtime(directory, 'touch "%s"\nprintf "#abc"\n' % ran)
            source = Path(directory) / "notes.json"
            source.write_bytes(b"")
            os.truncate(source, link.SOURCE_CAP)
            with source.open("rb") as opened:
                code, url, note = link.encode(self.request(directory, "notes.json"), {"PATH": os.defpath}, runtime,
                                              opened.fileno(), threading.Event())
            self.assertEqual((code, url, note), ("#abc", "https://example.com/ln/#abc", ""))
            self.assertTrue(ran.exists(), "a file at the size cap is still encoded")

    def test_a_file_over_the_size_cap_is_refused_before_a_worker_starts(self):
        with tempfile.TemporaryDirectory() as directory:
            ran = Path(directory) / "ran"
            runtime = self.fake_runtime(directory, 'touch "%s"\nprintf "#abc"\n' % ran)
            source = Path(directory) / "notes.json"
            source.write_bytes(b"")
            os.truncate(source, link.SOURCE_CAP + 1)
            for value in link.MEMORY_STOPS:
                with self.subTest(memoryMB=value), source.open("rb") as opened:
                    with self.assertRaisesRegex(ValueError, "^Linkoder only links files up to 16 MB$"):
                        link.encode(dict(self.request(directory, "notes.json"), memoryMB=value), {"PATH": os.defpath},
                                    runtime, opened.fileno(), threading.Event())
            self.assertFalse(ran.exists(), "no worker reads a file over the cap")

    def test_workers_share_one_memory_budget(self):
        for value, together in [(1024, 2), (1536, 2), (2048, 2), (3072, 1), (4096, 1)]:
            with self.subTest(memoryMB=value):
                pool = link.Pool(2, link.SHARED_MEMORY)
                self.assertEqual([pool.acquire(value << 20, 0) for _ in range(3)],
                                 [True] * together + [False] * (3 - together))
                pool.release(value << 20)
                self.assertTrue(pool.acquire(value << 20, 0), "a finished worker hands its memory back")
        self.assertEqual(link.SHARED_MEMORY, 4096 << 20)

    def test_a_link_waits_for_memory_then_says_linkoder_is_busy(self):
        with tempfile.TemporaryDirectory() as directory:
            ran = Path(directory) / "ran"
            runtime = self.fake_runtime(directory, 'touch "%s"\nprintf "#abc"\n' % ran)
            source = Path(directory) / "notes.md"
            source.write_text("# Notes")
            def encode(event):
                with source.open("rb") as opened:
                    return link.encode(dict(self.request(directory), memoryMB=2048), {"PATH": os.defpath}, runtime,
                                       opened.fileno(), event)
            held = 3072 << 20
            pool = link.Pool(2, link.SHARED_MEMORY)
            self.assertTrue(pool.acquire(held, 0))
            with patch.object(link, "POOL", pool):
                with patch.object(link, "LIMIT", 0.1), self.assertRaisesRegex(ValueError, "^Linkoder is busy with other files"):
                    encode(threading.Event())
                cancelled = threading.Event()
                cancelled.set()
                with self.assertRaises(InterruptedError):
                    encode(cancelled)
                self.assertFalse(ran.exists(), "no worker starts without its memory")
                timer = threading.Timer(0.3, pool.release, [held])
                timer.start()
                self.assertEqual(encode(threading.Event())[0], "#abc")
                timer.join()
            self.assertEqual((pool.workers, pool.memory), (2, link.SHARED_MEMORY))

    def test_a_failed_link_hands_its_memory_back(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = self.fake_runtime(directory, "exit 1\n")
            source = Path(directory) / "notes.md"
            source.write_text("# Notes")
            pool = link.Pool(2, link.SHARED_MEMORY)
            with patch.object(link, "POOL", pool), source.open("rb") as opened:
                with self.assertRaises(RuntimeError):
                    link.encode(dict(self.request(directory), memoryMB=4096), {"PATH": os.defpath}, runtime,
                                opened.fileno(), threading.Event())
            self.assertEqual((pool.workers, pool.memory), (2, link.SHARED_MEMORY))

    def test_the_message_names_the_budget_that_was_asked_for(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = self.fake_runtime(directory, 'echo "FATAL ERROR: JavaScript heap out of memory" >&2\nexit 134\n')
            source = Path(directory) / "notes.md"
            source.write_text("# Notes")
            for value, named in [(2048, "2048 MB"), (4096.0, "4096 MB"), (512, "1024 MB"), (1032, "1024 MB"), (8192, "1024 MB"),
                                  ("wide open", "1024 MB")]:
                with source.open("rb") as opened:
                    with self.assertRaisesRegex(RuntimeError,
                                                "^This file needs more than the %s of memory Linkoder may use$" % named):
                        link.encode(dict(self.request(directory), memoryMB=value), {"PATH": os.defpath}, runtime,
                                    opened.fileno(), threading.Event())

    def test_the_settings_ladder_offers_exactly_the_helper_stops(self):
        with (link.WORKER.parents[2] / "components" / "LinkoderSettings.qml").open() as panel:
            line = next(row for row in panel if "property var stops:" in row)
        listed = [int(value) for value in line[line.index("[") + 1:line.index("]")].split(",")]
        self.assertEqual(listed, list(link.MEMORY_STOPS), "every stop the slider offers is a budget the helper takes")

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux process control required")
    def test_a_value_between_stops_gets_the_default_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            limits = Path(directory) / "limits"
            runtime = self.fake_runtime(directory, 'cat /proc/self/limits > "%s"\nprintf "#abc"\n' % limits)
            source = Path(directory) / "notes.md"
            source.write_text("# Notes")
            with source.open("rb") as opened:
                code, _, _ = link.encode(dict(self.request(directory), memoryMB=1032), {"PATH": os.defpath}, runtime,
                                         opened.fileno(), threading.Event())
            self.assertEqual(code, "#abc")
            data = next(line for line in limits.read_text().splitlines() if line.startswith("Max data size"))
            self.assertEqual(data.split()[3:5], [str(1024 << 20)] * 2, "1032 MB is no stop, so the default bounds the worker")

    def test_runtime_prefers_trusted_programs(self):
        self.assertEqual(link.trusted_runtime(lambda name: "/usr/bin/" + name), "/usr/bin/bun")
        def node_only(name):
            if name != "node":
                raise FileNotFoundError(name)
            return "/usr/local/bin/node"
        self.assertEqual(link.trusted_runtime(node_only), "/usr/local/bin/node")

    @unittest.skipUnless(sys.platform.startswith("linux"), "POSIX permissions required")
    def test_runtime_falls_back_to_the_path_entry_itself_so_shims_work(self):
        def missing(name):
            raise FileNotFoundError(name)
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            root = Path(directory)
            root.chmod(0o700)
            shims, tools, open_dir = root / "shims", root / "tools", root / "open"
            for folder in (shims, tools, open_dir):
                folder.mkdir(mode=0o700)
            node = shutil.which("node", path=os.defpath + os.pathsep + os.environ.get("PATH", ""))
            multicall = tools / "multicall"
            multicall.write_text('#!/bin/sh\ncase "${0##*/}" in node) exec "%s" "$@";; esac\nexit 9\n' % node)
            multicall.chmod(0o755)
            (shims / "node").symlink_to(multicall)
            (open_dir / "bun").symlink_to(multicall)
            open_dir.chmod(0o777)
            with patch.dict(os.environ, {"PATH": os.pathsep.join(["relative", str(open_dir), str(shims)])}):
                runtime = link.trusted_runtime(missing)
            self.assertEqual(runtime, str(shims / "node"))
            with patch.dict(os.environ, {"PATH": os.pathsep.join(["relative", str(open_dir)])}):
                with self.assertRaisesRegex(ValueError, "Install Bun or Node.js"):
                    link.trusted_runtime(missing)
            open_dir.chmod(0o700)
            if not node:
                self.skipTest("Node.js required to run through the shim")
            source = root / "notes.md"
            source.write_text("# Notes")
            with source.open("rb") as opened:
                code, url, note = link.encode(dict(self.request(root), mode="make"), {"PATH": "/usr/bin:/bin", "HOME": str(Path.home())},
                                              runtime, opened.fileno(), threading.Event())
            self.assertTrue(code.startswith("#share:"))

    def test_worker_accepts_job_as_json_on_stdin(self):
        runtimes = [runtime for stem in ("bun", "node") if (runtime := shutil.which(stem + (".exe" if os.name == "nt" else "")))
                    and Path(runtime).suffix.lower() not in (".cmd", ".bat")]
        required = os.environ.get("OMAFILE_WORKER_RUNTIMES", "").split()
        self.assertEqual([stem for stem in required if not shutil.which(stem)], [], "runtimes this run requires")
        if not runtimes:
            self.skipTest("Bun or Node.js required")
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "one (α).md"
            source.write_text("# Example\n\nsome text", encoding="utf-8")
            job = json.dumps(dict(path=str(source), name=source.name, version=3, rich=True,
                                  makeBase="https://example.com/make/")).encode()
            outputs = [subprocess.run([runtime, str(link.WORKER)], input=job, stdout=subprocess.PIPE,
                                      check=True, timeout=15).stdout for runtime in runtimes]
            self.assertTrue(outputs[0].startswith(b"#m:"))
            self.assertTrue(all(result == outputs[0] for result in outputs))

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux process control required")
    def test_a_small_file_fits_the_memory_budget_on_every_runtime(self):
        runtimes = [runtime for stem in ("bun", "node") if (runtime := shutil.which(stem))]
        if not runtimes:
            self.skipTest("Bun or Node.js required")
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "notes.md"
            source.write_text("# Notes")
            for runtime in runtimes:
                with self.subTest(runtime=runtime), source.open("rb") as opened:
                    code, _, note = link.encode(self.request(directory), {"PATH": os.defpath, "HOME": str(Path.home())}, runtime,
                                                opened.fileno(), threading.Event())
                    self.assertTrue(code.startswith("#"))
                    self.assertEqual(note, "")

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux file descriptors required")
    def test_worker_reads_selected_inode_and_keeps_original_display_name(self):
        def system(name):
            found = shutil.which(name, path="/usr/bin:/bin:/usr/local/bin")
            if not found:
                raise FileNotFoundError(name)
            return found
        try:
            runtime = link.trusted_runtime(system)
        except ValueError as e:
            self.skipTest(str(e))
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "notes.md"
            source.write_bytes(b"# Original")
            req = dict(path=str(source), mode="make", variant="v3", linkBase="example.com/ln/", makeBase="example.com/mk/")
            env = {"PATH": os.defpath}
            with source.open("rb") as opened:
                source.rename(source.with_suffix(".old"))
                source.write_bytes(b"Different file")
                code, url, _ = link.encode(req, env, runtime, opened.fileno(), threading.Event())
            with source.open("rb") as replacement:
                other, _, _ = link.encode(req, env, runtime, replacement.fileno(), threading.Event())
            self.assertTrue(code.startswith("#share:"))
            self.assertEqual(url, "https://example.com/mk/" + code)
            self.assertNotEqual(other, code)


class LinkoderOp(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "bin" / "omafile-helper"
        loader = importlib.machinery.SourceFileLoader("linkoder_helper", str(path))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        self.helper = importlib.util.module_from_spec(spec)
        loader.exec_module(self.helper)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def program(self, name, body):
        path = self.dir / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o700)
        return str(path)

    def clipboard(self, sensitive):
        usage = "  --sensitive\t\tHint that the content is sensitive." if sensitive else "  --type mime"
        return self.program("wl-copy-%d" % sensitive, 'if [ "$1" = --help ]; then echo "%s"; exit 0; fi\n'
                            'printf "%%s\\n" "$@" > "%s/args"\ncat > "%s/data"\n' % (usage, self.dir, self.dir))

    def test_linkoder_copies_are_marked_sensitive_when_wl_copy_supports_it(self):
        for sensitive in (True, False):
            fake = self.clipboard(sensitive)
            with patch.object(self.helper, "trusted_program", return_value=fake):
                self.helper.copy_sensitive_text("https://example.org/#m:abc")
            args = (self.dir / "args").read_text().split()
            self.assertEqual(args, (["--sensitive"] if sensitive else []) + ["--type", "text/plain;charset=utf-8"])
            self.assertEqual((self.dir / "data").read_text(), "https://example.org/#m:abc")

    def test_long_links_are_copied_and_the_done_message_says_so(self):
        source = self.dir / "notes.md"
        source.write_text("# Notes")
        long_code = "#m:" + "a" * 130000
        programs = {"bun": self.program("bun", 'cat > /dev/null\nprintf "%s"\n' % long_code),
                    "wl-copy": self.clipboard(True)}
        def lookup(name):
            if name not in programs:
                raise FileNotFoundError(name)
            return programs[name]
        req = dict(id=7, op="linkoder", path=str(source), mode="safe", variant="v3",
                   linkBase="ln.example.org", makeBase="mk.example.org")
        with patch.object(self.helper, "trusted_program", side_effect=lookup), \
                patch.object(self.helper, "emit") as emit:
            self.helper.dispatch(req)
        self.assertEqual(emit.call_args.args[0], {"id": 7, "t": "done", "note": "", "copied": "url"})
        self.assertEqual((self.dir / "data").read_text(), "https://ln.example.org/" + long_code)
        self.assertEqual((self.dir / "args").read_text().split()[0], "--sensitive")
