import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tarfile
import unittest
import zipfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import sevenzip as z


class ScratchReaping(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)

    def test_a_scratch_folder_left_by_a_stopped_helper_is_reaped(self):
        stopped = subprocess.Popen(["true"])
        stopped.wait()
        gone = self.base / (".omafile-input-%d-deadbeef" % stopped.pid)
        (gone / "inner").mkdir(parents=True)
        (gone / "inner" / "held").write_text("left behind", encoding="utf-8")
        other = self.base / (".omafile-7z-%d-alive000" % os.getppid())
        other.mkdir()
        with z.scratch_dir(self.base, ".omafile-input-") as made:
            self.assertTrue(Path(made).is_dir())
            self.assertFalse(gone.exists())
            self.assertTrue(other.exists())
        self.assertFalse(Path(made).exists())
        self.assertTrue(other.exists())

    def test_a_scratch_folder_forgotten_by_this_helper_is_reaped(self):
        forgotten = self.base / (".omafile-7z-%d-olde1100" % os.getpid())
        forgotten.mkdir()
        moment = time.time() - 600
        os.utime(forgotten, (moment, moment))
        busy = self.base / (".omafile-7z-%d-fresh000" % os.getpid())
        busy.mkdir()
        with z.scratch_dir(self.base, ".omafile-input-") as made:
            self.assertIn(str(self.base), made)
            self.assertFalse(forgotten.exists())
            self.assertTrue(busy.exists())
        self.assertTrue(busy.exists())


