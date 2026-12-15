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
        runtime = tempfile.TemporaryDirectory()
        self.addCleanup(runtime.cleanup)
        self.runtime = Path(runtime.name)
        environ = patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime.name})
        environ.start()
        self.addCleanup(environ.stop)

    def request(self, action, **fields):
        def deliver(paths, dest):
            for path in paths:
                shutil.move(str(path), dest)
            return {}
        def confirm(message):
            self.notices.append(message)
            return self.answer
        if action == "move" and "identity" not in fields:
            fields["identity"] = self.listed(fields.get("nested", ""))
        return z.process(self.exe, dict(action=action, path=str(self.archive), dest=str(self.dest), **fields),
                         threading.Event(), None, deliver, confirm)

    def listed(self, nested=""):
        return z.process(self.exe, dict(action="list", path=str(self.archive), nested=nested),
                         threading.Event(), None, None)["identity"]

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

    def test_omafile_pax_tar_layer_choice_and_nested_copy(self):
        tar = shutil.which("bsdtar") or shutil.which("tar")
        if not tar or b"bsdtar" not in subprocess.check_output([tar, "--version"]):
            self.skipTest("libarchive bsdtar required")
        root = self.base / "mm-tools-expansion"
        deep = root / ".git" / "refs" / "heads"
        deep.mkdir(parents=True)
        (deep / "main").write_bytes(b"revision")
        (deep / "empty").mkdir()
        with self.archive.open("wb") as out:
            subprocess.run([tar, "-c", "--format", "paxr", "-z", "-f", "-", "--null", "-T", "-"],
                           cwd=self.base, input=os.fsencode(root.name) + b"\0", stdout=out, check=True)
        raw_tar = gzip.decompress(self.archive.read_bytes())
        with self.archive.open("ab") as out:
            out.write(b"surplus" * 100)
        self.request("extract", tarMode="file")
        self.assertEqual((self.dest / "bundle.tar").read_bytes(), raw_tar)
        self.assertEqual(len(list(self.dest.iterdir())), 1)
        result = self.request("extract", tarMode="contents")
        self.assertFalse(result.get("nothingExtracted"))
        self.assertEqual((self.dest / deep.relative_to(self.base) / "main").read_bytes(), b"revision")
        self.assertTrue(any("after the end" in w for w in self.notices))
        self.assertFalse(any("Skipping" in w for w in self.notices), self.notices)
        token = self.request("openInside", member="bundle.tar")["nested"]
        try:
            with patch.object(z, "listing", wraps=z.listing) as read:
                self.request("list", nested=token, folder="mm-tools-expansion/.git/refs")
                self.request("extract", nested=token, members=["mm-tools-expansion/.git/refs/heads"], folder="mm-tools-expansion/.git/refs")
                self.assertEqual(read.call_count, 1)
            self.assertEqual((self.dest / "heads/main").read_bytes(), b"revision")
            self.assertTrue((self.dest / "heads/empty").is_dir())
        finally:
            self.request("closeInside", nested=token)
        self.assertFalse(list(self.base.glob(".omafile-*")))

    def test_zero_numbered_devices_and_fifo_remain_excluded(self):
        self.archive = self.base / "devices.tar"
        with tarfile.open(self.archive, "w") as tar:
            tar.addfile(tarfile.TarInfo("normal"))
            for name, kind in (("char", tarfile.CHRTYPE), ("block", tarfile.BLKTYPE), ("pipe", tarfile.FIFOTYPE)):
                item = tarfile.TarInfo(name)
                item.type = kind
                tar.addfile(item)
        self.request("extract")
        self.assertEqual([p.name for p in self.dest.iterdir()], ["normal"])
        for reason in ("character device", "block device", "FIFO"):
            self.assertIn(reason, "\n".join(self.notices))

    def test_create_streams_with_and_without_tar(self):
        codecs = self.request("probe")
        stack = self.base / "folder"
        stack.mkdir()
        note = stack / "manual.txt"
        note.write_bytes(b"original text\n")
        for kind, suffix, decompress in (("gzip", "gz", gzip.decompress), ("xz", "xz", lzma.decompress), ("bzip2", "bz2", bz2.decompress)):
            with self.subTest(kind=kind):
                self.assertIn(kind, codecs["streams"])
                self.assertEqual(codecs["formats"][kind], suffix)
                self.archive = self.base / ("manual.txt." + suffix)
                self.request("create", sources=[str(note)], format=kind, threads=2)
                self.assertEqual(decompress(self.archive.read_bytes()), note.read_bytes())
                self.archive = self.base / ("backup.tar." + suffix)
                self.request("create", sources=[str(stack)], format="tar", compression=kind, level=3, threads=2)
                raw = decompress(self.archive.read_bytes())
                with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
                    self.assertEqual(tar.extractfile("folder/manual.txt").read(), note.read_bytes())
                self.request("extract", tarMode="file")
                self.assertEqual((self.dest / "backup.tar").read_bytes(), raw)
                (self.dest / "backup.tar").unlink()
        self.archive = self.base / "invalid.gz"
        with self.assertRaisesRegex(z.ArchiveError, "one file"):
            self.request("create", sources=[str(stack)], format="gzip")
        with self.assertRaisesRegex(z.ArchiveError, "TAR compression"):
            self.request("create", sources=[str(note)], format="tar", compression="zip")
        self.assertFalse(self.archive.exists())
        self.assertFalse(list(self.base.glob(".omafile-*")))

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
            self.assertFalse(any(self.base.glob(".omafile-*")))
            private = self.runtime / "omafile-archives"
            self.assertEqual(0o700, private.stat().st_mode & 0o777)
            self.assertEqual(1, len(list(private.glob(".omafile-inside-*"))))
            self.assertTrue(self.request("move", nested=inside, members=["tree/one"], folder="tree")["rewritten"])
            self.assertEqual((self.dest / "one").read_bytes(), b"one")
            with tarfile.open(self.archive, "r:gz") as tar:
                self.assertEqual(tar.getnames(), ["tree/two"])
                self.assertEqual(tar.extractfile("tree/two").read(), b"two")
        finally:
            self.request("closeInside", nested=inside)
        self.assertFalse(list(self.base.glob(".omafile-*")))
        self.assertFalse(list(private.iterdir()))

    def test_cancelling_a_nested_move_after_delivery_reports_what_happened(self):
        self.bundle()
        before = self.archive.read_bytes()
        inside = self.request("openInside", member="bundle.tar")["nested"]
        event = threading.Event()
        def deliver(paths, dest):
            for path in paths:
                shutil.move(str(path), dest)
            event.set()
            return {}
        try:
            result = z.process(self.exe, dict(action="move", path=str(self.archive), dest=str(self.dest), nested=inside,
                                              members=["tree/one"], folder="tree", identity=self.listed(inside)),
                               event, None, deliver, lambda m: True)
        finally:
            self.request("closeInside", nested=inside)
        self.assertTrue(result["sourceRetained"])
        self.assertEqual(["Archive left unchanged: Cancelled"], result["warnings"])
        self.assertEqual((self.dest / "one").read_bytes(), b"one")
        self.assertEqual(self.archive.read_bytes(), before)
        self.assertFalse(list(self.base.glob(".omafile-*")))

    def test_a_nested_move_needs_the_identity_of_the_archive_it_listed(self):
        self.bundle()
        before = self.archive.read_bytes()
        inside = self.request("openInside", member="bundle.tar")["nested"]
        try:
            listed = self.listed(inside)
            info = self.archive.stat()
            self.assertEqual(str(info.st_ino), listed["ino"])
            self.assertEqual(str(info.st_mtime_ns), listed["mtimeNs"])
            with self.assertRaisesRegex(z.ArchiveStale, "changed since it was listed"):
                self.request("move", nested=inside, members=["tree/one"], folder="tree", identity=dict(listed, ino="1"))
        finally:
            self.request("closeInside", nested=inside)
        self.assertEqual(self.archive.read_bytes(), before)
        self.assertEqual([], os.listdir(self.dest))

    def test_open_inside_refuses_a_shared_runtime_folder(self):
        self.bundle()
        self.runtime.chmod(0o755)
        with self.assertRaisesRegex(z.ArchiveError, "private runtime folder"):
            self.request("openInside", member="bundle.tar")
        self.assertFalse(any(self.base.glob(".omafile-*")))
        self.assertFalse((self.runtime / "omafile-archives").exists())

    def test_open_inside_refuses_a_member_larger_than_the_runtime_folder_can_take(self):
        self.bundle()
        with patch.object(z, "staging_budget", return_value=1000):
            with self.assertRaisesRegex(z.ArchiveError, "Too large to open inside"):
                self.request("openInside", member="bundle.tar")
        private = self.runtime / "omafile-archives"
        self.assertEqual([], list(private.iterdir()))

    def test_unpacking_a_member_stops_at_the_budget_and_leaves_nothing(self):
        self.archive = self.base / "flood.tar.gz"
        self.archive.write_bytes(gzip.compress(b"\0" * (4 << 20)))
        _, rows, *_ = z.read_index(self.exe, self.archive, threading.Event(), "", True, None, None)
        rows["flood.tar"]["size"] = None
        target = self.base / "stage" / "flood.tar"
        with self.assertRaisesRegex(z.ArchiveError, "Too large to open inside"):
            z.unpack_one(self.exe, self.archive, rows, "flood.tar", target, threading.Event(), "-mmt=on", "", 1 << 20)
        self.assertEqual([], os.listdir(self.base / "stage"))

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
                result = self.request("move", nested=inside, members=["tree/one"], folder="tree")
            self.assertTrue(result["sourceRetained"])
            self.assertEqual(["Archive left unchanged: disk full"], result["warnings"])
            self.assertNotIn("rewritten", result)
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
