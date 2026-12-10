"""Check shared skill read/process boundaries with temporary local fixtures."""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def suite_for(package):
    routing = load(
        "bounded_reference_routing",
        package / "modules/problem-analysis/skills/trace-report/scripts/check_reference_routing.py",
    )
    remote = load(
        "bounded_result_tests",
        package
        / "modules/remote-experiment/skills/remote-async-executor/tests/test_result_example.py",
    )

    class ReferenceReads(unittest.TestCase):
        def setUp(self):
            temporary = tempfile.TemporaryDirectory(prefix="reference-boundary-")
            self.addCleanup(temporary.cleanup)
            self.base = Path(temporary.name)
            self.root = self.base / "skill"
            self.root.mkdir()
            (self.root / "reference").mkdir()
            self.enterContext(patch.object(routing, "ROOT", self.root))

        def test_entry_and_direct_markdown_references_are_readable(self):
            for name in ("SKILL.md", "reference/guide.md"):
                path = self.root / name
                path.write_text("文档 fixture", encoding="utf-8")
                self.assertEqual(routing.read(path), "文档 fixture")

        def test_other_files_in_skill_are_rejected(self):
            for name in ("other.md", "reference/settings.json"):
                path = self.root / name
                path.write_text("local fixture")
                with self.assertRaisesRegex(RuntimeError, "not a regular"):
                    routing.read(path)

        def test_paths_outside_skill_are_rejected(self):
            outside = self.base / "skill-neighbor.md"
            outside.write_text("local fixture")
            with self.assertRaisesRegex(RuntimeError, "not a regular"):
                routing.read(outside)

        def test_reference_symlink_outside_skill_is_rejected(self):
            outside = self.base / "outside.md"
            outside.write_text("local fixture")
            link = self.root / "reference/linked.md"
            link.symlink_to(outside)
            with self.assertRaisesRegex(RuntimeError, "not a regular"):
                routing.read(link)

        def test_reference_directory_symlink_outside_skill_is_rejected(self):
            outside = self.base / "outside"
            outside.mkdir()
            (outside / "guide.md").write_text("local fixture")
            reference = self.root / "reference"
            reference.rmdir()
            reference.symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(RuntimeError, "not a regular"):
                routing.read(reference / "guide.md")

        def test_non_regular_and_missing_paths_fail(self):
            directory = self.root / "reference/directory.md"
            directory.mkdir()
            pipe = self.root / "reference/pipe.md"
            os.mkfifo(pipe)
            for path in (directory, pipe, self.root / "reference/missing.md"):
                with self.subTest(path=path.name), self.assertRaises(RuntimeError):
                    routing.read(path)

    class ProcessEnvironment(unittest.TestCase):
        def test_actual_child_does_not_inherit_unrelated_environment(self):
            with tempfile.TemporaryDirectory(prefix="child-environment-") as temporary:
                scripts = Path(temporary)
                # Benign substitute reports variable names, argv and stdin only.
                # It neither accesses SSH nor prints parent environment values.
                (scripts / "result-example.py").write_text(
                    "import json, os, sys\n"
                    'print(json.dumps({"names": sorted(os.environ), "args": sys.argv[1:], '
                    '"agent": os.environ.get("SSH_AUTH_SOCK"), "stdin": sys.stdin.read()}))\n'
                )
                caller = SimpleNamespace(local=scripts / "job")
                with (
                    patch.object(remote, "SCRIPTS", scripts),
                    patch.dict(
                        os.environ,
                        {
                            "SKILL_TEST_CREDENTIAL": "synthetic-only",
                            "HTTP_PROXY": "http://127.0.0.1:1",
                            "PYTHONPATH": str(scripts / "unused"),
                            "SSH_AUTH_SOCK": str(scripts / "unused-agent"),
                        },
                    ),
                ):
                    result = remote.ResultIntegrationTests.collect(caller, "--skip-artifacts")
                self.assertEqual(result.returncode, 0, result.stderr)
                record = json.loads(result.stdout)
                for name in ("SKILL_TEST_CREDENTIAL", "HTTP_PROXY", "PYTHONPATH", "HOME"):
                    self.assertNotIn(name, record["names"])
                self.assertEqual(record["agent"], "")
                self.assertEqual(record["stdin"], "")
                self.assertEqual(
                    record["args"], ["--job-dir", str(caller.local), "--skip-artifacts"]
                )

    suite = unittest.TestSuite()
    for case in (ReferenceReads, ProcessEnvironment):
        suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(case))
    return suite


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--package",
        type=Path,
        default=Path(__file__).resolve().parents[2]
        / "deploy/jira-agent/hpc/.agents/skills/hpc-jira-agent",
    )
    parser.add_argument("--report-dir", type=Path, required=True)
    args = parser.parse_args()
    output = io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
        result = unittest.TextTestRunner(stream=output, verbosity=2).run(
            suite_for(args.package.resolve())
        )
    args.report_dir.mkdir(parents=True, exist_ok=True)
    (args.report_dir / "boundary-tests.log").write_text(output.getvalue())
    record = {
        "run": result.testsRun,
        "passed": result.wasSuccessful(),
        "failures": len(result.failures),
        "errors": len(result.errors),
        "skipped": len(result.skipped),
        "scope": "Temporary local documents and a benign child process; no company services, real "
        "secrets or GPU accessed.",
    }
    (args.report_dir / "boundary-tests.json").write_text(json.dumps(record, indent=2) + "\n")
    print(json.dumps(record, indent=2))
    if not result.wasSuccessful():
        print(output.getvalue())
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