@unittest.skipUnless(os.environ.get("SEVENZIP") or shutil.which("7z"), "7zip required")
class ArchiveWorkflow(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.archive = self.base / "sample.zip"
        self.exe = os.environ.get("SEVENZIP") or shutil.which("7z")
        self.choice = "overwrite"
        self.confirm = True
        self.prompts = []
        self.dest = self.base / "dest"
        self.dest.mkdir()

    def call(self, action, **fields):
        def deliver(paths, dest):
            for path in paths:
                shutil.move(str(path), dest)
            return {}
        def confirm(message):
            self.prompts.append(message)
            return self.confirm
        if action in ("add", "move") and "identity" not in fields:
            fields["identity"] = self.listed()
        return z.process(self.exe, dict(path=str(self.archive), action=action, **fields),
                         threading.Event(), lambda *_: self.choice, deliver, confirm)

    def listed(self):
        return z.process(self.exe, dict(path=str(self.archive), action="list"), threading.Event(), None, None)["identity"]

    def file(self, name, text):
        p = self.base / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return str(p)

    def test_workflow(self):
        self.file("examples/alpha.txt", "a")
        empty = self.base / "examples/empty"
        empty.mkdir()
        self.call("create", format="zip", sources=[str(empty.parent), self.file("-beta.txt", "b")], threads=2)
        original = self.archive.read_bytes()
        entries = self.call("list", folder="examples")["rows"]
        self.assertEqual(original, self.archive.read_bytes())
        self.assertFalse(list(self.dest.iterdir()))
        self.assertIn("examples/empty", [r["path"] for r in entries if r["folder"]])
        self.choice = "rename"
        self.call("add", sources=[self.file("else/alpha.txt", "different")], folder="examples")
        self.call("move", members=["examples/alpha.txt", "examples/alpha (2).txt"], folder="examples", dest=str(self.dest))
        self.assertEqual((self.dest / "alpha (2).txt").read_text(), "different")
        remaining = {r["path"] for r in self.call("list")["rows"]}
        self.assertEqual(remaining, {"examples", "-beta.txt"})
        self.assertEqual([r["path"] for r in self.call("list", folder="examples")["rows"]], ["examples/empty"])
        self.call("extract", dest=str(self.dest))
        self.assertEqual((self.dest / "-beta.txt").read_text(), "b")

    def test_declined_replacement_and_cancellation_keep_original(self):
        path = self.file("first.txt", "first")
        self.call("create", format="7z", sources=[path])
        before = self.archive.read_bytes()
        self.choice = "skip"
        self.call("add", sources=[path])
        self.assertEqual(before, self.archive.read_bytes())
        self.choice = "cancel"
        with self.assertRaises(z.ArchiveError):
            self.call("add", sources=[path])
        self.assertEqual(before, self.archive.read_bytes())

    def test_single_stream(self):
        self.archive = self.base / "sample.gz"
        self.call("create", format="gzip", sources=[self.file("single.txt", "one")])
        self.call("extract", dest=str(self.dest))
        self.assertEqual(next(self.dest.iterdir()).read_text(), "one")

    def test_cannot_add_parent_of_archive(self):
        self.call("create", format="zip", sources=[self.file("file.txt", "keep")])
        before = self.archive.read_bytes()
        with self.assertRaisesRegex(z.ArchiveError, "in itself"):
            self.call("add", sources=[str(self.base)])
        self.assertEqual(self.archive.read_bytes(), before)

    def test_progress_events_report_the_percentage(self):
        bulk = self.base / "bulk.bin"
        bulk.write_bytes(os.urandom(16 << 20))
        marks = []
        z.process(self.exe, dict(path=str(self.archive), action="create", format="7z", sources=[str(bulk)]),
                  threading.Event(), lambda *_: "overwrite", lambda paths, dest: {}, lambda message: True,
                  lambda percent, current: marks.append((percent, current)))
        values = [value for value, _ in marks]
        self.assertTrue(values, marks)
        self.assertTrue(all(0 <= value <= 100 for value in values), values)
        self.assertTrue(all(one <= two for one, two in zip(values, values[1:])), values)
        self.assertGreater(values[-1], 0, values)
        self.assertIn("bulk.bin", [name for _, name in marks], marks)

    def test_a_chosen_link_is_archived_as_its_target(self):
        os.symlink(self.file("real.txt", "target"), str(self.base / "alias.txt"))
        folder = self.base / "src"
        folder.mkdir()
        (folder / "note.txt").write_text("inside", encoding="utf-8")
        os.symlink(str(folder), str(self.base / "short"))
        self.call("create", format="zip",
                  sources=[str(self.base / "alias.txt"), str(self.base / "short")])
        self.call("extract", dest=str(self.dest))
        self.assertEqual((self.dest / "alias.txt").read_text(encoding="utf-8"), "target")
        self.assertEqual((self.dest / "short" / "note.txt").read_text(encoding="utf-8"), "inside")

    def test_a_file_name_with_a_backslash_is_archived(self):
        unit = "system-systemd\\x2dcryptsetup.slice"
        units = self.base / "units"
        units.mkdir()
        (units / unit).write_text("unit", encoding="utf-8")
        self.call("create", format="zip", sources=[str(units)])
        self.assertEqual([], self.prompts)
        rows = [r["path"] for r in self.call("list", folder="units")["rows"]]
        self.assertIn("units/" + unit, rows)
        self.call("extract", dest=str(self.dest))
        self.assertEqual((self.dest / "units" / unit).read_text(encoding="utf-8"), "unit")

    def test_a_file_name_that_cannot_be_a_member_is_skipped(self):
        deep = self.base / "deep"
        deep.mkdir()
        (deep / "plain.txt").write_text("plain", encoding="utf-8")
        odd = deep / "tab\there.txt"
        odd.write_text("odd", encoding="utf-8")
        with self.assertRaisesRegex(z.ArchiveError, "Cannot safely address"):
            self.call("create", format="zip", sources=[str(odd)])
        self.assertFalse(self.archive.exists())
        result = self.call("create", format="zip", sources=[str(deep)])
        self.assertEqual(1, result["skipped"])
        self.assertEqual(["Skipping name 7-Zip cannot address (1): deep/tab\\there.txt"], self.prompts)
        self.call("extract", dest=str(self.dest))
        self.assertEqual((self.dest / "deep" / "plain.txt").read_text(encoding="utf-8"), "plain")
        self.assertEqual(["plain.txt"], sorted(p.name for p in (self.dest / "deep").iterdir()))

    def test_a_question_mark_in_the_archive_name_is_not_a_wildcard(self):
        self.archive = self.base / "a?b.zip"
        with zipfile.ZipFile(self.archive, "w") as archive:
            archive.writestr("inside-q.txt", "q")
        with zipfile.ZipFile(self.base / "axb.zip", "w") as archive:
            archive.writestr("inside-x.txt", "x")
        result = self.call("list")
        self.assertEqual(["inside-q.txt"], [r["path"] for r in result["rows"]])
        self.assertNotIn("warnings", result)
        self.assertTrue(self.call("identify")["readable"])

    def test_a_star_in_the_destination_path_keeps_files_inside_it(self):
        self.call("create", format="zip", sources=[self.file("s.txt", "s")])
        parent = self.base / "st*r"
        self.dest = parent / "dest"
        self.dest.mkdir(parents=True)
        self.call("extract", dest=str(self.dest))
        self.assertEqual(["s.txt"], os.listdir(self.dest))
        self.assertEqual(["dest"], os.listdir(parent))
        self.assertEqual(["dest", "s.txt", "sample.zip", "st*r"], sorted(os.listdir(self.base)))

    def test_members_with_a_leading_or_trailing_space_extract_and_move(self):
        folder = self.base / "edges"
        folder.mkdir()
        for name in (" lead", "trail ", "plain"):
            (folder / name).write_text(name, encoding="utf-8")
        self.call("create", format="7z", sources=[str(folder / n) for n in (" lead", "trail ", "plain")])
        self.call("extract", members=[" lead"], dest=str(self.dest))
        self.assertEqual(" lead", (self.dest / " lead").read_text(encoding="utf-8"))
        moved = self.base / "moved"
        moved.mkdir()
        result = self.call("move", members=["trail "], dest=str(moved))
        self.assertNotIn("sourceRetained", result)
        self.assertEqual("trail ", (moved / "trail ").read_text(encoding="utf-8"))
        self.assertEqual({" lead", "plain"}, {r["path"] for r in self.call("list")["rows"]})
        self.assertEqual([], self.prompts)

    def test_a_name_with_a_line_break_is_refused_with_the_reason(self):
        odd = self.file("a\nb", "odd")
        with self.assertRaisesRegex(z.ArchiveError, "line break"):
            self.call("create", format="zip", sources=[odd])
        self.assertFalse(self.archive.exists())

    def test_links_and_special_files_inside_a_walked_folder_are_skipped(self):
        (self.base / "outside").mkdir()
        (self.base / "outside" / "key.txt").write_text("private", encoding="utf-8")
        proj = self.base / "proj"
        proj.mkdir()
        (proj / "own.txt").write_text("mine", encoding="utf-8")
        os.symlink("../outside", str(proj / "lnk"))
        os.mkfifo(str(proj / "pipe"))
        self.confirm = False
        with self.assertRaisesRegex(z.ArchiveError, "Cancelled"):
            self.call("create", format="zip", sources=[str(proj)])
        self.assertFalse(self.archive.exists())
        self.confirm = True
        self.prompts.clear()
        result = self.call("create", format="zip", sources=[str(proj)])
        self.assertEqual(2, result["skipped"])
        self.assertEqual(["Skipping link (1): proj/lnk", "Skipping special file (1): proj/pipe"], self.prompts)
        self.call("extract", dest=str(self.dest))
        self.assertEqual((self.dest / "proj" / "own.txt").read_text(encoding="utf-8"), "mine")
        self.assertFalse((self.dest / "proj" / "lnk").exists())

    def test_a_chosen_link_loop_stops_at_the_first_link_inside(self):
        proj = self.base / "box" / "proj"
        proj.mkdir(parents=True)
        (proj / "own.txt").write_text("mine", encoding="utf-8")
        os.symlink("..", str(proj / "up"))
        result = self.call("create", format="zip", sources=[str(proj / "up")])
        self.assertEqual(1, result["skipped"])
        self.call("extract", dest=str(self.dest))
        self.assertEqual((self.dest / "up" / "proj" / "own.txt").read_text(encoding="utf-8"), "mine")
        self.assertFalse((self.dest / "up" / "proj" / "up").exists())

    @unittest.skipUnless(sys.platform.startswith("linux"), "Omafile helper requires Linux")
    def test_helper_folder_resolver_and_partial_move(self):
        handler = runpy.run_path(str(Path(z.__file__).with_name("omafile-helper")))["op_sevenzip"]
        api = handler.__globals__
        events = []

        def receive(msg):
            events.append(msg)
            if msg["t"] == "conflict":
                api["op_resolve"](dict(id=msg["id"], seq=msg["seq"],
                                       action="merge" if msg["folders"] else "skip", applyAll=True))

        def request(action, **fields):
            if action in ("add", "move"):
                fields["identity"] = self.listed()
            events.clear()
            handler(dict(id=1, path=str(self.archive), action=action, **fields), threading.Event())
            self.assertEqual([e["t"] for e in events if e["t"] in ("done", "error")], ["done"], events)

        self.file("one/group/a", "original")
        self.file("two/group/a", "replacement")
        self.file("two/group/b", "added")
        with patch.dict(api, {"sevenzip_program": lambda: self.exe, "emit": receive}):
            request("create", format="zip", sources=[str(self.base/"one/group")])
            request("add", sources=[str(self.base/"two/group")])
            self.assertEqual([e["folders"] for e in events if e["t"] == "conflict"], [True, False])
            self.file("dest/a", "existing")
            request("move", folder="group", members=["group/a", "group/b"], dest=str(self.dest))
            self.assertEqual((self.dest/"a").read_text(), "existing")
            self.assertEqual((self.dest/"b").read_text(), "added")
            with zipfile.ZipFile(self.archive) as archive:
                self.assertEqual(archive.read("group/a"), b"original")
                self.assertNotIn("group/b", archive.namelist())

    def test_cancelling_a_move_after_delivery_reports_what_happened(self):
        self.call("create", format="zip", sources=[self.file("keep.txt", "k"), self.file("go.txt", "g")])
        before = self.archive.read_bytes()
        event = threading.Event()
        def deliver(paths, dest):
            for path in paths:
                shutil.move(str(path), dest)
            event.set()
            return {}
        result = z.process(self.exe, dict(path=str(self.archive), action="move", members=["go.txt"], dest=str(self.dest),
                                          identity=self.listed()), event, None, deliver, lambda message: True)
        self.assertTrue(result["sourceRetained"])
        self.assertEqual(["Archive left unchanged: Cancelled"], result["warnings"])
        self.assertEqual("g", (self.dest / "go.txt").read_text())
        self.assertEqual(before, self.archive.read_bytes())
        self.assertFalse(list(self.base.glob(".omafile-*")))
        self.assertFalse(list(self.dest.glob(".omafile-*")))

    @unittest.skipUnless(sys.platform.startswith("linux"), "Omafile helper requires Linux")
    def test_the_helper_reports_a_change_made_before_the_cancel(self):
        handler = runpy.run_path(str(Path(z.__file__).with_name("omafile-helper")))["op_sevenzip"]
        api = handler.__globals__
        events = []
        event = threading.Event()
        self.call("create", format="zip", sources=[self.file("first.txt", "1")])
        original = z.edit
        def edit_then_cancel(*args):
            original(*args)
            event.set()
        request = dict(id=1, path=str(self.archive), action="add", sources=[self.file("second.txt", "2")], identity=self.listed())
        with patch.dict(api, {"sevenzip_program": lambda: self.exe, "emit": events.append}), patch.object(z, "edit", edit_then_cancel):
            handler(request, event)
        self.assertEqual(["done"], [e["t"] for e in events if e["t"] in ("done", "error")], events)
        with zipfile.ZipFile(self.archive) as archive:
            self.assertEqual(["first.txt", "second.txt"], sorted(archive.namelist()))

    @unittest.skipUnless(sys.platform.startswith("linux"), "Omafile helper requires Linux")
    def test_copying_a_search_result_delivers_only_that_item(self):
        handler = runpy.run_path(str(Path(z.__file__).with_name("omafile-helper")))["op_sevenzip"]
        api = handler.__globals__
        events = []
        def receive(msg):
            events.append(msg)
            if msg["t"] == "conflict":
                api["op_resolve"](dict(id=msg["id"], seq=msg["seq"], action="overwrite", applyAll=False))
        with zipfile.ZipFile(self.archive, "w") as archive:
            archive.writestr("a/b/c.txt", "wanted\n")
            archive.writestr("a/b/other.txt", "not selected\n")
            archive.writestr("a/d/e.txt", "in a chosen folder\n")
        (self.dest / "b").mkdir()
        (self.dest / "b" / "my-thesis.docx").write_text("years of work\n")
        with patch.dict(api, {"sevenzip_program": lambda: self.exe, "emit": receive}):
            handler(dict(id=1, path=str(self.archive), action="list", folder="a", query="c.txt"), threading.Event())
            self.assertEqual(["a/b/c.txt"], [r["path"] for r in events[-1]["rows"]])
            events.clear()
            handler(dict(id=2, path=str(self.archive), action="extract", folder="a", dest=str(self.dest),
                         members=["a/b/c.txt", "a/d", "a/d/e.txt"]), threading.Event())
        self.assertEqual(["done"], [e["t"] for e in events if e["t"] in ("done", "error")], events)
        self.assertEqual([], [e for e in events if e["t"] == "conflict"])
        self.assertEqual("wanted\n", (self.dest / "c.txt").read_text())
        self.assertEqual("in a chosen folder\n", (self.dest / "d" / "e.txt").read_text())
        self.assertEqual(["my-thesis.docx"], os.listdir(self.dest / "b"))
        self.assertEqual(["b", "c.txt", "d"], sorted(os.listdir(self.dest)))

    def test_a_zip_password_uses_aes_unless_zipcrypto_is_asked_for(self):
        source = self.file("secret.txt", "secret")
        def methods():
            listed = subprocess.run([self.exe, "l", "-slt", str(self.archive)], stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True).stdout
            return [line.split()[2] for line in listed.splitlines() if line.startswith("Method = ")]
        self.call("create", format="zip", sources=[source], password="test-only")
        self.assertEqual(["AES-256"], methods())
        self.archive = self.base / "legacy.zip"
        self.call("create", format="zip", sources=[source], password="test-only", aes=False)
        self.assertEqual(["ZipCrypto"], methods())

    def test_changing_an_archive_keeps_its_permissions(self):
        self.call("create", format="zip", sources=[self.file("keep.txt", "k")])
        self.archive.chmod(0o600)
        self.call("add", sources=[self.file("more.txt", "m")])
        self.assertEqual(0o600, self.archive.stat().st_mode & 0o7777)
        self.archive.chmod(0o640)
        self.call("move", members=["more.txt"], dest=str(self.dest))
        self.assertEqual(0o640, self.archive.stat().st_mode & 0o7777)
        self.assertEqual({"keep.txt"}, {r["path"] for r in self.call("list")["rows"]})

    def test_move_and_add_refuse_an_archive_that_changed_since_it_was_listed(self):
        self.call("create", format="zip", sources=[self.file("keep.txt", "k"), self.file("go.txt", "g")])
        stale = self.call("list")["identity"]
        info = self.archive.stat()
        self.assertEqual(dict(dev=str(info.st_dev), ino=str(info.st_ino), size=str(info.st_size),
                              mtimeNs=str(info.st_mtime_ns)), stale)
        other = self.base / "other.zip"
        with zipfile.ZipFile(other, "w") as archive:
            archive.writestr("keep.txt", "replaced")
            archive.writestr("go.txt", "replaced")
        os.replace(other, self.archive)
        before = self.archive.read_bytes()
        with self.assertRaisesRegex(z.ArchiveStale, "changed since it was listed"):
            self.call("move", members=["go.txt"], dest=str(self.dest), identity=stale)
        with self.assertRaisesRegex(z.ArchiveStale, "changed since it was listed"):
            self.call("add", sources=[self.file("new.txt", "n")], identity=stale)
        with self.assertRaisesRegex(z.ArchiveStale, "List the archive"):
            self.call("move", members=["go.txt"], dest=str(self.dest), identity=None)
        self.assertEqual(before, self.archive.read_bytes())
        self.assertEqual([], os.listdir(self.dest))
        self.call("move", members=["go.txt"], dest=str(self.dest))
        self.assertEqual("replaced", (self.dest / "go.txt").read_text())

    @unittest.skipUnless(sys.platform.startswith("linux"), "Omafile helper requires Linux")
    def test_the_helper_answers_estale_for_a_changed_archive(self):
        handler = runpy.run_path(str(Path(z.__file__).with_name("omafile-helper")))["op_sevenzip"]
        api = handler.__globals__
        events = []
        self.call("create", format="zip", sources=[self.file("keep.txt", "k")])
        stale = dict(self.listed(), size="1")
        with patch.dict(api, {"sevenzip_program": lambda: self.exe, "emit": events.append}):
            handler(dict(id=1, path=str(self.archive), action="add", sources=[self.file("more.txt", "m")],
                         identity=stale), threading.Event())
        self.assertEqual(["ESTALE"], [e["code"] for e in events if e["t"] == "error"], events)

    def test_tar_dot_prefix(self):
        self.archive = self.base / "bundle.tar"
        with tarfile.open(self.archive, "w") as archive:
            archive.add(self.file("example.txt","nested"), arcname="./notes/example.txt")
        self.call("extract", folder="notes", members=["notes/example.txt"], dest=str(self.dest))
        self.assertEqual((self.dest/"example.txt").read_text(), "nested")

    def test_extract_current_folder_and_move_only_delivered_members(self):
        self.archive = self.base / "tree.zip"
        self.file("group/keep.txt","untouched")
        self.file("group/send.txt","send")
        self.call("create", format="zip", sources=[str(self.base/"group"),self.file("outside.txt","other")])
        self.call("extract", folder="group", dest=str(self.dest))
        self.assertEqual({p.name for p in self.dest.iterdir()}, {"keep.txt","send.txt"})
        (self.dest/"send.txt").unlink()
        def skip_existing(paths,dest):
            for path in paths:
                if not (dest/path.name).exists():
                    shutil.move(str(path), dest)
            return {"skipped":1}
        z.process(self.exe, dict(action="move", path=str(self.archive), folder="group", dest=str(self.dest),
                               members=["group/keep.txt","group/send.txt"], identity=self.listed()), threading.Event(), None, skip_existing)
        self.assertEqual({r["path"] for r in self.call("list")["rows"]}, {"group","outside.txt"})
        self.assertEqual([r["path"] for r in self.call("list", folder="group")["rows"]], ["group/keep.txt"])

    def test_header_detection_and_encrypted_copy(self):
        self.archive = self.base / "extensionless"
        self.call("create", format="7z", sources=[self.file("protected.txt","important")],
                  password="test-only", hideNames=True, solid="on", dictionary="1m")
        self.assertTrue(self.call("identify")["readable"])
        self.assertTrue(self.call("list", password="test-only")["protected"])
        self.call("extract", password="test-only", dest=str(self.dest))
        self.assertEqual((self.dest / "protected.txt").read_text(), "important")
        self.archive = Path(self.file("ordinary.zip","plain text, not an archive"))
        self.assertFalse(self.call("identify")["readable"])

    def test_pages_search_and_cache_invalidation(self):
        with zipfile.ZipFile(self.archive, "w") as archive:
            for i in range(z.PAGE_SIZE+5):
                archive.writestr("nested/file-%03d" % i, b"")
        with patch.object(z, "listing", wraps=z.listing) as scan:
            first = self.call("list", query="FILE")
            second = self.call("list", folder="nested", page=1)
            self.assertEqual(scan.call_count, 1)
            self.assertEqual(first["pages"], 2)
            self.assertEqual(len(first["rows"]), z.PAGE_SIZE)
            self.assertEqual(len(second["rows"]), 5)
            self.assertNotIn(second["rows"][0]["path"], [r["path"] for r in first["rows"]])
            with zipfile.ZipFile(self.archive, "a") as archive:
                archive.writestr("more.txt", b"")
            self.assertEqual(self.call("list", query="more")["total"], 1)
            self.assertEqual(scan.call_count, 2)
            z.release(str(self.archive))
            self.call("list")
            self.assertEqual(scan.call_count, 3)
