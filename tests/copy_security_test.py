import errno
import importlib.machinery
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

HELPER_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin", "omafile-helper")

NAMESPACE_PRELUDE = r'''
import importlib.machinery, importlib.util, json, os, subprocess, sys, threading
for point in json.loads(sys.argv[2]):
    subprocess.run(["mount", "-t", "tmpfs", "tmpfs", point], check=True)
spec = importlib.util.spec_from_loader("omafile_helper_ns", importlib.machinery.SourceFileLoader("omafile_helper_ns", sys.argv[1]))
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)
out = []
helper.emit = out.append
'''


def run_with_drives(test, mounts, body, *args):
    if shutil.which("unshare") is None or shutil.which("mount") is None:
        test.skipTest("needs unshare and mount to make a second drive")
    if subprocess.run(["unshare", "-Urm", "true"], capture_output=True).returncode != 0:
        test.skipTest("user namespaces are not available here")
    proc = subprocess.run(["unshare", "-Urm", sys.executable, "-I", "-c", NAMESPACE_PRELUDE + body, HELPER_PATH,
                           json.dumps(mounts)] + list(args), capture_output=True, text=True, timeout=60)
    test.assertEqual(proc.returncode, 0, proc.stderr)
    return json.loads(proc.stdout.strip().splitlines()[-1])


def load_helper():
    spec = importlib.util.spec_from_loader(
        "omafile_helper_copy_security", importlib.machinery.SourceFileLoader("omafile_helper_copy_security", HELPER_PATH))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CopyFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.helper = load_helper()
        self.out = []
        self.helper.emit = self.out.append
        os.makedirs(self.path("shared"))
        os.makedirs(self.path("dest"))
        os.makedirs(self.path("private"))
        with open(self.path("private", "secret.txt"), "w") as f:
            f.write("secret")
        with open(self.path("private", "victim.txt"), "w") as f:
            f.write("keep me")

    def tearDown(self):
        self.tmp.cleanup()

    def path(self, *parts):
        return os.path.join(self.root, *parts)

    def run_op(self, sources, dest, is_move=False):
        self.helper.op_copy_move({"id": 1, "sources": sources, "dest": dest, "conflict": "rename"},
                                 threading.Event(), is_move)
        return self.out[-1]

    def swap_before_open(self, name, replacement):
        real = self.helper.open_checked

        def swapping(dir_fd, entry, lst, flags):
            if os.fsdecode(entry) == name and not swapping.done:
                swapping.done = True
                target = self.path("shared", name)
                if os.path.isdir(target) and not os.path.islink(target):
                    shutil.rmtree(target)
                else:
                    os.unlink(target)
                os.symlink(replacement, target)
            return real(dir_fd, entry, lst, flags)

        swapping.done = False
        self.helper.open_checked = swapping


