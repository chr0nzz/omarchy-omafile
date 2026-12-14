import io
import os
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import sevenzip as z


class WarningCaps(unittest.TestCase):
    def test_a_reply_keeps_a_bounded_number_of_short_warnings(self):
        def flood(exe, req, event, conflict, deliver, warn, progress=None):
            for i in range(3000):
                warn("%05d " % i + "w" * 5000)
            for i in range(3000):
                warn("%05d " % i + "w" * 5000)
            return {}
        with patch("sevenzip_layers.dispatch", flood):
            result = z.process(None, dict(action="list", path="/tmp/flood.zip"), threading.Event(), None, None)
        warnings = result["warnings"]
        self.assertLessEqual(len(warnings), 51)
        self.assertLessEqual(sum(map(len, warnings)), 20000)
        self.assertTrue(all(len(w) <= 2049 for w in warnings))
        self.assertRegex(warnings[-1], r"^\(\+\d+ more warnings\)$")
        self.assertEqual(3000, len(warnings) - 1 + int(warnings[-1][2:].split()[0]))

    def test_a_long_prompt_is_cut_before_it_is_shown(self):
        shown = []
        def ask(exe, req, event, conflict, deliver, warn, progress=None):
            warn("x" * 100000)
            return {}
        with patch("sevenzip_layers.dispatch", ask):
            z.process(None, dict(action="extract", path="/tmp/a.zip"), threading.Event(), None, None,
                      lambda message: shown.append(message) or True)
        self.assertEqual(1, len(shown))
        self.assertLessEqual(len(shown[0]), 2049)


@unittest.skipUnless(os.environ.get("SEVENZIP") or shutil.which("7z"), "7zip required")
class WarningFlood(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.exe = os.environ.get("SEVENZIP") or shutil.which("7z")

    def tar(self, names):
        archive = self.base / "flood.tar"
        with tarfile.open(archive, "w", format=tarfile.PAX_FORMAT) as tar:
            for name in names:
                tar.addfile(tarfile.TarInfo(name), io.BytesIO(b""))
        return archive

    def test_names_7zip_cannot_address_become_one_short_warning(self):
        archive = self.tar(["%05d\x01" % i + "x" * 300 for i in range(3000)] + ["ok.txt"])
        result = z.process(self.exe, dict(action="list", path=str(archive)), threading.Event(), None, None)
        self.assertEqual(["ok.txt"], [r["path"] for r in result["rows"]])
        self.assertEqual(1, len(result["warnings"]), result["warnings"][:3])
        self.assertTrue(result["warnings"][0].startswith("Skipping name 7-Zip cannot address (3000): 00000\\x01xxx"))
        self.assertIn("(+2992 more)", result["warnings"][0])
        self.assertLess(len(result["warnings"][0]), 1200)

    def test_duplicate_names_become_one_short_warning(self):
        archive = self.tar(["dup-%04d" % i for i in range(2000)] * 2)
        result = z.process(self.exe, dict(action="list", path=str(archive)), threading.Event(), None, None)
        self.assertEqual(2000, result["total"])
        self.assertEqual(["Duplicate members, keeping the first (2000): dup-0000, dup-0001, dup-0002, dup-0003, "
                          "dup-0004, dup-0005, dup-0006, dup-0007 (+1992 more)"], result["warnings"])


if __name__ == "__main__":
    unittest.main()
