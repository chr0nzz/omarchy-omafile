import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORTAL_PATH = os.path.join(ROOT, "bin", "omafile-portal")
SETUP_PATH = os.path.join(ROOT, "bin", "omafile-portal-setup")


def load(name, path):
    spec = importlib.util.spec_from_loader(
        name, importlib.machinery.SourceFileLoader(name, path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


portal = load("omafile_portal", PORTAL_PATH)
setup = load("omafile_portal_setup", SETUP_PATH)


def GLibPath(uri):
    return portal.GLib.filename_from_uri(uri)[0]


class RequestTests(unittest.TestCase):
    def test_open_defaults(self):
        req = portal.build_request("open", "", {}, "/run/x.json")
        self.assertEqual(req["mode"], "open")
        self.assertEqual(req["title"], "Open File")
        self.assertFalse(req["multiple"])
        self.assertFalse(req["directory"])
        self.assertEqual(req["filters"], [])
        self.assertEqual(req["currentFilter"], -1)
        self.assertEqual(req["result"], "/run/x.json")
        self.assertEqual(set(req), {
            "mode", "title", "acceptLabel", "multiple", "directory", "currentFolder",
            "currentName", "currentFile", "files", "filters", "currentFilter", "appId", "result"})
        json.dumps(req)

    def test_open_options(self):
        options = {
            "accept_label": "_Upload",
            "multiple": True,
            "directory": False,
            "current_folder": b"/home/me/Pictures\0",
            "filters": [
                ("Images", [(0, "*.png"), (0, "*.PNG"), (1, "image/jpeg")]),
                ("Weird", [(1, "application/x-omafile-nope")]),
            ],
            "current_filter": ("Weird", [(1, "application/x-omafile-nope")]),
        }
        req = portal.build_request("open", "Upload", options, "/r.json")
        self.assertEqual(req["title"], "Upload")
        self.assertEqual(req["acceptLabel"], "Upload")
        self.assertTrue(req["multiple"])
        self.assertEqual(req["currentFolder"], "/home/me/Pictures")
        images = req["filters"][0]
        self.assertEqual(images["name"], "Images")
        self.assertEqual(images["patterns"][:2], ["*.png", "*.PNG"])
        self.assertIn("*.jpg", images["patterns"])
        self.assertEqual(req["filters"][1]["patterns"], ["mime:application/x-omafile-nope"])
        self.assertEqual(req["currentFilter"], 1)

    def test_current_filter_not_in_list_is_appended(self):
        options = {"filters": [("Text", [(0, "*.txt")])],
                   "current_filter": ("PDF", [(1, "application/pdf")])}
        req = portal.build_request("open", "t", options, "/r")
        self.assertEqual(len(req["filters"]), 2)
        self.assertEqual(req["currentFilter"], 1)
        self.assertIn("*.pdf", req["filters"][1]["patterns"])

    def test_byte_lists_and_empty(self):
        self.assertEqual(portal.decode_bytes([47, 116, 109, 112, 0]), "/tmp")
        self.assertEqual(portal.decode_bytes(b""), "")
        self.assertEqual(portal.decode_bytes(None), "")
        self.assertEqual(portal.decode_bytes("/x\0"), "/x")
        self.assertEqual(portal.decode_bytes("/ü dir\0".encode()), "/ü dir")

    def test_unpack_options(self):
        GLib = portal.GLib
        variant = GLib.Variant("a{sv}", {
            "current_folder": GLib.Variant("ay", "/tmp/ü dir\0".encode()),
            "files": GLib.Variant("aay", [b"a.txt\0", b"b.txt\0"]),
            "multiple": GLib.Variant("b", True),
            "filters": GLib.Variant("a(sa(us))", [("T", [(0, "*.txt")])]),
        })
        options = portal.unpack_options(variant)
        req = portal.build_request("savefiles", "", options, "/r")
        self.assertEqual(req["currentFolder"], "/tmp/ü dir")
        self.assertEqual(req["files"], ["a.txt", "b.txt"])
        self.assertTrue(options["multiple"])
        self.assertEqual(portal.build_request("open", "", options, "/r")["filters"],
                         [{"name": "T", "patterns": ["*.txt"]}])

    def test_mnemonic(self):
        self.assertEqual(portal.strip_mnemonic("_Save"), "Save")
        self.assertEqual(portal.strip_mnemonic("my__file"), "my_file")
        self.assertEqual(portal.strip_mnemonic(None), "")

    def test_wildcard_mime(self):
        globs = portal.mime_globs("image/*")
        self.assertIn("*.png", globs)
        self.assertNotIn("*.txt", globs)
        self.assertEqual(portal.mime_globs("*/*"), ["*"])

    def test_save(self):
        options = {"current_name": "report.pdf", "current_folder": b"/home/me/Documents\0",
                   "multiple": True, "directory": True}
        req = portal.build_request("save", "Save", options, "/r")
        self.assertEqual(req["mode"], "save")
        self.assertEqual(req["currentName"], "report.pdf")
        self.assertEqual(req["currentFolder"], "/home/me/Documents")
        self.assertFalse(req["multiple"])
        self.assertFalse(req["directory"])

    def test_save_current_file(self):
        options = {"current_file": b"/home/me/notes.txt\0"}
        req = portal.build_request("save", "", options, "/r")
        self.assertEqual(req["title"], "Save File")
        self.assertEqual(req["currentFile"], "/home/me/notes.txt")
        self.assertEqual(req["currentFolder"], "/home/me")
        self.assertEqual(req["currentName"], "notes.txt")

    def test_savefiles(self):
        options = {"files": [b"a.txt\0", b"b c.png\0", b"\0"], "current_folder": b"/tmp\0"}
        req = portal.build_request("savefiles", "", options, "/r")
        self.assertEqual(req["mode"], "savefiles")
        self.assertEqual(req["files"], ["a.txt", "b c.png"])
        self.assertEqual(req["currentFolder"], "/tmp")
        self.assertTrue(req["directory"])
        self.assertEqual(req["currentName"], "")


class ResultTests(unittest.TestCase):
    def test_cancel_and_errors(self):
        self.assertEqual(portal.parse_result({"ok": False}, "open", {}), (1, {}))
        self.assertEqual(portal.parse_result({"ok": True, "paths": []}, "open", {}), (1, {}))
        self.assertEqual(portal.parse_result([], "open", {})[0], 2)
        self.assertEqual(portal.parse_result({"ok": True}, "open", {})[0], 2)
        self.assertEqual(portal.parse_result({"ok": True, "paths": ["rel.txt"]}, "open", {})[0], 2)

    def test_uri_encoding(self):
        data = {"ok": True, "paths": ["/tmp/a b/ü#1.txt", "/tmp/x%y"]}
        response, results = portal.parse_result(data, "open", {"multiple": True})
        self.assertEqual(response, 0)
        self.assertEqual(results["uris"], [
            "file:///tmp/a%20b/%C3%BC%231.txt", "file:///tmp/x%25y"])
        self.assertEqual(results["choices"], [])
        self.assertNotIn("current_filter", results)

    def test_single_open_truncates(self):
        data = {"ok": True, "paths": ["/a", "/b"]}
        self.assertEqual(portal.parse_result(data, "open", {})[1]["uris"], ["file:///a"])

    def test_filter_echo(self):
        options = {"filters": [("Text", [(0, "*.txt")]), ("Images", [(1, "image/png")])]}
        data = {"ok": True, "paths": ["/a.png"], "filter": 1}
        response, results = portal.parse_result(data, "open", options)
        self.assertEqual(results["current_filter"], ("Images", [(1, "image/png")]))
        data["filter"] = 5
        self.assertNotIn("current_filter", portal.parse_result(data, "open", options)[1])
        data["filter"] = -1
        self.assertNotIn("current_filter", portal.parse_result(data, "open", options)[1])

    def test_save_path(self):
        data = {"ok": True, "paths": ["/home/me/new name.pdf"]}
        response, results = portal.parse_result(data, "save", {})
        self.assertEqual(results["uris"], ["file:///home/me/new%20name.pdf"])

    def test_savefiles_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            options = {"files": [b"a.txt\0", b"b c.txt\0"]}
            response, results = portal.parse_result({"ok": True, "paths": [tmp]}, "savefiles", options)
            self.assertEqual(response, 0)
            self.assertEqual(results["uris"], [
                portal.GLib.filename_to_uri(os.path.join(tmp, "a.txt"), None),
                portal.GLib.filename_to_uri(os.path.join(tmp, "b c.txt"), None)])
            one = {"files": [b"a.txt\0"]}
            response, results = portal.parse_result({"ok": True, "paths": [tmp]}, "savefiles", one)
            self.assertTrue(results["uris"][0].endswith("/a.txt"))
            full = [os.path.join(tmp, "a.txt"), os.path.join(tmp, "b c.txt")]
            response, results = portal.parse_result({"ok": True, "paths": full}, "savefiles", options)
            self.assertEqual(len(results["uris"]), 2)
            self.assertTrue(results["uris"][1].endswith("/b%20c.txt"))
            other = [os.path.join(tmp, "x"), os.path.join(tmp, "y")]
            self.assertEqual(portal.parse_result({"ok": True, "paths": other}, "savefiles", options)[0], 2,
                             "paths must be the selected folder joined with the names the app asked for")

    def test_savefiles_names_cannot_leave_the_selected_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            for bad in [b"../escape.txt\0", b"..\0", b".\0", b"sub/file.txt\0", b"/etc/passwd\0"]:
                options = {"files": [b"ok.txt\0", bad]}
                self.assertFalse(portal.valid_request("savefiles", options), bad)
                response, results = portal.parse_result({"ok": True, "paths": [tmp]}, "savefiles", options)
                self.assertEqual(response, 2, bad)
                self.assertEqual(results, {})
            dupes = {"files": [b"a.txt\0", b"a.txt\0"]}
            self.assertFalse(portal.valid_request("savefiles", dupes))
            self.assertTrue(portal.valid_request("savefiles", {"files": [b"a.txt\0", b"..hidden\0"]}))
            self.assertTrue(portal.valid_request("open", {}))

    def test_savefiles_never_hands_out_an_existing_file(self):
        options = {"files": [b"a.txt\0", b"b.txt\0", b"a (1).txt\0"]}
        with tempfile.TemporaryDirectory() as tmp:
            open(os.path.join(tmp, "a.txt"), "w").close()
            os.symlink("/etc/passwd", os.path.join(tmp, "b.txt"))
            response, results = portal.parse_result({"ok": True, "paths": [tmp]}, "savefiles", options)
            self.assertEqual(response, 0)
            names = [os.path.basename(GLibPath(u)) for u in results["uris"]]
            self.assertEqual(names, ["a (2).txt", "b (1).txt", "a (1).txt"])

    def test_a_picked_symlink_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            link = os.path.join(tmp, "notes.txt")
            os.symlink("/etc/passwd", link)
            self.assertEqual(portal.parse_result({"ok": True, "paths": [link]}, "open", {})[0], 2)
            self.assertEqual(portal.parse_result({"ok": True, "paths": [link]}, "save", {})[0], 2)
            folder = os.path.join(tmp, "dir")
            os.symlink(tmp, folder)
            self.assertEqual(portal.parse_result({"ok": True, "paths": [folder]}, "savefiles", {"files": [b"x\0", b"y\0"]})[0], 2)

    def test_filters_and_app_id_are_bounded(self):
        filters = [("f%d" % i, [(0, "*" * 200), (0, "*.txt")] + [(0, "*.%d" % j) for j in range(100)]) for i in range(50)]
        req = portal.build_request("open", "", {"filters": filters}, "/run/x.json", "org.example.App")
        self.assertEqual(len(req["filters"]), portal.MAX_FILTERS)
        self.assertEqual(len(req["filters"][0]["patterns"]), portal.MAX_PATTERNS)
        self.assertNotIn("*" * 200, req["filters"][0]["patterns"])
        self.assertEqual(req["appId"], "org.example.App")
        self.assertEqual(portal.build_request("open", "", {}, "/r", "bad id\n")["appId"], "")
        many = {"files": [("f%d" % i).encode() + b"\0" for i in range(portal.MAX_SAVE_FILES + 1)]}
        self.assertFalse(portal.valid_request("savefiles", many))

    def test_returned_paths_must_be_normalised(self):
        for path in ["/home/me/../etc/passwd", "/home/me/./x", "/home/me/x/", "/home//me"]:
            self.assertEqual(portal.parse_result({"ok": True, "paths": [path]}, "open", {})[0], 2, path)
        self.assertEqual(portal.parse_result({"ok": True, "paths": ["/home/me/.."]}, "save", {})[0], 2)

    def test_save_ignores_an_unsafe_suggested_name(self):
        req = portal.build_request("save", "", {"current_name": "../../.bashrc"}, "/r")
        self.assertEqual(req["currentName"], "")
        req = portal.build_request("save", "", {"current_name": ".."}, "/r")
        self.assertEqual(req["currentName"], "")
        req = portal.build_request("save", "", {"current_name": "report.pdf"}, "/r")
        self.assertEqual(req["currentName"], "report.pdf")

    def test_variant(self):
        results = portal.parse_result(
            {"ok": True, "paths": ["/a"], "filter": 0}, "open",
            {"filters": [("All", [(0, "*")])]})[1]
        variants = portal.results_variant(results)
        self.assertEqual(variants["uris"].get_type_string(), "as")
        self.assertEqual(variants["current_filter"].get_type_string(), "(sa(us))")
        self.assertEqual(variants["choices"].get_type_string(), "a(ss)")


class ConfTests(unittest.TestCase):
    LINE = "org.freedesktop.impl.portal.FileChooser=omafile"

    def test_fresh(self):
        text = setup.merge_conf(None)
        self.assertEqual(text, "[preferred]\ndefault=hyprland;gtk\n" + self.LINE + "\n")
        self.assertTrue(setup.conf_enabled(text))
        self.assertIsNone(setup.unmerge_conf(text))

    def test_preserves_other_keys(self):
        original = ("# mine\n[preferred]\ndefault=hyprland;gtk\n"
                    "org.freedesktop.impl.portal.Settings=darkman\n\n[other]\nx=1\n")
        merged = setup.merge_conf(original)
        self.assertIn("org.freedesktop.impl.portal.Settings=darkman\n" + self.LINE + "\n\n[other]", merged)
        self.assertIn("# mine", merged)
        self.assertEqual(setup.merge_conf(merged), merged)
        self.assertEqual(setup.unmerge_conf(merged), original)

    def test_replaces_existing_filechooser(self):
        original = "[preferred]\ndefault=gtk\norg.freedesktop.impl.portal.FileChooser=gtk\n"
        merged = setup.merge_conf(original)
        self.assertEqual(merged.count("FileChooser"), 1)
        self.assertTrue(setup.conf_enabled(merged))
        self.assertFalse(setup.conf_enabled(original))

    def test_unmerge_leaves_foreign_value(self):
        text = "[preferred]\ndefault=gtk\norg.freedesktop.impl.portal.FileChooser=kde\n"
        self.assertEqual(setup.unmerge_conf(text), text)

    def test_no_preferred_section(self):
        merged = setup.merge_conf("[other]\nx=1\n")
        self.assertEqual(merged, "[other]\nx=1\n\n[preferred]\n" + self.LINE + "\n")
        self.assertTrue(setup.conf_enabled(merged))


class SetupCommandTests(unittest.TestCase):
    def run_setup(self, home, *args):
        env = dict(os.environ)
        env.update({"HOME": home, "OMAFILE_PORTAL_SKIP_SYSTEM": "1",
                    "PATH": "/nonexistent"})
        env.pop("XDG_CONFIG_HOME", None)
        env.pop("XDG_DATA_HOME", None)
        return subprocess.run([sys.executable, SETUP_PATH] + list(args),
                              capture_output=True, text=True, env=env, timeout=30)

    def test_enable_status_disable(self):
        with tempfile.TemporaryDirectory() as home:
            conf = os.path.join(home, ".config", "xdg-desktop-portal", "hyprland-portals.conf")
            service = os.path.join(home, ".local", "share", "dbus-1", "services",
                                   "org.freedesktop.impl.portal.desktop.omafile.service")
            status = json.loads(self.run_setup(home, "status").stdout)
            self.assertFalse(status["enabled"])
            result = self.run_setup(home, "enable")
            self.assertEqual(result.returncode, 0, result.stderr)
            with open(service, encoding="utf-8") as f:
                body = f.read()
            self.assertIn("Exec=\"" + os.path.realpath(PORTAL_PATH) + "\"\n", body)
            with open(conf, encoding="utf-8") as f:
                self.assertIn("FileChooser=omafile", f.read())
            status = json.loads(self.run_setup(home, "status").stdout)
            self.assertTrue(status["enabled"])
            self.assertIn("systemFile", status)
            self.assertIn("available", status)
            result = self.run_setup(home, "disable")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(os.path.exists(conf))
            self.assertFalse(os.path.exists(service))
            self.assertFalse(json.loads(self.run_setup(home, "status").stdout)["enabled"])

    def test_disable_keeps_user_conf(self):
        with tempfile.TemporaryDirectory() as home:
            conf = os.path.join(home, ".config", "xdg-desktop-portal", "hyprland-portals.conf")
            os.makedirs(os.path.dirname(conf))
            original = "[preferred]\ndefault=hyprland;gtk\norg.freedesktop.impl.portal.Settings=darkman\n"
            with open(conf, "w", encoding="utf-8") as f:
                f.write(original)
            self.assertEqual(self.run_setup(home, "enable").returncode, 0)
            self.assertEqual(self.run_setup(home, "disable").returncode, 0)
            with open(conf, encoding="utf-8") as f:
                self.assertEqual(f.read(), original)

    def test_bad_command(self):
        with tempfile.TemporaryDirectory() as home:
            result = self.run_setup(home, "bogus")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("usage", result.stderr)


class SystemFileTests(unittest.TestCase):
    def install(self, root, body):
        fake = os.path.join(root, "bin")
        os.makedirs(fake)
        log = os.path.join(root, "argv")
        pkexec = os.path.join(fake, "pkexec")
        with open(pkexec, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nprintf '%s\\n' \"$@\" > \"" + log + "\"\n" + body)
        os.chmod(pkexec, 0o755)
        target = os.path.join(root, "share", "portals", "omafile.portal")
        env = dict(os.environ)
        env.pop("OMAFILE_PORTAL_SKIP_SYSTEM", None)
        with mock.patch.object(setup, "SYSTEM_PORTAL", target), \
                mock.patch.object(setup, "ELEVATORS", ((pkexec, False),)), \
                mock.patch.dict(os.environ, env, clear=True):
            setup.install_system_file()
        with open(log, encoding="utf-8") as f:
            return target, f.read().splitlines()

    def test_body_reaches_root_over_stdin(self):
        with tempfile.TemporaryDirectory() as root:
            target, argv = self.install(root, "exec \"$@\"\n")
            self.assertEqual(argv, ["/usr/bin/install", "-Dm644", "/dev/stdin", target])
            with open(target, encoding="utf-8") as f:
                self.assertEqual(f.read(), setup.PORTAL_BODY)
            self.assertEqual(os.stat(target).st_mode & 0o777, 0o644)

    def test_failed_install_raises(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(RuntimeError):
                self.install(root, "exit 1\n")


    def test_a_pkexec_on_the_user_path_is_not_used(self):
        with tempfile.TemporaryDirectory() as root:
            fake = os.path.join(root, "bin")
            os.makedirs(fake)
            planted = os.path.join(fake, "pkexec")
            with open(planted, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\ntouch " + os.path.join(root, "ran") + "\n")
            os.chmod(planted, 0o755)
            target = os.path.join(root, "omafile.portal")
            env = {"PATH": fake, "HOME": root}
            with mock.patch.object(setup, "SYSTEM_PORTAL", target), \
                    mock.patch.object(setup, "ELEVATORS", (("/nonexistent/pkexec", False),)), \
                    mock.patch.dict(os.environ, env, clear=True):
                with self.assertRaises(RuntimeError):
                    setup.install_system_file()
            self.assertFalse(os.path.exists(os.path.join(root, "ran")))

    def test_an_unsafe_plugin_path_is_refused(self):
        with mock.patch.object(setup, "PORTAL_BIN", '/home/me/x"; evil/omafile-portal'):
            with self.assertRaises(RuntimeError):
                setup.service_body()


class EnableTests(unittest.TestCase):
    def setup_env(self, root, pkexec_body):
        fake = os.path.join(root, "bin")
        os.makedirs(fake, exist_ok=True)
        pkexec = os.path.join(fake, "pkexec")
        with open(pkexec, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\n" + pkexec_body)
        os.chmod(pkexec, 0o755)
        self.home = os.path.join(root, "home")
        os.makedirs(self.home, exist_ok=True)
        self.conf = os.path.join(self.home, ".config", "xdg-desktop-portal", "hyprland-portals.conf")
        self.service = os.path.join(self.home, ".local", "share", "dbus-1", "services",
                                    "org.freedesktop.impl.portal.desktop.omafile.service")
        return [mock.patch.object(setup, "SYSTEM_PORTAL", os.path.join(root, "share", "omafile.portal")),
                mock.patch.object(setup, "ELEVATORS", ((pkexec, False),)),
                mock.patch.object(setup, "gi_available", return_value=True),
                mock.patch.object(setup, "reload_services"),
                mock.patch.object(setup, "print", create=True),
                mock.patch.dict(os.environ, {"HOME": self.home, "PATH": "/usr/bin:/bin"}, clear=True)]

    def run_with(self, patches, action):
        for p in patches:
            p.start()
        try:
            return action()
        finally:
            for p in reversed(patches):
                p.stop()

    def test_a_cancelled_install_leaves_no_user_files(self):
        with tempfile.TemporaryDirectory() as root:
            patches = self.setup_env(root, "exit 126\n")
            with self.assertRaises(RuntimeError):
                self.run_with(patches, setup.enable)
            self.assertFalse(os.path.exists(self.service))
            self.assertFalse(os.path.exists(self.conf))
            self.assertFalse(self.run_with(self.setup_env(root, "exit 126\n"), setup.status)["enabled"])

    def test_user_files_are_rolled_back_when_one_cannot_be_written(self):
        with tempfile.TemporaryDirectory() as root:
            patches = self.setup_env(root, "exec \"$@\"\n")
            os.makedirs(os.path.dirname(self.conf))
            original = "[preferred]\ndefault=hyprland;gtk\n"
            with open(self.conf, "w", encoding="utf-8") as f:
                f.write(original)
            real_write = setup.write_text
            conf = self.conf

            def refuse_conf(path, text):
                if path == conf:
                    raise OSError(28, "No space left on device")
                real_write(path, text)

            patches.append(mock.patch.object(setup, "write_text", side_effect=refuse_conf))
            with self.assertRaises(OSError):
                self.run_with(patches, setup.enable)
            self.assertFalse(os.path.exists(self.service))
            with open(self.conf, encoding="utf-8") as f:
                self.assertEqual(f.read(), original)

    def test_enable_writes_the_user_files_once_the_backend_is_installed(self):
        with tempfile.TemporaryDirectory() as root:
            patches = self.setup_env(root, "exec \"$@\"\n")
            self.run_with(patches, setup.enable)
            self.assertTrue(os.path.exists(self.service))
            with open(self.conf, encoding="utf-8") as f:
                self.assertIn("FileChooser=omafile", f.read())
            status = self.run_with(self.setup_env(root, "exec \"$@\"\n"), setup.status)
            self.assertTrue(status["enabled"])
            self.assertTrue(status["systemFile"])


if __name__ == "__main__":
    unittest.main()