class CopySecurityTests(CopyFixture):
    def test_a_file_swapped_for_a_symlink_after_the_check_is_not_read(self):
        with open(self.path("shared", "report.txt"), "w") as f:
            f.write("report")
        self.swap_before_open("report.txt", self.path("private", "secret.txt"))
        done = self.run_op([self.path("shared", "report.txt")], self.path("dest"))
        self.assertEqual(done["t"], "done")
        self.assertEqual(len(done["errors"]), 1)
        self.assertFalse(os.path.exists(self.path("dest", "report.txt")))

    def test_a_folder_swapped_for_a_symlink_after_the_check_is_not_walked(self):
        os.makedirs(self.path("shared", "photos"))
        with open(self.path("shared", "photos", "a.jpg"), "w") as f:
            f.write("a")
        self.swap_before_open("photos", self.path("private"))
        done = self.run_op([self.path("shared", "photos")], self.path("dest"))
        self.assertEqual(len(done["errors"]), 1)
        self.assertFalse(os.path.exists(self.path("dest", "photos", "secret.txt")))

    def test_a_destination_symlink_that_appears_after_the_check_is_never_truncated(self):
        with open(self.path("shared", "notes.txt"), "w") as f:
            f.write("new")
        real = self.helper.lstat_at

        def planted(dir_fd, name):
            result = real(dir_fd, name)
            if os.fsdecode(name) == "notes.txt" and result is None:
                os.symlink(self.path("private", "victim.txt"), self.path("dest", "notes.txt"))
            return result

        self.helper.lstat_at = planted
        done = self.run_op([self.path("shared", "notes.txt")], self.path("dest"))
        self.assertEqual(len(done["errors"]), 1)
        with open(self.path("private", "victim.txt")) as f:
            self.assertEqual(f.read(), "keep me")

    def test_symlinks_inside_a_copied_folder_are_copied_as_links(self):
        os.makedirs(self.path("shared", "box"))
        os.symlink(self.path("private", "secret.txt"), self.path("shared", "box", "link"))
        done = self.run_op([self.path("shared", "box")], self.path("dest"))
        self.assertEqual(done["errors"], [])
        self.assertTrue(os.path.islink(self.path("dest", "box", "link")))

    def test_a_cross_drive_move_keeps_the_source_when_part_of_the_copy_fails(self):
        if os.geteuid() == 0:
            self.skipTest("root can read anything")
        os.makedirs(self.path("shared", "album"))
        with open(self.path("shared", "album", "ok.jpg"), "w") as f:
            f.write("ok")
        with open(self.path("shared", "album", "locked.jpg"), "w") as f:
            f.write("locked")
        os.chmod(self.path("shared", "album", "locked.jpg"), 0)
        real_rename = self.helper.os.rename

        def cross_drive(*args, **kwargs):
            if os.fsencode(args[0]).startswith(b".omafile-part-"):
                return (real_noreplace if len(args) == 4 else real_rename)(*args, **kwargs)
            raise OSError(errno.EXDEV, "Invalid cross-device link")

        real_noreplace = self.helper.rename_noreplace
        self.helper.os.rename = cross_drive
        self.helper.rename_noreplace = cross_drive
        try:
            done = self.run_op([self.path("shared", "album")], self.path("dest"), is_move=True)
        finally:
            self.helper.os.rename = real_rename
            self.helper.rename_noreplace = real_noreplace
            os.chmod(self.path("shared", "album", "locked.jpg"), stat.S_IRUSR | stat.S_IWUSR)
        self.assertEqual(len(done["errors"]), 1)
        self.assertTrue(os.path.exists(self.path("shared", "album", "locked.jpg")), "nothing is lost")
        self.assertFalse(os.path.exists(self.path("shared", "album", "ok.jpg")), "what was copied is moved")
        self.assertTrue(os.path.exists(self.path("dest", "album", "ok.jpg")))
        self.assertEqual(done["created"], [])

    def test_special_files_are_skipped_instead_of_hanging(self):
        os.mkfifo(self.path("shared", "pipe"))
        done = self.run_op([self.path("shared", "pipe")], self.path("dest"))
        self.assertEqual(len(done["errors"]), 1)
        self.assertFalse(os.path.exists(self.path("dest", "pipe")))


