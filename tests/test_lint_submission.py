#!/usr/bin/env python3
"""Temporary-package tests for lint_submission.py."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINT = ROOT / "scripts" / "lint_submission.py"
SKILL = "---\nname: test-skill\ndescription: Test package validation.\n---\n# Test\n"
SUBMISSION = "# Submission\n\n## 好任务\nTask.\n\n## 好作品\nDesign.\n\n## 好效果\nValidation.\n"


class LintSubmissionTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="series-lint-test-")
        self.root = Path(self.temporary.name)
        (self.root / "SKILL.md").write_text(SKILL, encoding="utf-8")
        (self.root / "SUBMISSION.md").write_text(SUBMISSION, encoding="utf-8")
        (self.root / "GITHUB_URL.txt").write_text(
            "https://github.com/example/series-skill\nSKILL.md\n", encoding="utf-8"
        )

    def tearDown(self):
        self.temporary.cleanup()

    def run_lint(self, require_github=True):
        command = [sys.executable, str(LINT), str(self.root)]
        if require_github:
            command.append("--require-github")
        process = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            report = json.loads(process.stdout)
        except json.JSONDecodeError:
            self.fail("lint did not emit JSON; stderr={}; stdout={}".format(process.stderr, process.stdout))
        return process.returncode, report

    def test_valid_package_passes(self):
        code, report = self.run_lint()
        self.assertEqual(0, code, report)
        self.assertEqual("pass", report["status"])

    def test_binary_type_and_missing_github_fail(self):
        (self.root / "preview.png").write_bytes(b"not-a-real-png")
        (self.root / "GITHUB_URL.txt").unlink()
        code, report = self.run_lint()
        self.assertEqual(1, code)
        joined = "\n".join(report["errors"])
        self.assertIn("file type is not allowed", joined)
        self.assertIn("missing root GITHUB_URL.txt", joined)

    def test_high_confidence_credential_pattern_fails(self):
        (self.root / "notes.txt").write_text("token=" + "asp_" + "abcdefghijklmnop1234\n", encoding="utf-8")
        code, report = self.run_lint()
        self.assertEqual(1, code)
        self.assertTrue(any("possible credential" in error for error in report["errors"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
