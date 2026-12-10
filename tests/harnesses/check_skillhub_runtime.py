"""Check all main loader modes and minimal shared fixes using local fixtures."""

import argparse
import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--package", required=True, type=Path)
parser.add_argument("--report-dir", required=True, type=Path)
args = parser.parse_args()
PACKAGE = args.package.resolve()
REV = args.report_dir.resolve()
REV.mkdir(parents=True, exist_ok=True)
LOADER = PACKAGE / "modules/jira-evidence/scripts/load_issue.py"
TRACE = PACKAGE / "modules/problem-analysis/skills/trace-report/scripts"
sys.path.insert(0, str(TRACE))


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


original_tests = module(
    "original_local_loader_tests",
    PACKAGE / "modules/jira-evidence/tests/test_load_issue_offline.py",
)
trace = module("revised_trace_report_env", TRACE / "trace_report_env.py")


class BoundedGpuWait(unittest.TestCase):
    def test_hung_gpu_probe_is_actually_terminated(self):
        started = time.monotonic()
        command = [sys.executable, "-c", "import time; time.sleep(5)"]
        with (
            patch.object(trace, "target_test_command", return_value=command),
            patch.object(trace, "target_process_env", return_value=None),
        ):
            with self.assertRaisesRegex(trace.ConfigError, "timed out during inventory"):
                trace._free_gpu_ids({}, time.monotonic() + 0.2)
        self.assertLess(time.monotonic() - started, 1.5)

    def test_all_busy_stops_at_shared_deadline(self):
        clock = [0.0]

        def sleep(seconds):
            clock[0] += seconds

        with (
            patch.object(trace.time, "monotonic", side_effect=lambda: clock[0]),
            patch.object(trace.time, "sleep", side_effect=sleep),
            patch.object(trace, "_free_gpu_ids", return_value=[]) as probe,
        ):
            with self.assertRaisesRegex(trace.ConfigError, "timed out after 1 seconds"):
                trace._select_collect_device(
                    {"MACA_VISIBLE_DEVICES": "-1", "AUTO_SELECT_DEVICE_TIMEOUT_SECONDS": "1"}
                )
            self.assertEqual(probe.call_count, 1)
            self.assertEqual(clock[0], 1)

    def test_available_gpu_is_still_selected(self):
        config = {"MACA_VISIBLE_DEVICES": "-1", "AUTO_SELECT_DEVICE_TIMEOUT_SECONDS": "1"}
        with patch.object(trace, "_free_gpu_ids", return_value=[2]):
            self.assertEqual(trace._select_collect_device(config), ("-1", "2", True))
        self.assertEqual(config["MACA_VISIBLE_DEVICES"], "2")

    def test_explicit_gpu_does_not_probe(self):
        with patch.object(trace, "_free_gpu_ids") as probe:
            self.assertEqual(
                trace._select_collect_device({"MACA_VISIBLE_DEVICES": "0"}), ("0", "0", False)
            )
            probe.assert_not_called()

    def test_each_probe_consumes_remaining_time(self):
        outputs = [
            "Attached GPUs : 2",
            "| 0 123 busy",
            "GPU#0\nvram usage : 10%\nGPU#1\nvram usage : 0%",
        ]
        with (
            patch.object(trace.time, "monotonic", side_effect=[1.0, 2.0, 3.0]),
            patch.object(trace, "target_test_command", side_effect=lambda cfg, argv: argv),
            patch.object(trace, "target_process_env", return_value=None),
            patch.object(
                trace,
                "run_checked",
                side_effect=[subprocess.CompletedProcess([], 0, s, "") for s in outputs],
            ) as run,
        ):
            self.assertEqual(trace._free_gpu_ids({}, 4.0), [1])
            self.assertEqual([c.kwargs["timeout"] for c in run.call_args_list], [3.0, 2.0, 1.0])


class RestrictedCleanup(unittest.TestCase):
    def test_cleanup_only_unlinks_its_two_outputs_and_keeps_unknown_entries(self):
        source = (TRACE / "install_cycle_trace_pydpg_bulk.sh").read_text()
        function = re.search(r"^cleanup\(\) \{\n.*?^\}", source, re.M | re.S)[0]
        with tempfile.TemporaryDirectory(prefix="skillhub-cleanup-test-") as tmp:
            root = Path(tmp)
            outside = root / "outside"
            outside.mkdir()
            sentinel = outside / "sentinel"
            sentinel.write_text("keep")
            for unexpected in (False, True):
                work = root / ("extra" if unexpected else "normal")
                work.mkdir()
                (work / "pydpg_bulk.cpp").write_text("source")
                (work / "pydpg_bulk.so").symlink_to(sentinel)
                if unexpected:
                    (work / "keep-subdirectory").mkdir()
                    (work / "keep-subdirectory/data").write_text("keep")
                script = "log() { :; }\n" + function + "\ncleanup\n"
                result = subprocess.run(
                    ["bash", "-eu", "-c", script],
                    env={**os.environ, "WORKDIR": str(work)},
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                self.assertEqual(result.returncode, 0)
                self.assertEqual(sentinel.read_text(), "keep")
                self.assertEqual(work.exists(), unexpected)
                if unexpected:
                    self.assertEqual((work / "keep-subdirectory/data").read_text(), "keep")
                    self.assertFalse((work / "pydpg_bulk.cpp").exists())
            alias = root / "symlink-workdir"
            alias.symlink_to(outside, target_is_directory=True)
            subprocess.run(
                ["bash", "-eu", "-c", script],
                env={**os.environ, "WORKDIR": str(alias)},
                check=True,
                capture_output=True,
                timeout=5,
            )
            self.assertEqual(sentinel.read_text(), "keep")


suite = unittest.TestSuite()
suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(original_tests.LoadIssue))
for cls in (BoundedGpuWait, RestrictedCleanup):
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(cls))
log = io.StringIO()
with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
    result = unittest.TextTestRunner(stream=log, verbosity=2).run(suite)
(REV / "behavior-tests.log").write_text(log.getvalue())
record = {
    "run": result.testsRun,
    "passed": result.wasSuccessful(),
    "failures": len(result.failures),
    "errors": len(result.errors),
    "skipped": len(result.skipped),
    "upstream_loader_modes": ["local", "auto", "jira", "hybrid"],
    "scope": "Synthetic local workspace, loopback request trap and local subprocess timeout; no "
    "company service or GPU accessed.",
}
(REV / "behavior-tests.json").write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n")
print(json.dumps(record, indent=2))
if not result.wasSuccessful():
    print(log.getvalue())
sys.exit(0 if result.wasSuccessful() else 1)