class CopyTreeTests(CopyFixture):
    def make_tree(self):
        base = self.path("shared", "project")
        os.makedirs(os.path.join(base, "src", "deep"))
        with open(os.path.join(base, "src", "deep", "main.py"), "w") as f:
            f.write("print(1)")
        os.chmod(os.path.join(base, "src", "deep", "main.py"), 0o750)
        os.utime(os.path.join(base, "src", "deep", "main.py"), ns=(1_000_000_000, 2_000_000_000))
        odd = os.path.join(os.fsencode(base), b"caf\xe9.txt")
        with open(odd, "wb") as f:
            f.write(b"latin1 name")
        os.symlink("src/deep/main.py", os.path.join(base, "shortcut"))
        return base

    def check_tree(self, root):
        with open(os.path.join(root, "src", "deep", "main.py")) as f:
            self.assertEqual(f.read(), "print(1)")
        st = os.stat(os.path.join(root, "src", "deep", "main.py"))
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o750)
        self.assertEqual(st.st_mtime_ns, 2_000_000_000)
        with open(os.path.join(os.fsencode(root), b"caf\xe9.txt"), "rb") as f:
            self.assertEqual(f.read(), b"latin1 name")
        self.assertEqual(os.readlink(os.path.join(root, "shortcut")), "src/deep/main.py")

    def test_a_folder_copies_with_contents_modes_times_odd_names_and_links(self):
        base = self.make_tree()
        done = self.run_op([base], self.path("dest"))
        self.assertEqual(done["errors"], [])
        self.check_tree(self.path("dest", "project"))
        self.check_tree(base)

    def test_copying_into_the_same_folder_makes_a_numbered_copy(self):
        base = self.make_tree()
        done = self.run_op([base], self.path("shared"))
        self.assertEqual(done["errors"], [])
        self.check_tree(self.path("shared", "project (1)"))

    def test_overwrite_merges_a_folder_into_an_existing_one(self):
        base = self.make_tree()
        os.makedirs(self.path("dest", "project"))
        with open(self.path("dest", "project", "extra.txt"), "w") as f:
            f.write("stays")
        self.helper.op_copy_move({"id": 1, "sources": [base], "dest": self.path("dest"), "conflict": "overwrite"},
                                 threading.Event(), False)
        self.assertEqual(self.out[-1]["errors"], [])
        self.check_tree(self.path("dest", "project"))
        self.assertTrue(os.path.exists(self.path("dest", "project", "extra.txt")))

    def test_a_cross_drive_move_copies_then_removes_the_source(self):
        base = self.make_tree()
        real_rename = self.helper.os.rename

        def cross_drive(*args, **kwargs):
            raise OSError(errno.EXDEV, "Invalid cross-device link")

        self.helper.os.rename = cross_drive
        try:
            done = self.run_op([base], self.path("dest"), is_move=True)
        finally:
            self.helper.os.rename = real_rename
        self.assertEqual(done["errors"], [])
        self.check_tree(self.path("dest", "project"))
        self.assertFalse(os.path.exists(base))


class SymlinkDestinationTests(CopyFixture):
    def setUp(self):
        super().setUp()
        with open(self.path("shared", "report.txt"), "w") as f:
            f.write("report")

    def test_a_copy_into_a_linked_folder_lands_in_the_folder(self):
        os.symlink(self.path("dest"), self.path("linked"))
        done = self.run_op([self.path("shared", "report.txt")], self.path("linked"))
        self.assertEqual(done["t"], "done")
        self.assertEqual(done["errors"], [])
        with open(self.path("dest", "report.txt")) as f:
            self.assertEqual(f.read(), "report")

    def test_a_move_into_a_linked_folder_lands_and_removes_the_source(self):
        os.symlink("dest", self.path("linked"))
        done = self.run_op([self.path("shared", "report.txt")], self.path("linked"), is_move=True)
        self.assertEqual(done["errors"], [])
        self.assertTrue(os.path.exists(self.path("dest", "report.txt")))
        self.assertFalse(os.path.exists(self.path("shared", "report.txt")))

    def test_a_link_to_a_file_is_not_a_destination(self):
        os.symlink(self.path("private", "victim.txt"), self.path("linked"))
        done = self.run_op([self.path("shared", "report.txt")], self.path("linked"))
        self.assertEqual(done["t"], "error")
        self.assertEqual(done["code"], "EINVAL")
        with open(self.path("private", "victim.txt")) as f:
            self.assertEqual(f.read(), "keep me")

    def test_a_link_omafile_does_not_trust_is_still_refused(self):
        os.symlink(self.path("dest"), self.path("linked"))
        self.helper.link_trusted = lambda *args: False
        done = self.run_op([self.path("shared", "report.txt")], self.path("linked"))
        self.assertEqual(done["t"], "error")
        self.assertEqual(done["code"], "ELOOP")
        self.assertEqual(os.listdir(self.path("dest")), [])

    def test_a_linked_folder_swapped_after_the_check_is_not_written(self):
        os.symlink(self.path("dest"), self.path("linked"))
        real = self.helper.open_dir_safely

        def swapping(path_bytes, *args, **kwargs):
            if path_bytes == os.fsencode(self.path("linked")) and not swapping.done:
                swapping.done = True
                os.unlink(self.path("linked"))
                os.symlink(self.path("private"), self.path("linked"))
            return real(path_bytes, *args, **kwargs)

        swapping.done = False
        self.helper.open_dir_safely = swapping
        done = self.run_op([self.path("shared", "report.txt")], self.path("linked"))
        self.assertEqual(done["t"], "error")
        self.assertEqual(done["code"], "ESTALE")
        self.assertEqual(os.listdir(self.path("dest")), [])
        self.assertFalse(os.path.exists(self.path("private", "report.txt")))


