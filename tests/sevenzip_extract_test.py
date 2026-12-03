import bz2
import gzip
import io
import lzma
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import sevenzip


@unittest.skipUnless(os.environ.get("SEVENZIP") or shutil.which("7z"), "7zip required")
class NativeExtraction(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.dest = self.base / "out"
        self.dest.mkdir()
        self.exe = os.environ.get("SEVENZIP") or shutil.which("7z")

    def extract(self, archive, **options):
        def deliver(items, dest):
            for item in items:
                shutil.move(str(item), str(dest / item.name))
            return {}
        with patch.object(sevenzip, "run", wraps=sevenzip.run) as calls:
            sevenzip.process(self.exe, dict(path=str(archive), action="extract", dest=str(self.dest), **options),
                             threading.Event(), None, deliver)
        return [c.args[1] for c in calls.call_args_list if c.args[1][0] == "x"]

    def test_compressed_tar_and_single_streams(self):
        for suffix, compress in (("tgz", gzip.compress), ("tar.gz", gzip.compress),
                                 ("tar.bz2", bz2.compress), ("tar.xz", lzma.compress)):
            with self.subTest(suffix=suffix):
                buf = io.BytesIO()
                with tarfile.open(fileobj=buf, mode="w") as tar:
                    item = tarfile.TarInfo("./notes/file-" + suffix)
                    item.size = 5
                    tar.addfile(item, io.BytesIO(b"hello"))
                archive = self.base / ("bundle." + suffix)
                archive.write_bytes(compress(buf.getvalue()))
                self.dest = self.base / ("out-" + suffix)
                self.dest.mkdir()
                cmds = self.extract(archive, threads=16)
                self.assertEqual(len(cmds), 2)
                self.assertTrue(all("-mmt=16" in c and "-so" not in c for c in cmds))
                self.assertEqual((self.dest / "notes" / ("file-" + suffix)).read_bytes(), b"hello")
                self.assertEqual([p.name for p in self.dest.iterdir()], ["notes"])
        plain = self.base / "report.gz"
        plain.write_bytes(gzip.compress(b"ordinary data"))
        cmds = self.extract(plain)
        self.assertEqual(len(cmds), 1)
        self.assertIn("-mmt=on", cmds[0])
        self.assertEqual((self.dest / "report").read_bytes(), b"ordinary data")

    def test_solid_archive_decodes_once(self):
        inputs = self.base / "inputs"
        inputs.mkdir()
        for i in range(80):
            (inputs / ("f-%03d" % i)).write_bytes(bytes([i]) * 512)
        archive = self.base / "many.7z"
        subprocess.run([self.exe, "a", "-t7z", "-ms=on", str(archive), "."], cwd=inputs,
                       stdout=subprocess.DEVNULL, check=True)
        cmds = self.extract(archive)
        self.assertEqual(len(cmds), 1)
        self.assertNotIn("-so", cmds[0])
        self.assertEqual({p.name: p.read_bytes() for p in inputs.iterdir()},
                         {p.name: p.read_bytes() for p in self.dest.iterdir()})

    def test_concatenated_gzip_uses_native_size_and_checksums(self):
        archive = self.base / "logs.gz"
        archive.write_bytes(gzip.compress(b"first") + gzip.compress(b"second"))
        self.extract(archive)
        self.assertEqual((self.dest / "logs").read_bytes(), b"firstsecond")

    def test_failed_or_cancelled_extraction_never_publishes(self):
        archive = self.base / "sample.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("item", b"ok")
        with self.assertRaisesRegex(sevenzip.ArchiveError, "thread"):
            self.extract(archive, threads=-1)
        cancelled = threading.Event()
        cancelled.set()
        with self.assertRaisesRegex(sevenzip.ArchiveError, "Cancelled"):
            sevenzip.process(self.exe, dict(path=str(archive), action="extract", dest=str(self.dest)),
                             cancelled, None, self.fail)
        archive = self.base / "bad.tar.gz"
        archive.write_bytes(gzip.compress(b"not a tar"))
        with self.assertRaises(sevenzip.ArchiveError):
            self.extract(archive)
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_link_in_compressed_tar_is_rejected_before_delivery(self):
        archive = self.base / "links.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            item = tarfile.TarInfo("alias")
            item.type = tarfile.SYMTYPE
            item.linkname = "notes"
            tar.addfile(item)
        with self.assertRaisesRegex(sevenzip.ArchiveError, "symbolic link"):
            self.extract(archive)
        self.assertEqual(list(self.dest.iterdir()), [])
