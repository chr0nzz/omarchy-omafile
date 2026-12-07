import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"bin"))
import linkoding as link


class Linkoding(unittest.TestCase):
    def ladder(self, mode, answers):
        calls = []
        def attempt(flags):
            calls.append(flags)
            result = answers.pop(0)
            if isinstance(result, Exception):
                raise result
            return result
        result = link.dispatch(mode, 2, attempt)
        self.assertFalse(answers)
        return result, calls

    def test_ladders(self):
        self.assertEqual(self.ladder("rich",[link.OVERSIZE,"#r:abc"])[1],
                         [{"rich":True,"version":2},{"rich":True,"version":3,"b64Src":True}])
        self.assertEqual(self.ladder("safe",[subprocess.TimeoutExpired("encode",15),"#abc"])[1],
                         [{"safe":True,"version":2},{"version":4}])
        self.assertEqual(self.ladder("rich",[RuntimeError(),"#abc"])[1],
                         [{"rich":True,"version":2}]*2)
        self.assertEqual(self.ladder("make",["#share:abc"])[1],[{"make":True}])
        with self.assertRaises(ValueError):
            self.ladder("safe",[link.OVERSIZE,link.OVERSIZE])
        with self.assertRaises(ValueError):
            self.ladder("make",[link.OVERSIZE])

    def test_bases(self):
        for value in ["mk.example.org/make","mk.example.org/make/", "https://mk.example.org/make///"]:
            self.assertEqual(link.base(value,"fallback"),"https://mk.example.org/make/")
        self.assertEqual(link.base("http://localhost:8080/site","fallback"),"http://localhost:8080/site/")
        for value in ["javascript://nowhere","a.example/#fragment","user@host","a.example/?q","bad host"]:
            with self.assertRaises(ValueError):
                link.base(value,"fallback")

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

    def test_worker_accepts_job_as_json_on_stdin(self):
        runtimes = [runtime for stem in ("bun", "node") if (runtime := shutil.which(stem + (".exe" if os.name == "nt" else "")))
                    and Path(runtime).suffix.lower() not in (".cmd", ".bat")]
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

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux file descriptors required")
    def test_worker_reads_selected_inode_and_keeps_original_display_name(self):
        try:
            runtime = link.trusted_runtime()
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
                code, url = link.encode(req, env, runtime, opened.fileno(), threading.Event())
            with source.open("rb") as replacement:
                other, _ = link.encode(req, env, runtime, replacement.fileno(), threading.Event())
            self.assertTrue(code.startswith("#share:"))
            self.assertEqual(url, "https://example.com/mk/" + code)
            self.assertNotEqual(other, code)