class CopiedModeTests(CopyFixture):
    def make(self):
        with open(self.path("shared", "tool"), "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(self.path("shared", "tool"), 0o6777)
        os.makedirs(self.path("shared", "box"))
        os.chmod(self.path("shared", "box"), 0o2777)
        return [self.path("shared", "tool"), self.path("shared", "box")]

    def modes(self):
        return [stat.S_IMODE(os.lstat(self.path("dest", n)).st_mode) for n in ("tool", "box")]

    def test_a_copy_of_someone_elses_file_drops_setuid_and_setgid_and_follows_the_umask(self):
        sources = self.make()
        with mock.patch.object(os, "geteuid", return_value=os.geteuid() + 1):
            done = self.run_op(sources, self.path("dest"))
        self.assertEqual(done["errors"], [])
        mask = os.umask(0o022)
        os.umask(mask)
        allowed = 0o777 & ~mask
        self.assertEqual(self.modes(), [allowed, allowed])

    def test_a_copy_of_your_own_file_keeps_its_mode(self):
        sources = self.make()
        done = self.run_op(sources, self.path("dest"))
        self.assertEqual(done["errors"], [])
        self.assertEqual(self.modes(), [0o6777, 0o2777])


class ExistingFolderTests(CopyFixture):
    def test_merging_never_changes_the_existing_folders_mode_or_times(self):
        os.makedirs(self.path("shared", "Shared"))
        os.chmod(self.path("shared", "Shared"), 0o777)
        with open(self.path("shared", "Shared", "new.txt"), "w") as f:
            f.write("x")
        os.utime(self.path("shared", "Shared"), (1_500_000_000, 1_500_000_000))
        os.makedirs(self.path("dest", "Shared"))
        os.chmod(self.path("dest", "Shared"), 0o700)
        self.helper.op_copy_move({"id": 1, "sources": [self.path("shared", "Shared")], "dest": self.path("dest"),
                                  "conflict": "overwrite"}, threading.Event(), False)
        self.assertEqual(self.out[-1]["errors"], [])
        st = os.stat(self.path("dest", "Shared"))
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o700, "a private folder stays private")
        self.assertNotEqual(st.st_mtime, 1_500_000_000)
        self.assertTrue(os.path.exists(self.path("dest", "Shared", "new.txt")))

    def test_a_folder_that_appears_before_it_is_made_is_a_conflict(self):
        os.makedirs(self.path("shared", "box"))
        with open(self.path("shared", "box", "new.txt"), "w") as f:
            f.write("new")
        os.makedirs(self.path("dest", "box"))
        with open(self.path("dest", "box", "old.txt"), "w") as f:
            f.write("old")
        real = self.helper.lstat_at
        hidden = []
        dest_ino = os.stat(self.path("dest")).st_ino

        def late(dir_fd, name):
            if name == b"box" and not hidden and os.fstat(dir_fd).st_ino == dest_ino:
                hidden.append(True)
                return None
            return real(dir_fd, name)

        self.helper.lstat_at = late
        done = self.run_op([self.path("shared", "box")], self.path("dest"))
        self.assertEqual(done["errors"], [])
        self.assertEqual(sorted(os.listdir(self.path("dest", "box"))), ["old.txt"], "never merged without asking")
        self.assertEqual(sorted(os.listdir(self.path("dest", "box (1)"))), ["new.txt"])
        self.assertEqual(done["created"], [{"source": self.path("shared", "box"), "path": self.path("dest", "box (1)")}])


