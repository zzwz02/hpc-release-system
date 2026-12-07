"""Markdown fence and guide rendering tests (backfilled from test_core.py)."""

from __future__ import annotations

from app.modules.release_lifecycle.apps import catalog_service
from app.modules.release_lifecycle.artifacts import service as artifact_service
from app.modules.release_lifecycle.artifacts.domain import markdown
from tests.conftest import (
    close_qa,
    make_app_info,
    seed_app,
    seed_cycle,
    seed_legacy_qa,
    seed_signup,
)


def _guide_row(
    *,
    official_name: str = "TestApp",
    description: str = "desc",
    version: str = "1.0",
    official_url: str = "",
    doc: dict | None = None,
    test_docs: list[dict] | None = None,
    tests: list[dict] | None = None,
    known_issues: str = "",
) -> dict:
    return {
        "app": {
            "id": "testapp",
            "official_name": official_name,
            "description": description,
            "official_url": official_url,
            "doc": doc or {},
            "test_docs": test_docs or [],
        },
        "version": version,
        "summary": {"tests": tests or []},
        "known_issues": known_issues,
    }


def test_render_guide_preserves_owner_markdown_without_shell_fence() -> None:
    row = _guide_row(
        doc={
            "intro": "intro",
            "image_usage": "镜像说明\n\n```bash\ndocker run app\n```",
            "binary_usage": "- 下载二进制包\n- 运行 `app --help`",
            "env_setup": "export APP_HOME=/opt/app",
        }
    )
    out = artifact_service._render_guide("Guide", [row])
    assert "```bash\ndocker run app\n```" in out
    assert "- 下载二进制包\n- 运行 `app --help`" in out
    assert "export APP_HOME=/opt/app" in out
    assert "```shell" not in out


def test_render_guide_places_all_fences_on_new_lines_and_keeps_list_indent() -> None:
    row = _guide_row(
        doc={
            "intro": "intro",
            "image_usage": "镜像说明```bash\ndocker run app\n  ```",
            "binary_usage": "运行前检查 ```text\napp --help\n```",
            "env_setup": "export APP_HOME=/opt/app",
            "limitations": "限制说明```text\nknown issue\n```",
        },
        test_docs=[
            {
                "path": "sanity",
                "dataset": "d",
                "content": "c",
                "result_view": "r",
                "pass_criteria": "p",
            }
        ],
        tests=[{"path": "sanity", "command": "app --version"}],
    )
    out = artifact_service._render_guide("Guide", [row])
    assert "镜像说明\n```bash\n" in out
    assert "运行前检查\n```text\n" in out
    assert "限制说明\n```text\n" in out
    assert (
        "- sanity\n"
        "  - 测试内容：\n"
        "    >c\n"
        "  - 测试命令：`app --version`\n"
        "  - 测试数据集：\n"
        "    >d\n"
    ) in out
    assert "  - 通过标准：\n    >p\n\n" in out
    assert "```shell\napp --version" not in out

    positions = []
    start = 0
    while True:
        idx = out.find("```", start)
        if idx < 0:
            break
        positions.append(idx)
        start = idx + 3
    assert positions
    for idx in positions:
        line_start = out.rfind("\n", 0, idx) + 1
        assert out[line_start:idx].strip() == ""


def test_markdown_fences_on_new_lines_preserves_nested_list_after_code_block() -> None:
    source = "- a\n  - b ```text\n  ddd\n  ```\n  - e"
    out = markdown.markdown_fences_on_new_lines(source)
    assert out == "- a\n  - b\n  ```text\n  ddd\n  ```\n  - e"


def test_markdown_fences_on_new_lines_preserves_blockquote_fences() -> None:
    source = "  - 结果查看：\n    >```text\n    >abc\n    >```\n  - 通过标准：\n    >p"
    out = markdown.markdown_fences_on_new_lines(source)
    assert out == source


def test_markdown_fences_on_new_lines_indents_code_body_with_moved_fence() -> None:
    source = "- a\n  - b ```text\naaa\n   bbb\n```\n  - e"
    out = markdown.markdown_fences_on_new_lines(source)
    assert out == "- a\n  - b\n  ```text\n  aaa\n     bbb\n  ```\n  - e"


def test_indented_code_block_indents_multiline_command() -> None:
    out = markdown.code_block("line1\nline2", indent="  ")
    assert out == "  ```shell\n  line1\n  line2\n  ```\n\n"


def test_render_guide_orders_test_content_before_command() -> None:
    row = _guide_row(
        doc={"intro": "intro"},
        test_docs=[
            {
                "path": "sanity",
                "dataset": "d",
                "content": "c",
                "result_view": "r",
                "pass_criteria": "p",
            }
        ],
        tests=[{"path": "sanity", "command": "line1\nline2 `quoted`"}],
    )
    out = artifact_service._render_guide("Guide", [row])
    assert (
        "- sanity\n"
        "  - 测试内容：\n"
        "    >c\n"
        "  - 测试命令：`` line1 line2 `quoted` ``\n"
        "  - 测试数据集：\n"
        "    >d\n"
    ) in out


def test_render_guide_indents_multiline_test_doc_fields() -> None:
    row = _guide_row(
        doc={"intro": "intro"},
        test_docs=[
            {
                "path": "si16_pw",
                "dataset": "amber20_benchmark_suite 数据集。\nsss\nccc",
                "content": "bbb\n\nbbb\n\nbbb",
                "result_view": "```text\nabc\n```",
                "pass_criteria": "aaa_bbb\nccc",
            }
        ],
        tests=[{"path": "si16_pw", "command": "app --version"}],
    )
    out = artifact_service._render_guide("Guide", [row])
    assert (
        "  - 测试内容：\n    >bbb\n    >\n    >bbb\n    >\n    >bbb\n"
        "  - 测试命令：`app --version`\n"
        "  - 测试数据集：\n    >amber20_benchmark_suite 数据集。\n    >sss\n    >ccc\n"
        "  - 结果查看：\n    >```text\n    >abc\n    >```\n"
        "  - 通过标准：\n    >aaa_bbb\n    >ccc\n\n"
    ) in out


def test_render_guide_includes_official_url_and_excludes_stopped_apps(temp_db) -> None:
    conn = temp_db
    seed_app(
        conn,
        "manual_app",
        official_name="ManualApp",
        doc_target="manual",
        app_info=make_app_info(app_name="manual_app", app_version="1.0"),
    )
    seed_app(
        conn,
        "stopped_app",
        official_name="StoppedApp",
        doc_target="manual",
        cicd_status="stopped",
        app_info=make_app_info(app_name="stopped_app", app_version="1.0"),
    )
    catalog_service.update_profile(
        conn,
        "manual_app",
        {"official_url": "https://manual.example.org"},
        user="rm",
        role="RM",
    )
    rel1 = seed_cycle(conn, name="2099-01")
    seed_signup(conn, rel1, "manual_app", target_version="1.0")
    seed_legacy_qa(
        conn,
        rel1,
        [{"app_id": "manual_app", "status": "qa_passed", "issue_note": ""}],
    )
    close_qa(conn, rel1)
    artifacts = artifact_service.generate_artifacts(conn, rel1, user="rm", role="RM")
    assert "https://manual.example.org" in artifacts["manual"]
    assert "ManualApp" in artifacts["manual"]
    assert "StoppedApp" not in artifacts["manual"]
