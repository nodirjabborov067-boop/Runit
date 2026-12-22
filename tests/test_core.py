import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runit.core import DetectionError, choose_host_port, inspect


class DetectionTests(unittest.TestCase):
    def test_python_detects_flask_and_runtime(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / ".python-version").write_text("3.11.8\n")
            (root / "requirements.txt").write_text("Flask==3.0.0\n")
            (root / "app.py").write_text("from flask import Flask\napp = Flask(__name__)\n")
            plan = inspect(root)
            self.assertEqual(plan.language, "Python")
            self.assertEqual(plan.runtime, "3.11")
            self.assertIn("--host 0.0.0.0", plan.start)
            self.assertEqual(plan.port, 5000)

    def test_node_detects_build_and_lockfile(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "package.json").write_text(json.dumps({"scripts": {"build": "tsc", "start": "node dist/app.js"}, "engines": {"node": ">=20"}, "dependencies": {"express": "1"}}))
            (root / "package-lock.json").write_text("{}")
            plan = inspect(root)
            self.assertEqual(plan.package_manager, "npm")
            self.assertEqual(plan.install, "npm ci")
            self.assertEqual(plan.build, "npm run build")
            self.assertEqual(plan.port, 3000)

    def test_env_values_are_names_only(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "app.py").write_text("print('ok')")
            (root / "requirements.txt").write_text("")
            (root / ".env.example").write_text("TOKEN=sample-value\ninvalid-key=x\n# comment\nexport DB_URL=\n")
            (root / ".env").write_text("TOKEN=real-secret\n")
            plan = inspect(root)
            self.assertEqual(plan.env, {"TOKEN": "sample-value", "DB_URL": ""})
            self.assertNotIn("real-secret", repr(plan))
            self.assertTrue(any("host .env" in item for item in plan.warnings))

    def test_missing_start_fails_explicitly(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "package.json").write_text('{"scripts":{}}')
            with self.assertRaisesRegex(DetectionError, "No start command"):
                inspect(Path(folder))

    def test_invalid_node_json_is_clear(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "package.json").write_text("{")
            with self.assertRaisesRegex(DetectionError, "invalid"):
                inspect(root)

    def test_symlink_manifest_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as other:
            root, outside = Path(folder), Path(other)
            (outside / "requirements.txt").write_text("secret-package")
            (root / "requirements.txt").symlink_to(outside / "requirements.txt")
            (root / "app.py").write_text("print('ok')")
            with self.assertRaisesRegex(DetectionError, "symlink"):
                inspect(root)

    def test_busy_port_uses_an_available_alternative(self):
        with patch("runit.core.socket.socket") as factory:
            sock = factory.return_value.__enter__.return_value
            sock.bind.side_effect = [OSError("busy"), None]
            sock.getsockname.return_value = ("127.0.0.1", 49152)
            port, message = choose_host_port(8080)
            self.assertEqual(port, 49152)
            self.assertIn("occupied", message)


if __name__ == "__main__":
    unittest.main()