class CrossDriveMoveTests(CopyFixture):
    def cross_drive(self):
        real = self.helper.rename_noreplace

        def fake(src_name, src_fd, dst_name, dst_fd):
            if os.fsencode(src_name).startswith(b".omafile-part-"):
                return real(src_name, src_fd, dst_name, dst_fd)
            raise OSError(errno.EXDEV, "Invalid cross-device link")

        self.helper.rename_noreplace = fake

    def during_copy(self, change):
        real = self.helper.copy_file_data
        real_copy2 = shutil.copy2
        fired = []

        def once():
            if not fired:
                fired.append(True)
                change()

        def hooked(*args, **kwargs):
            once()
            return real(*args, **kwargs)

        def hooked_copy2(*args, **kwargs):
            once()
            return real_copy2(*args, **kwargs)

        self.helper.copy_file_data = hooked
        patcher = mock.patch.object(shutil, "copy2", hooked_copy2)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fired

    def write(self, path, text):
        with open(path, "w") as f:
            f.write(text)

    def read(self, path):
        with open(path) as f:
            return f.read()

    def test_a_file_added_to_a_folder_during_a_cross_drive_move_stays_behind(self):
        os.makedirs(self.path("shared", "Folder"))
        self.write(self.path("shared", "Folder", "video.bin"), "v" * 1000)
        self.cross_drive()
        fired = self.during_copy(lambda: self.write(self.path("shared", "Folder", "download.pdf"), "new"))
        done = self.run_op([self.path("shared", "Folder")], self.path("dest"), is_move=True)
        self.assertTrue(fired)
        self.assertEqual(done["errors"], [])
        self.assertEqual(self.read(self.path("shared", "Folder", "download.pdf")), "new", "the new file is never deleted")
        self.assertFalse(os.path.exists(self.path("shared", "Folder", "video.bin")), "what was copied is moved")
        self.assertEqual(self.read(self.path("dest", "Folder", "video.bin")), "v" * 1000)
        self.assertEqual(done["kept"], [{"path": self.path("shared", "Folder"), "message": "new items appeared in it"}])
        self.assertEqual(done["created"], [], "a partial move is not offered for undo")

    def test_a_file_saved_over_during_a_cross_drive_move_is_kept(self):
        self.write(self.path("shared", "notes.txt"), "version 1")
        self.cross_drive()

        def save():
            self.write(self.path("shared", ".notes.tmp"), "version 2")
            os.replace(self.path("shared", ".notes.tmp"), self.path("shared", "notes.txt"))

        self.during_copy(save)
        done = self.run_op([self.path("shared", "notes.txt")], self.path("dest"), is_move=True)
        self.assertEqual(self.read(self.path("shared", "notes.txt")), "version 2", "the newer save survives")
        self.assertEqual(self.read(self.path("dest", "notes.txt")), "version 1")
        self.assertEqual(done["kept"], [{"path": self.path("shared", "notes.txt"), "message": self.helper.CHANGED_DURING_MOVE}])

    def test_a_file_written_to_during_a_cross_drive_move_is_kept(self):
        self.write(self.path("shared", "log.txt"), "line 1\n")
        self.cross_drive()

        def append():
            with open(self.path("shared", "log.txt"), "a") as f:
                f.write("line 2\n")

        self.during_copy(append)
        done = self.run_op([self.path("shared", "log.txt")], self.path("dest"), is_move=True)
        self.assertEqual(self.read(self.path("shared", "log.txt")), "line 1\nline 2\n")
        self.assertEqual(len(done["kept"]), 1)

    def test_replacing_a_file_on_another_drive_asks_once(self):
        self.write(self.path("shared", "report.txt"), "new report")
        self.write(self.path("dest", "report.txt"), "old report")
        asked = []

        def answer(*args, **kwargs):
            asked.append(args[3])
            return "overwrite"

        real_rename = os.rename

        def cross_drive(src, dst, *args, **kwargs):
            if os.fsencode(src).startswith(b".omafile-part-"):
                return real_rename(src, dst, *args, **kwargs)
            raise OSError(errno.EXDEV, "Invalid cross-device link")

        self.helper.resolve_conflict = answer
        with mock.patch.object(os, "rename", cross_drive):
            done = self.run_op([self.path("shared", "report.txt")], self.path("dest"), is_move=True)
        self.assertEqual(asked, [self.path("dest", "report.txt")], "one answer covers the copy too")
        self.assertEqual(done["errors"], [])
        self.assertEqual(self.read(self.path("dest", "report.txt")), "new report")
        self.assertFalse(os.path.exists(self.path("shared", "report.txt")))

    def test_trash_across_drives_keeps_what_appeared_during_the_copy(self):
        os.makedirs(self.path("shared", "Tax"))
        self.write(self.path("shared", "Tax", "2025.pdf"), "old")
        data = self.path("data")
        patcher = mock.patch.dict(os.environ, {"XDG_DATA_HOME": data})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cross_drive()
        self.during_copy(lambda: self.write(self.path("shared", "Tax", "2026.pdf"), "new"))
        self.helper.op_trash({"id": 1, "paths": [self.path("shared", "Tax")]})
        result = self.out[-1]["results"][0]
        self.assertFalse(result["ok"])
        self.assertIn("only part of it was moved", result["message"])
        self.assertEqual(self.read(self.path("shared", "Tax", "2026.pdf")), "new")
        self.assertEqual(self.read(os.path.join(data, "Trash", "files", "Tax", "2025.pdf")), "old")
        self.assertEqual(os.listdir(os.path.join(data, "Trash", "info")), ["Tax.trashinfo"], "the moved part can be restored")

    def test_a_real_cross_drive_move_keeps_a_file_added_during_the_copy(self):
        os.makedirs(self.path("shared", "Folder"))
        self.write(self.path("shared", "Folder", "video.bin"), "v" * 1000)
        os.makedirs(self.path("usb"))
        body = r'''
real = helper.copy_file_data
def hooked(*args):
    if not os.path.exists(sys.argv[3] + "/download.pdf"):
        with open(sys.argv[3] + "/download.pdf", "w") as f:
            f.write("new")
    return real(*args)
helper.copy_file_data = hooked
helper.op_copy_move({"id": 1, "sources": [sys.argv[3]], "dest": sys.argv[4], "conflict": "ask"}, threading.Event(), True)
print(json.dumps({"done": out[-1], "dest": sorted(os.listdir(sys.argv[4] + "/Folder"))}))
'''
        got = run_with_drives(self, [self.path("usb")], body, self.path("shared", "Folder"), self.path("usb"))
        self.assertEqual(got["dest"], ["video.bin"])
        self.assertEqual(got["done"]["errors"], [])
        self.assertEqual(len(got["done"]["kept"]), 1)
        self.assertEqual(sorted(os.listdir(self.path("shared", "Folder"))), ["download.pdf"])


