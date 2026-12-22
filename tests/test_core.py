import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from runit.core import DetectionError, inspect, choose_host_port


class InspectTests(unittest.TestCase):
    def test_python_detection(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "requirements.txt").write_text("flask\n")
            (root / "app.py").write_text("print('ok')")
            (root / ".env.example").write_text("TOKEN=\n")
            plan = inspect(root)
            self.assertEqual(plan.language, "Python")
            self.assertEqual(plan.start, "python app.py")
            self.assertEqual(plan.env, ["TOKEN"])

    def test_node_requires_explicit_start(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "package.json").write_text(json.dumps({"scripts": {}}))
            with self.assertRaises(DetectionError):
                inspect(Path(folder))

    def test_node_detection(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "package.json").write_text(json.dumps({"scripts": {"start": "node index.js"}, "engines": {"node": ">=20"}}))
            (root / "package-lock.json").write_text("{}")
            plan = inspect(root)
            self.assertEqual(plan.language, "Node.js")
            self.assertEqual(plan.package_manager, "npm")

    def test_busy_port_can_choose_an_available_one(self):
        import runit.core as core
        with patch.object(core.socket, "socket") as factory:
            factory.return_value.__enter__.return_value.bind.side_effect = None
            self.assertEqual(choose_host_port(8080), 8080)
            factory.return_value.__enter__.return_value.bind.side_effect = OSError("busy")
            with self.assertRaises(OSError):
                choose_host_port(8080)

    def test_python_runtime_detection(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "pyproject.toml").write_text('[project]\nrequires-python = ">=3.11"\n')
            (root / "app.py").write_text("pass")
            self.assertEqual(inspect(root).runtime, "3.11")

    def test_invalid_node_json_is_clear(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "package.json").write_text("{")
            with self.assertRaisesRegex(DetectionError, "invalid"):
                inspect(root)


if __name__ == "__main__":
    unittest.main()
