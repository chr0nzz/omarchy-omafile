import gzip
import io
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import sevenzip as z


@unittest.skipUnless(os.environ.get("SEVENZIP") or shutil.which("7z"), "7zip required")
class ArchiveLayers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.archive = self.base / "bundle.tar.gz"
        self.dest = self.base / "out"
        self.dest.mkdir()
        self.exe = os.environ.get("SEVENZIP") or shutil.which("7z")
        self.notices = []
        self.answer = True

    def request(self, action, **fields):
        def deliver(paths, dest):
            for path in paths:
                shutil.move(str(path), dest)
            return {}
        def confirm(message):
            self.notices.append(message)
            return self.answer
        return z.process(self.exe, dict(action=action, path=str(self.archive), dest=str(self.dest), **fields),
                         threading.Event(), None, deliver, confirm)

    def bundle(self, link=False):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            for name in ("tree/one", "tree/two"):
                item = tarfile.TarInfo(name)
                item.size = 3
                tar.addfile(item, io.BytesIO(name[-3:].encode()))
            if link:
                item = tarfile.TarInfo("tree/alias")
                item.type = tarfile.SYMTYPE
                item.linkname = "one"
                tar.addfile(item)
        self.archive.write_bytes(gzip.compress(buf.getvalue()))

    def test_native_trailing_payload_diagnostic_and_cancel(self):
        self.bundle(link=True)
        self.archive.write_bytes(self.archive.read_bytes() + b"trailing data" * 50)
        before = self.archive.read_bytes()
        self.answer = False
        with self.assertRaisesRegex(z.ArchiveError, "Cancelled"):
            self.request("extract")
        self.assertFalse(list(self.dest.iterdir()))
        self.answer = True
        result = self.request("extract")
        self.assertTrue(any("after the end" in w for w in result["warnings"]))
        self.assertTrue(any("tree/alias" in w for w in result["warnings"]))
        self.assertEqual((self.dest / "tree/one").read_bytes(), b"one")
        self.assertEqual((self.dest / "tree/two").read_bytes(), b"two")
        self.assertFalse((self.dest / "tree/alias").exists())
        self.assertEqual(self.archive.read_bytes(), before)
        self.assertFalse(list(self.dest.glob(".omafile-*")))

    def test_nested_move_preserves_remaining_tar(self):
        self.bundle()
        before = self.archive.read_bytes()
        opened = self.request("openInside", member="bundle.tar")
        self.assertTrue(opened["writable"])
        inside = opened["nested"]
        try:
            result = self.request("list", nested=inside, folder="tree")
            self.assertIn("tree/one", [row["path"] for row in result["rows"]])
            self.assertEqual(self.archive.read_bytes(), before)
            self.assertTrue(any(self.base.glob(".omafile-inside-*")))
            self.assertTrue(self.request("move", nested=inside, members=["tree/one"], folder="tree")["rewritten"])
            self.assertEqual((self.dest / "one").read_bytes(), b"one")
            with tarfile.open(self.archive, "r:gz") as tar:
                self.assertEqual(tar.getnames(), ["tree/two"])
                self.assertEqual(tar.extractfile("tree/two").read(), b"two")
        finally:
            self.request("closeInside", nested=inside)
        self.assertFalse(list(self.base.glob(".omafile-*")))

    def test_zip_of_7z_browser_copy_and_move(self):
        item = self.base / "song"
        other = self.base / "art"
        item.write_bytes(b"music")
        other.write_bytes(b"cover")
        inner = self.base / "inner.7z"
        subprocess.run([self.exe, "a", str(inner), item.name, other.name], cwd=self.base, check=True, stdout=subprocess.DEVNULL)
        self.archive = self.base / "outer.7z.zip"
        with zipfile.ZipFile(self.archive, "w") as outer:
            outer.write(inner, "dir/inner.7z")
            outer.writestr("cover", b"untouched")
        before = self.archive.read_bytes()
        inside = self.request("openInside", member="dir/inner.7z")["nested"]
        try:
            self.request("extract", nested=inside, members=["art"])
            self.assertEqual((self.dest / "art").read_bytes(), b"cover")
            self.assertEqual(self.archive.read_bytes(), before)
            self.request("move", nested=inside, members=["song"])
        finally:
            self.request("closeInside", nested=inside)
        self.assertEqual((self.dest / "song").read_bytes(), b"music")
        with zipfile.ZipFile(self.archive) as outer:
            self.assertEqual(outer.read("cover"), b"untouched")
        new = self.request("openInside", member="dir/inner.7z")["nested"]
        try:
            self.assertEqual([row["path"] for row in self.request("list", nested=new)["rows"]], ["art"])
        finally:
            self.request("closeInside", nested=new)
        self.assertFalse(list(self.base.glob(".omafile-*")))

    def test_ambiguous_move_keeps_source_and_recovers_first(self):
        import warnings
        self.archive = self.base / "duplicate.zip"
        with warnings.catch_warnings(), zipfile.ZipFile(self.archive, "w") as outer:
            warnings.simplefilter("ignore", UserWarning)
            outer.writestr("item", b"first")
            outer.writestr("item", b"second")
        before = self.archive.read_bytes()
        result = self.request("move", members=["item"])
        self.assertTrue(result["sourceRetained"])
        self.assertEqual((self.dest / "item").read_bytes(), b"first")
        self.assertEqual(self.archive.read_bytes(), before)

    def test_case_variants_respect_destination_filesystem(self):
        self.archive = self.base / "case.zip"
        with zipfile.ZipFile(self.archive, "w") as outer:
            outer.writestr("Folder/item", b"upper")
            outer.writestr("folder/item", b"lower")
        self.request("extract")
        found = {p.parent.name: p.read_bytes() for p in self.dest.glob("*/item")}
        if len(found) == 1:
            self.assertTrue(any("conflicting spelling" in w for w in self.notices))
        else:
            self.assertEqual(found, {"Folder": b"upper", "folder": b"lower"})

    def test_failed_repack_preserves_source(self):
        from unittest.mock import patch
        self.bundle()
        before = self.archive.read_bytes()
        inside = self.request("openInside", member="bundle.tar")["nested"]
        try:
            with patch("sevenzip_layers.replace_layer", side_effect=OSError("disk full")):
                with self.assertRaisesRegex(z.ArchiveError, "original archive not replaced"):
                    self.request("move", nested=inside, members=["tree/one"], folder="tree")
            self.assertEqual((self.dest / "one").read_bytes(), b"one")
            self.assertEqual(self.archive.read_bytes(), before)
        finally:
            self.request("closeInside", nested=inside)
        self.assertFalse(list(self.base.glob(".omafile-*")))

    def test_truncated_zip_recovers_the_intact_entry(self):
        self.archive = self.base / "cut.zip"
        with zipfile.ZipFile(self.archive, "w") as outer:
            outer.writestr("one", b"first")
            outer.writestr("two", b"second" * 80)
        self.archive.write_bytes(self.archive.read_bytes()[:-300])
        result = self.request("extract")
        self.assertTrue(any("Unexpected end" in w for w in result["warnings"]))
        self.assertEqual((self.dest / "one").read_bytes(), b"first")
        self.assertFalse((self.dest / "two").exists())

    def test_three_levels_move_and_close_parent_before_child(self):
        self.bundle()
        tar_gz = self.archive
        self.archive = self.base / "wrapper.zip"
        with zipfile.ZipFile(self.archive, "w") as out:
            out.write(tar_gz, "bundle.tar.gz")
            out.writestr("other", "untouched")
        parent = self.request("openInside", member="bundle.tar.gz")["nested"]
        child = self.request("openInside", nested=parent, member="bundle.tar")["nested"]
        self.request("closeInside", nested=parent)
        try:
            self.assertTrue(self.request("move", nested=child, folder="tree", members=["tree/one"])["rewritten"])
        finally:
            self.request("closeInside", nested=child)
        with zipfile.ZipFile(self.archive) as outer:
            self.assertEqual(outer.read("other"), b"untouched")
            with tarfile.open(fileobj=io.BytesIO(outer.read("bundle.tar.gz")), mode="r:gz") as tar:
                self.assertEqual(tar.getnames(), ["tree/two"])
        self.assertFalse(list(self.base.glob(".omafile-*")))

    def test_bad_crc_skips_only_damaged_file(self):
        self.archive = self.base / "crc.zip"
        with zipfile.ZipFile(self.archive, "w") as outer:
            outer.writestr("good", b"keep this")
            outer.writestr("bad", b"corrupt me")
        self.archive.write_bytes(self.archive.read_bytes().replace(b"corrupt me", b"damaged me", 1))
        self.request("extract")
        self.assertTrue(any("CRC" in w for w in self.notices))
        self.assertEqual((self.dest / "good").read_bytes(), b"keep this")
        self.assertFalse((self.dest / "bad").exists())