class OtherDriveInsideTests(CopyFixture):
    def test_delete_stops_at_a_drive_mounted_inside_the_folder(self):
        os.makedirs(self.path("shared", "Project", "cloud"))
        with open(self.path("shared", "Project", "a.txt"), "w") as f:
            f.write("a")
        body = r'''
with open(sys.argv[3] + "/cloud/keep.txt", "w") as f:
    f.write("on the drive")
helper.op_delete({"id": 1, "paths": [sys.argv[3]]})
print(json.dumps({"result": out[-1]["results"][0], "drive": os.listdir(sys.argv[3] + "/cloud")}))
'''
        project = self.path("shared", "Project")
        got = run_with_drives(self, [os.path.join(project, "cloud")], body, project)
        self.assertEqual(got["drive"], ["keep.txt"], "nothing on the other drive is deleted")
        self.assertFalse(got["result"]["ok"])
        self.assertEqual(got["result"]["left"], [{"path": os.path.join(project, "cloud"), "message": "it is on another drive"}])
        self.assertEqual(os.listdir(project), ["cloud"], "the rest is deleted")

    def test_replacing_a_folder_stops_at_a_drive_mounted_inside_it(self):
        os.makedirs(self.path("shared", "Dir"))
        with open(self.path("shared", "Dir", "new.txt"), "w") as f:
            f.write("new")
        os.makedirs(self.path("dest", "Dir", "cloud"))
        body = r'''
with open(sys.argv[4] + "/Dir/cloud/keep.txt", "w") as f:
    f.write("on the drive")
def replace(req_id, event, source, dest, dest_bytes, mode, state, both_dirs=False, over_folder=False):
    state["mergeDirs"] = False
    return "overwrite"
helper.resolve_conflict = replace
helper.op_copy_move({"id": 1, "sources": [sys.argv[3]], "dest": sys.argv[4], "conflict": "ask"}, threading.Event(), True)
print(json.dumps({"done": out[-1], "drive": os.listdir(sys.argv[4] + "/Dir/cloud")}))
'''
        got = run_with_drives(self, [self.path("dest", "Dir", "cloud")], body, self.path("shared", "Dir"), self.path("dest"))
        self.assertEqual(got["drive"], ["keep.txt"])
        self.assertEqual(len(got["done"]["errors"]), 1)
        self.assertTrue(os.path.exists(self.path("shared", "Dir", "new.txt")), "the source stays when it cannot be placed")

    def test_a_cross_drive_move_leaves_a_drive_mounted_inside_the_folder(self):
        os.makedirs(self.path("shared", "Folder", "cloud"))
        with open(self.path("shared", "Folder", "a.txt"), "w") as f:
            f.write("a")
        os.makedirs(self.path("usb"))
        body = r'''
with open(sys.argv[3] + "/cloud/keep.txt", "w") as f:
    f.write("on the drive")
helper.op_copy_move({"id": 1, "sources": [sys.argv[3]], "dest": sys.argv[4], "conflict": "ask"}, threading.Event(), True)
print(json.dumps({"done": out[-1], "drive": os.listdir(sys.argv[3] + "/cloud"), "dest": sorted(os.listdir(sys.argv[4] + "/Folder"))}))
'''
        folder = self.path("shared", "Folder")
        got = run_with_drives(self, [os.path.join(folder, "cloud"), self.path("usb")], body, folder, self.path("usb"))
        self.assertEqual(got["drive"], ["keep.txt"], "the mounted drive is neither copied nor emptied")
        self.assertEqual(got["dest"], ["a.txt"])
        self.assertEqual(got["done"]["kept"], [{"path": os.path.join(folder, "cloud"), "message": "it is on another drive"}])

    def test_empty_trash_stops_at_a_drive_mounted_inside_a_trashed_folder(self):
        files = self.path("data", "Trash", "files")
        info = self.path("data", "Trash", "info")
        os.makedirs(os.path.join(files, "Dir", "cloud"))
        os.makedirs(info)
        with open(os.path.join(info, "Dir.trashinfo"), "w") as f:
            f.write("[Trash Info]\nPath=/x/Dir\nDeletionDate=2026-10-01T00:00:00\n")
        body = r'''
os.environ["XDG_DATA_HOME"] = sys.argv[3]
with open(sys.argv[3] + "/Trash/files/Dir/cloud/keep.txt", "w") as f:
    f.write("on the drive")
helper.op_emptytrash({"id": 1})
print(json.dumps({"done": out[-1], "drive": os.listdir(sys.argv[3] + "/Trash/files/Dir/cloud")}))
'''
        got = run_with_drives(self, [os.path.join(files, "Dir", "cloud")], body, self.path("data"))
        self.assertEqual(got["drive"], ["keep.txt"])
        self.assertEqual(got["done"]["left"], 1)
        self.assertEqual(os.listdir(info), ["Dir.trashinfo"])

    def test_a_move_within_a_drive_renames_an_item_with_its_own_device_number(self):
        os.makedirs(self.path("shared", "volume"))
        with open(self.path("shared", "volume", "a.txt"), "w") as f:
            f.write("a")
        self.helper.CopyJob.on_other_drive = lambda *args: True
        done = self.run_op([self.path("shared", "volume")], self.path("dest"), is_move=True)
        self.assertEqual((done["errors"], done["kept"]), ([], []))
        self.assertTrue(os.path.exists(self.path("dest", "volume", "a.txt")), "a rename deletes nothing, so it is allowed")
        self.assertFalse(os.path.exists(self.path("shared", "volume")))

    def test_delete_reports_what_it_could_not_remove(self):
        if os.geteuid() == 0:
            self.skipTest("root can remove anything")
        os.makedirs(self.path("shared", "Project", "keep"))
        for name in ("a.txt", "keep/b.txt"):
            with open(self.path("shared", "Project", name), "w") as f:
                f.write("x")
        os.chmod(self.path("shared", "Project", "keep"), 0o500)
        self.helper.op_delete({"id": 1, "paths": [self.path("shared", "Project")]})
        result = self.out[-1]["results"][0]
        self.assertFalse(result["ok"])
        self.assertEqual([item["path"] for item in result["left"]], [self.path("shared", "Project", "keep", "b.txt")])
        self.assertFalse(os.path.exists(self.path("shared", "Project", "a.txt")))


