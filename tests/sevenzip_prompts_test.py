import io
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import sevenzip as z


class PasswordPrompts(unittest.TestCase):
    def test_password_prompt_variants_identify_and_mark_protected_archives(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "encrypted.7z"
            archive.touch()
            for prompt in ("Enter password:", "Enter password (will not be echoed):"):
                with self.subTest(prompt=prompt):
                    script = "import sys; sys.stdout.write(sys.argv[1]); sys.stdout.flush(); sys.exit(2)"
                    self.assertEqual(z.run(sys.executable, ["-c", script, prompt], threading.Event(), header_only=True), "archive")
                    data = ("Type = 7z\n" + prompt + "\n----------\nPath = protected.txt\nSize = 1\n\n").encode()
                    with patch.object(z, "run", side_effect=lambda *args, **kw: kw["consume"](io.BytesIO(data))):
                        self.assertTrue(z.listing("7z", archive, threading.Event(), password="test-only")[-1])
