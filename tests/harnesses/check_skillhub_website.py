"""Exercise a website-only artifact using original source tests and local fixtures."""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--report-dir", type=Path, required=True)
    args = parser.parse_args()
    package = args.package.resolve()
    source = (
        Path(__file__).resolve().parents[2] / "deploy/jira-agent/hpc/.agents/skills/hpc-jira-agent"
    )
    test_path = source / "modules/jira-evidence/tests/test_load_issue_offline.py"
    spec = importlib.util.spec_from_file_location("original_source_loader_tests", test_path)
    original = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(original)
    script = package / "modules/jira-evidence/scripts/load_issue.py"
    full_only = {
        "test_auto_uses_jira_when_issue_markdown_is_absent",
        "test_hybrid_keeps_api_primary_and_records_differences",
        "test_hybrid_falls_back_to_local_when_api_is_unavailable",
    }
    names = [
        name
        for name in unittest.defaultTestLoader.getTestCaseNames(original.LoadIssue)
        if name not in full_only
    ]

    class WebsiteModes(original.LoadIssue):
        def test_unavailable_rest_modes_fail_before_network_access(self):
            for mode in ("jira", "hybrid", "auto"):
                if mode == "auto":
                    (self.bundle / "issue.md").unlink()
                with self.subTest(mode=mode):
                    packet = self.runcli(mode)
                    self.assertFalse(packet["success"])
                    self.assertEqual(packet["error_code"], "jira_client_not_packaged")
                    self.assertEqual(self.server.calls, [])

    class TraceEntryPoints(unittest.TestCase):
        def run_help(self, name):
            entry = package / "modules/problem-analysis/skills/trace-report/scripts" / name
            result = subprocess.run(
                [sys.executable, "-B", str(entry), "--help"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("usage:", result.stdout)

        def test_environment_entry_imports_and_parses_help(self):
            self.run_help("trace_report_env.py")

        def test_pipeline_entry_imports_and_parses_help(self):
            self.run_help("trace_profile_pipeline.py")

    suite = unittest.TestSuite(original.LoadIssue(name) for name in names)
    suite.addTest(WebsiteModes("test_unavailable_rest_modes_fail_before_network_access"))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(TraceEntryPoints))
    log = io.StringIO()
    with (
        patch.object(original, "SCRIPT", script),
        contextlib.redirect_stdout(log),
        contextlib.redirect_stderr(log),
    ):
        result = unittest.TextTestRunner(stream=log, verbosity=2).run(suite)
    args.report_dir.mkdir(parents=True, exist_ok=True)
    (args.report_dir / "website-tests.log").write_text(log.getvalue())
    record = {
        "run": result.testsRun,
        "passed": result.wasSuccessful(),
        "failures": len(result.failures),
        "errors": len(result.errors),
        "skipped": len(result.skipped),
        "original_source_cases_reused": names,
        "full_package_only_cases": sorted(full_only),
        "scope": "Temporary local Jira fixtures and a loopback HTTP request trap; real CLI help/"
        "import checks only for trace, no GPU profiling or company Jira calls.",
    }
    (args.report_dir / "website-tests.json").write_text(json.dumps(record, indent=2) + "\n")
    print(json.dumps(record, indent=2))
    if not result.wasSuccessful():
        print(log.getvalue())
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