class PlainCopyOs:
    def __init__(self, real, write_size):
        self.real = real
        self.write_size = write_size

    def __getattr__(self, name):
        return getattr(self.real, name)

    def copy_file_range(self, *args, **kwargs):
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    def write(self, fd, data):
        return self.real.write(fd, bytes(data)[:self.write_size(len(data))])


class ShortWriteTests(CopyFixture):
    def big_file(self, name):
        data = os.urandom(3 * 1024 * 1024 + 123)
        with open(self.path("shared", name), "wb") as f:
            f.write(data)
        return data

    def test_short_writes_still_copy_every_byte(self):
        data = self.big_file("movie.bin")
        self.helper.os = PlainCopyOs(os, lambda wanted: min(wanted, 4096))
        try:
            done = self.run_op([self.path("shared", "movie.bin")], self.path("dest"))
        finally:
            self.helper.os = os
        self.assertEqual(done["errors"], [])
        with open(self.path("dest", "movie.bin"), "rb") as f:
            self.assertEqual(f.read(), data)

    def test_a_write_that_stops_keeps_the_source_of_a_cross_drive_move(self):
        data = self.big_file("movie.bin")
        budget = [1024 * 1024 + 7]

        def stalling(wanted):
            allowed = min(wanted, budget[0])
            budget[0] -= allowed
            return allowed

        real_noreplace = self.helper.rename_noreplace

        def cross_drive(*args, **kwargs):
            if os.fsencode(args[0]).startswith(b".omafile-part-"):
                return real_noreplace(*args, **kwargs)
            raise OSError(errno.EXDEV, "Invalid cross-device link")

        self.helper.os = PlainCopyOs(os, stalling)
        self.helper.rename_noreplace = cross_drive
        try:
            done = self.run_op([self.path("shared", "movie.bin")], self.path("dest"), is_move=True)
        finally:
            self.helper.os = os
            self.helper.rename_noreplace = real_noreplace
        self.assertEqual(len(done["errors"]), 1)
        with open(self.path("shared", "movie.bin"), "rb") as f:
            self.assertEqual(f.read(), data, "the source is kept whole")
        self.assertFalse(os.path.exists(self.path("dest", "movie.bin")), "no truncated copy is published")
        self.assertEqual([n for n in os.listdir(self.path("dest")) if n.startswith(".omafile-part-")], [],
                         "and the partial file is cleaned up")


if __name__ == "__main__":
    unittest.main()
