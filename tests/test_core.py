import json
import tempfile
import unittest
from pathlib import Path

from repopilot.core import command_risk, detect_project, make_plan, parse_github_url


class CoreTests(unittest.TestCase):
    def test_url_validation(self):
        repo = parse_github_url("https://github.com/openai/example.git")
        self.assertEqual(repo.url, "https://github.com/openai/example.git")
        with self.assertRaises(Exception):
            parse_github_url("https://github.com/openai/example/issues/1")
        with self.assertRaises(Exception):
            parse_github_url("https://gitlab.com/openai/example")

    def test_node_detection_and_lock_conflict(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "package.json").write_text(json.dumps({"scripts": {"dev": "vite"}}), encoding="utf-8")
            (root / "package-lock.json").write_text("{}", encoding="utf-8")
            detection = detect_project(root)
            self.assertEqual(detection.package_manager, "npm")
            self.assertEqual(detection.start_command, ["npm", "run", "dev"])
            plan = make_plan(parse_github_url("https://github.com/a/b"), root, detection, False)
            self.assertIn(["npm", "ci"], plan.commands)

    def test_node_without_lock_defaults_to_npm(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "package.json").write_text("{}", encoding="utf-8")
            detection = detect_project(root)
            self.assertEqual(detection.package_manager, "npm")
            self.assertFalse(make_plan(parse_github_url("https://github.com/a/b"), root, detection, False).blocked)

    def test_conflicting_lockfiles_are_blocked(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "package.json").write_text("{}", encoding="utf-8")
            (root / "package-lock.json").write_text("{}", encoding="utf-8")
            (root / "yarn.lock").write_text("", encoding="utf-8")
            detection = detect_project(root)
            self.assertIsNone(detection.package_manager)
            self.assertTrue(make_plan(parse_github_url("https://github.com/a/b"), root, detection, False).blocked)

    def test_python_isolated_environment_plan(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "requirements.txt").write_text("requests\n", encoding="utf-8")
            detection = detect_project(root)
            plan = make_plan(parse_github_url("https://github.com/a/b"), root, detection, False)
            self.assertTrue(any("venv" in part for command in plan.commands for part in command))

    def test_dangerous_commands_block(self):
        self.assertEqual(command_risk(["sudo", "rm", "-rf", "/"]), "BLOCKED")
        self.assertEqual(command_risk(["npm", "ci"]), "REVIEW")


if __name__ == "__main__":
    unittest.main()
