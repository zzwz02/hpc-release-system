"""Isolated diagnostics tests: synthetic responses only, no Jira requests."""

import hashlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import requests

SCRIPTS = (
    Path(__file__).resolve().parents[2] / "deploy/jira-agent/hpc/.agents/skills/"
    "hpc-jira-agent/modules/jira-evidence/skills/jira-issue-manager/scripts"
)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


common = load("_jira_common_diagnostic_test", SCRIPTS / "common.py")
with patch.dict(sys.modules, {"common": common}):
    upload = load("_jira_upload_diagnostic_test", SCRIPTS / "upload_attachment.py")


def response(status, body):
    result = requests.Response()
    result.status_code = status
    result._content = body
    result.encoding = "utf-8"
    return result


class Diagnostics(unittest.TestCase):
    def setUp(self):
        self.network = patch.object(
            requests.sessions.Session, "request", side_effect=AssertionError("No network allowed")
        )
        self.network.start()
        self.addCleanup(self.network.stop)

    def render(self, result):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = common.print_json_response(result)
        return status, stdout.getvalue(), stderr.getvalue()

    def test_http_failures_report_status_without_response_body(self):
        for status in (301, 401, 403, 404, 500):
            with self.subTest(status=status):
                code, out, err = self.render(response(status, b"private-diagnostic-fixture"))
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertIn(f"HTTP {status}", err)
                self.assertNotIn("private-diagnostic-fixture", out + err)

    def test_invalid_json_is_failure_and_body_is_not_echoed(self):
        code, out, err = self.render(response(200, b"private-diagnostic-fixture"))
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("JSON", err)
        self.assertNotIn("private-diagnostic-fixture", out + err)

    def test_success_json_is_preserved(self):
        value = {"id": "42", "fields": {"summary": "fixture"}}
        code, out, err = self.render(response(200, json.dumps(value).encode()))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), value)
        self.assertEqual(err, "")

    def test_empty_success_response_is_preserved(self):
        code, out, err = self.render(response(204, b""))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {"success": True})
        self.assertEqual(err, "")

    def run_upload(self, post, approve=None):
        with tempfile.TemporaryDirectory(prefix="jira-diagnostic-") as temporary:
            path = Path(temporary) / "fixture.txt"
            path.write_bytes(b"fixture attachment")
            argv = [
                "upload_attachment.py",
                "--base-url",
                "https://jira.example.invalid",
                "--issue-id",
                "TEST-1",
                "--file",
                str(path),
            ]
            stdout, stderr = io.StringIO(), io.StringIO()
            with (
                patch.object(sys, "argv", argv),
                patch.object(upload, "read_token", return_value="fixture-token"),
                patch.object(upload, "approve_write", side_effect=approve),
                patch.object(upload.requests, "post", side_effect=post),
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                code = upload.main()
            return code, stdout.getvalue(), stderr.getvalue()

    def test_upload_transport_errors_only_report_bounded_category(self):
        for error, category in [
            (requests.ConnectionError("private-diagnostic-fixture"), "network_error"),
            (requests.Timeout("private-diagnostic-fixture"), "timeout"),
        ]:
            with self.subTest(category=category):
                code, out, err = self.run_upload(error)
                value = json.loads(out)
                self.assertEqual(code, 1)
                self.assertFalse(value["success"])
                self.assertEqual(value["error_code"], category)
                self.assertNotIn("private-diagnostic-fixture", out + err)

    def test_authorized_upload_preserves_bytes_and_redirect_protection(self):
        order = []

        def approve(method, url, payload):
            order.append("approve")
            self.assertEqual(method, "POST")
            self.assertEqual(
                url, "https://jira.example.invalid/rest/api/2/issue/TEST-1/attachments"
            )
            self.assertEqual(
                payload,
                {
                    "filename": "fixture.txt",
                    "sha256": hashlib.sha256(b"fixture attachment").hexdigest(),
                },
            )

        def post(url, **kwargs):
            order.append("send")
            self.assertEqual(order, ["approve", "send"])
            self.assertFalse(kwargs["allow_redirects"])
            self.assertEqual(kwargs["timeout"], 30)
            self.assertEqual(
                kwargs["files"]["file"],
                ("fixture.txt", b"fixture attachment", "application/octet-stream"),
            )
            return response(201, b"[]")

        code, out, err = self.run_upload(post, approve)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["data"]["issue_id"], "TEST-1")
        self.assertEqual(err, "")
        self.assertEqual(order, ["approve", "send"])

    def test_upload_requires_approval_before_transport(self):
        def no_send(*args, **kwargs):
            self.fail("Transport must not run without approval")

        with self.assertRaisesRegex(RuntimeError, "fixture approval denied"):
            self.run_upload(no_send, RuntimeError("fixture approval denied"))

    def test_upload_http_error_does_not_echo_body(self):
        code, out, err = self.run_upload(
            lambda *args, **kwargs: response(403, b"private-diagnostic-fixture")
        )
        self.assertEqual(code, 1)
        self.assertIn("HTTP 403", json.loads(out)["error"])
        self.assertNotIn("private-diagnostic-fixture", out + err)


if __name__ == "__main__":
    unittest.main(verbosity=2)
