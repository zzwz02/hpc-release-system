"""Version worksheet -> QA Excel -> live validation -> saved report."""

from __future__ import annotations

import base64
import io
import json
from copy import deepcopy

import httpx
import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.core.api.errors import ApiError
from app.integrations import gerrit, harbor
from app.main import create_app
from app.modules.platform.public import get_db, require_login
from app.modules.release_lifecycle.entries import service as cycle_service
from app.modules.release_lifecycle.qa import commands_service as qa_commands_service
from app.modules.release_lifecycle.qa import results_service as qa_results_service
from app.modules.release_lifecycle.qa.domain import qa_results
from app.modules.release_lifecycle.qa.domain.test_platforms import release_tests
from tests.conftest import seed_app, seed_cycle, seed_signup, store_app_info
from tests.release_lifecycle.test_image_lookup import DIGEST, IMAGE, TAGS
from tests.release_lifecycle.test_qa_results import live as live
from tests.release_lifecycle.test_qa_results import report_release

TAGGED_IMAGE = IMAGE.replace("@", ":" + TAGS[2] + "@")


@pytest.fixture()
def scope(temp_db, live, monkeypatch):
    release_id = seed_cycle(temp_db, name="3.10.1")
    seed_signup(temp_db, release_id, "testapp")
    state = {"versions": ["3.10.1.2"], "missing": False}

    def listing(project, repository, version):
        assert not temp_db.in_transaction
        if repository != "abacus-maca" or state["missing"]:
            return []
        return [
            {
                "digest": DIGEST,
                "tags": [
                    {"name": tag.replace("3.10.1.2", item)}
                    for item in state["versions"]
                    for tag in TAGS
                ],
            }
        ]

    monkeypatch.setattr(harbor, "list_artifacts", listing)
    return release_id, state


def missing_image(row):
    return any(
        "<hpc_version>" in image for image in qa_results.docker_images(row["website_docker_cmd"])
    )


def filled_row(temp_db, scope):
    result = qa_commands_service.query(temp_db, release_id=scope[0], hpc_version="3.10.1.2")
    row = next(row for row in result["rows"] if not missing_image(row))
    return {
        **row,
        "qa_digest": IMAGE,
        "qa_docker_cmd": row["website_docker_cmd"],
        "qa_result": 0,
        "qa_env": "C500_server_1",
        "qa_status": "pass",
        "qa_comment": "中文备注\n第二行",
    }


def upload(conn, rows, *, columns=None):
    book = Workbook()
    sheet = book.active
    columns = qa_results.WORKSHEET_COLUMNS if columns is None else columns
    sheet.append(columns)
    for row in rows:
        sheet.append([row.get(column, "") for column in columns])
    env = book.create_sheet("C500_server_1")
    env.merge_cells("A1:C3")
    env["A1"] = "原样保留"
    env["B8"] = "=1+2"
    content = io.BytesIO()
    book.save(content)
    payload = content.getvalue()
    result = qa_results_service.upload(
        conn,
        content_b64=base64.b64encode(payload).decode(),
        filename="report.xlsx",
        user="qa",
        role="QA",
        release_id=report_release(conn),
    )
    return result, payload


def test_exact_version_preserves_missing_builds_and_all_qa_cells_blank(temp_db, scope):
    result = qa_commands_service.query(temp_db, release_id=scope[0], hpc_version="3.10.1.2")
    assert result["columns"] == qa_results.WORKSHEET_COLUMNS
    assert list(result["rows"][0]) == result["columns"]
    real = [row for row in result["rows"] if not missing_image(row)]
    assert len(real) == 3
    assert [(row["test_name"], row["GPU"]) for row in real] == [
        ("nested.daily", "C500"),
        ("sanity", "C500"),
        ("sanity", "X201"),
    ]
    assert all(TAGGED_IMAGE in row["website_docker_cmd"] for row in real)
    assert any(row["arch"] == "arm" and missing_image(row) for row in result["rows"])
    assert any(row["OS"] == "ubuntu24.04" and missing_image(row) for row in result["rows"])
    for row in result["rows"]:
        assert row["hpc_version"] == "3.10.1.2"
        assert all(row[column] == "" for column in qa_results.WORKSHEET_QA_COLUMNS)


@pytest.mark.parametrize("requested", ["3.10.1.2", "latest"])
def test_version_queries_only_read_maca_and_ignore_newer_hpcc_images(
    temp_db, scope, monkeypatch, requested
):
    original = harbor.list_artifacts
    visited = []

    def listing(project, repository, version):
        visited.append(repository)
        if repository.endswith(("-hpcc", "-hpcc-dbg")):
            return [
                {
                    "digest": DIGEST,
                    "tags": [{"name": tag.replace("3.10.1.2", "3.10.1.99")} for tag in TAGS],
                }
            ]
        return original(project, repository, version)

    monkeypatch.setattr(harbor, "list_artifacts", listing)
    result = qa_commands_service.query(temp_db, release_id=scope[0], hpc_version=requested)
    assert result["hpc_version"] == requested
    assert result["hpc_versions"] == ["3.10.1.2"]
    assert set(visited) == {"abacus-maca", "abacus-maca-dbg"}
    assert not result["errors"]
    assert any(TAGGED_IMAGE in row["website_docker_cmd"] for row in result["rows"])


@pytest.mark.parametrize("requested", ["3.10.1.2", "latest"])
def test_hpcc_only_artifact_cannot_fill_a_missing_maca_image(
    temp_db, scope, monkeypatch, requested
):
    def listing(project, repository, version):
        if repository.endswith(("-hpcc", "-hpcc-dbg")):
            return [{"digest": DIGEST, "tags": [{"name": tag} for tag in TAGS]}]
        return []

    monkeypatch.setattr(harbor, "list_artifacts", listing)
    result = qa_commands_service.query(temp_db, release_id=scope[0], hpc_version=requested)
    assert result["rows"] and all(missing_image(row) for row in result["rows"])
    assert not result["errors"]


def test_maca_debug_images_are_still_resolved(temp_db, scope, monkeypatch):
    original = harbor.list_artifacts

    def listing(project, repository, version):
        if repository == "abacus-maca-dbg":
            return [{"digest": "sha256:" + "9d" * 32, "tags": [{"name": tag} for tag in TAGS]}]
        return original(project, repository, version)

    monkeypatch.setattr(harbor, "list_artifacts", listing)
    result = qa_commands_service.query(temp_db, release_id=scope[0], hpc_version="3.10.1.2")
    debug = [row for row in result["rows"] if row["test_name"] == "debug"]
    assert debug and all("abacus-maca-dbg:" in row["website_docker_cmd"] for row in debug)


def test_website_command_uses_actual_numbered_tag_when_standard_alias_is_absent(
    temp_db, scope, monkeypatch
):
    from app.modules.release_lifecycle.apps import lookup_service

    tags = [
        TAGS[0],
        TAGS[1],
        TAGS[1].replace("3012", "9"),
        TAGS[2].replace("ubuntu22.04", "ubuntu24.04"),
    ]
    monkeypatch.setattr(
        harbor, "get_artifact", lambda *args: {"tags": [{"name": tag} for tag in reversed(tags)]}
    )
    resolved = lookup_service.by_image(temp_db, IMAGE)
    rows = qa_results.worksheet_commands(resolved, hpc_version="3.10.1.2")
    expected = IMAGE.replace("@", ":" + TAGS[1] + "@")
    assert rows and all(expected in row["website_docker_cmd"] for row in rows)

    # If the unnumbered alias disappears between list_artifacts and get_artifact,
    # test commands must error instead of falling back to a build-numbered tag.
    result = qa_commands_service.query(temp_db, release_id=scope[0], hpc_version="3.10.1.2")
    assert result["errors"] and "tag 已变化" in result["errors"][0]["error"]
    assert all(missing_image(row) for row in result["rows"])


def test_website_tag_changes_only_image_operand_preserving_env_and_quoted_script(
    temp_db, scope, live
):
    from app.modules.release_lifecycle.apps import lookup_service
    from app.modules.release_lifecycle.qa.domain.test_commands import docker_cmd

    cfg = live[0]["app_test"]["sanity"]
    cfg["container_args"] = f"--env 'NOTE= {IMAGE} sh -c text' --device=/dev/dri -u 0"
    cfg["test_cmd"] = f"printf '%s' \" {IMAGE} sh -c test\""
    result = lookup_service.by_image(temp_db, IMAGE)
    rows = qa_results.worksheet_commands(result, hpc_version="3.10.1.2")
    assert next(
        row["website_docker_cmd"] for row in rows if row["test_name"] == "sanity"
    ) == docker_cmd(cfg, TAGGED_IMAGE)


@pytest.mark.parametrize("changed_tags", [False, True])
def test_latest_uses_numeric_patch_order_and_stays_inside_selected_cycle(
    temp_db, scope, monkeypatch, changed_tags
):
    scope[1]["versions"] = ["3.10.1.9", "3.10.1.10", "3.10.2.99", "13.10.1.20"]
    if not changed_tags:
        monkeypatch.setattr(
            harbor,
            "get_artifact",
            lambda *args: {
                "tags": [
                    {"name": tag.replace("3.10.1.2", version)}
                    for version in scope[1]["versions"]
                    for tag in TAGS
                ]
            },
        )
    result = qa_commands_service.query(temp_db, release_id=scope[0], hpc_version="latest")
    assert result["hpc_version"] == "latest"
    assert result["hpc_versions"] == ["3.10.1.10"]
    if changed_tags:
        assert result["errors"] and "tag 已变化" in result["errors"][0]["error"]
    else:
        assert not result["errors"]
        assert any(
            IMAGE.replace("@", ":" + TAGS[2].replace("3.10.1.2", "3.10.1.10") + "@")
            in row["website_docker_cmd"]
            for row in result["rows"]
        )
        assert all(
            row["hpc_version"] == ("" if missing_image(row) else "3.10.1.10")
            for row in result["rows"]
        )


def test_latest_selects_each_app_independently_instead_of_omitting_older_app_images(
    temp_db, scope, live, monkeypatch
):
    raw = deepcopy(live[0])
    raw.update(app_name="equiformerv2", app_version="9841d0e")
    seed_app(
        temp_db,
        "equiformerv2",
        git_url="hpc_equiformerv2",
        git_branch="maca",
        official_name="EquiformerV2",
        app_info=raw,
        commit_id="bb46c60",
    )
    seed_signup(temp_db, scope[0], "equiformerv2")

    def artifact(repository):
        version = "3.10.1.8" if repository.startswith("equiformerv2") else "3.10.1.12"
        tags = [
            tag.replace("3.10.1.2", version).replace(
                "3.9.0.27", "9841d0e" if repository.startswith("equiformerv2") else "3.9.0.27"
            )
            for tag in TAGS
        ]
        return {"digest": DIGEST, "tags": [{"name": tag} for tag in tags]}

    monkeypatch.setattr(
        harbor,
        "list_artifacts",
        lambda project, repo, version: [] if repo.endswith("-dbg") else [artifact(repo)],
    )
    monkeypatch.setattr(harbor, "get_artifact", lambda project, repo, digest: artifact(repo))
    monkeypatch.setattr(
        "app.integrations.gerrit.fetch_app_info_at",
        lambda url, *a, **kw: json.dumps(raw if url.endswith("hpc_equiformerv2") else live[0]),
    )
    result = qa_commands_service.query(temp_db, release_id=scope[0], hpc_version="latest")
    assert not result["errors"]
    assert result["hpc_versions"] == ["3.10.1.8", "3.10.1.12"]
    for app, version in [("equiformerv2", "3.10.1.8"), ("testapp", "3.10.1.12")]:
        rows = [row for row in result["rows"] if row["app_id"] == app and not missing_image(row)]
        assert rows and all(
            row["hpc_version"] == version and version in row["website_docker_cmd"] for row in rows
        )


def test_latest_selects_each_platform_and_debug_build_even_when_one_digest_has_many_tags(
    temp_db, scope, monkeypatch
):
    tags = [
        tag.replace("3.10.1.2", version).replace("ubuntu22.04", os_name).replace("amd64", arch)
        for version, os_name, arch in [
            ("3.10.1.9", "ubuntu22.04", "amd64"),
            ("3.10.1.10", "ubuntu22.04", "amd64"),
            ("3.10.1.8", "ubuntu24.04", "amd64"),
            ("3.10.1.7", "ubuntu22.04", "arm64"),
        ]
        for tag in TAGS
    ]
    debug_tags = [tag.replace("3.10.1.2", "3.10.1.6") for tag in TAGS]

    def artifact(repo):
        return {
            "digest": DIGEST,
            "tags": [{"name": tag} for tag in (debug_tags if repo.endswith("-dbg") else tags)],
        }

    monkeypatch.setattr(harbor, "list_artifacts", lambda project, repo, version: [artifact(repo)])
    monkeypatch.setattr(harbor, "get_artifact", lambda project, repo, digest: artifact(repo))
    result = qa_commands_service.query(temp_db, release_id=scope[0], hpc_version="latest")
    assert not result["errors"]
    assert result["hpc_versions"] == ["3.10.1.6", "3.10.1.7", "3.10.1.8", "3.10.1.10"]
    expected = {
        ("ubuntu22.04", "x86", False): "3.10.1.10",
        ("ubuntu24.04", "x86", False): "3.10.1.8",
        ("ubuntu22.04", "arm", False): "3.10.1.7",
        ("ubuntu22.04", "x86", True): "3.10.1.6",
    }
    assert result["rows"] and all(not missing_image(row) for row in result["rows"])
    assert len(
        {
            tuple(row[column] for column in qa_results.WORKSHEET_METADATA_COLUMNS)
            for row in result["rows"]
        }
    ) == len(result["rows"])
    for row in result["rows"]:
        assert row["hpc_version"] == expected[row["OS"], row["arch"], row["test_name"] == "debug"]


def test_upload_reports_blank_qa_rows_by_app_and_branch(temp_db, scope):
    filled = filled_row(temp_db, scope)
    expected = len(
        qa_commands_service.query(temp_db, release_id=scope[0], hpc_version="3.10.1.2")["rows"]
    )
    blank = {
        **filled,
        **dict.fromkeys(qa_results.WORKSHEET_QA_COLUMNS, ""),
        "app_id": "LAMMPS",
        "git_branch": "master",
    }
    other = {**blank, "app_id": "EquiformerV2", "git_branch": "maca"}
    saved, _ = upload(temp_db, [filled, blank, {**blank, "test_name": "second"}, other])
    assert (saved["total_rows"], saved["rows"], saved["skipped_rows"]) == (4, 1, 3)
    assert saved["release_name"] == "3.10.1"
    assert saved["release_test_count"] == expected > saved["total_rows"]
    assert saved["skipped_apps"] == [
        {"app_id": "EquiformerV2", "git_branch": "maca", "rows": 1},
        {"app_id": "LAMMPS", "git_branch": "master", "rows": 2},
    ]
    assert qa_results_service.query(temp_db)["total"] == 1


def test_scope_count_tracks_locked_tests_and_signups_without_reading_harbor(
    temp_db, scope, monkeypatch
):
    expected = len(
        qa_commands_service.query(temp_db, release_id=scope[0], hpc_version="3.10.1.2")["rows"]
    )
    seed_app(temp_db, "withdrawn")
    entry = seed_signup(temp_db, scope[0], "withdrawn")
    cycle_service.withdraw(temp_db, entry["id"], user="rm", role="RM")
    seed_app(temp_db, "other-cycle")
    other = seed_cycle(temp_db, name="3.9.0")
    seed_signup(temp_db, other, "other-cycle")
    entry = cycle_service.list_entry_views(temp_db, scope[0], include_withdrawn=False)[0]
    cycle_service.update_entry(
        temp_db, entry["id"], {"excluded_tests": ["sanity"]}, user="rm", role="RM"
    )
    monkeypatch.setattr(
        harbor, "list_artifacts", lambda *_: pytest.fail("count must use the local locked scope")
    )
    monkeypatch.setattr(
        harbor, "get_artifact", lambda *_: pytest.fail("count must not look up digests")
    )
    before = temp_db.total_changes
    # sanity declares C500/X201 on x86; both combinations leave scope.
    assert qa_commands_service.count_scope_tests(temp_db, scope[0]) == expected - 2
    assert temp_db.total_changes == before


def test_latest_selects_python_and_torch_builds_independently(temp_db, scope, live, monkeypatch):
    raw = live[0]
    raw["app_build"]["ubuntu22.04_amd64"].update(
        python_label="py310,py312", pytorch_label="torch2.4,torch2.8"
    )
    # A changed app_info needs a new commit; the same commit intentionally skips storage.
    store_app_info(temp_db, "testapp", raw, commit_id="bb46c61")
    tags = [
        tag.replace("3.10.1.2", version).replace("-ubuntu22.04", f"-{torch}-{py}-ubuntu22.04")
        for py, torch, version in [
            ("py310", "torch2.4", "3.10.1.10"),
            ("py312", "torch2.8", "3.10.1.8"),
        ]
        for tag in TAGS
    ]
    artifact = {"digest": DIGEST, "tags": [{"name": tag} for tag in tags]}
    monkeypatch.setattr(
        harbor,
        "list_artifacts",
        lambda project, repo, version: [] if repo.endswith("-dbg") else [artifact],
    )
    monkeypatch.setattr(harbor, "get_artifact", lambda *a: artifact)
    result = qa_commands_service.query(temp_db, release_id=scope[0], hpc_version="latest")
    assert not result["errors"]
    real = [row for row in result["rows"] if not missing_image(row)]
    assert {(row["py_label"], row["torch_label"], row["hpc_version"]) for row in real} == {
        ("py310", "torch2.4", "3.10.1.10"),
        ("py312", "torch2.8", "3.10.1.8"),
    }
    assert all(row["hpc_version"] == "" for row in result["rows"] if missing_image(row))


def test_all_blank_qa_upload_reports_skipped_count_and_preserves_existing_report(temp_db, scope):
    filled = filled_row(temp_db, scope)
    saved, original = upload(temp_db, [filled])
    blank = {**filled, **dict.fromkeys(qa_results.WORKSHEET_QA_COLUMNS, "")}
    with pytest.raises(ValueError, match="QA 列全空跳过 2 行") as error:
        upload(temp_db, [blank, {**blank, "test_name": "second"}])
    assert "3.10.1 版本共" in str(error.value)
    assert "文件含 2 条；保存 0 条；跳过 2 条" in str(error.value)
    assert qa_results_service.query(temp_db)["total"] == 1
    assert qa_results_service.download(temp_db, saved["report_id"])[0] == original


@pytest.mark.parametrize("requested", ["3.10.1.7", "latest"])
@pytest.mark.parametrize("available", [[], ["3.9.0.99"], ["3.10.2.1"]])
def test_missing_version_keeps_whole_cartesian_scope(temp_db, scope, requested, available):
    scope[1]["versions"] = available
    result = qa_commands_service.query(temp_db, release_id=scope[0], hpc_version=requested)
    assert len(result["rows"]) == qa_commands_service.count_scope_tests(temp_db, scope[0]) > 3
    assert result["hpc_version"] == requested
    assert result["hpc_versions"] == ([] if requested == "latest" else [requested])
    assert not result["errors"]
    assert all(missing_image(row) for row in result["rows"])
    for row in result["rows"]:
        suffix = "-dbg" if row["test_name"] == "debug" else ""
        arch = "amd64" if row["arch"] == "x86" else "arm64"
        command = row["website_docker_cmd"]
        assert qa_results.docker_images(command) == [
            f"abacus-maca{suffix}:3.9.0.27-<hpc_version>-{row['OS']}-{arch}"
        ]
        assert "-v /pde_hpc/dataset:/hpc_dataset:ro" in command
        assert "--device=/dev/dri -u 0" in command
        assert "sh -c '" in command
        assert row["hpc_version"] == ("" if requested == "latest" else requested)
        assert all(row[column] == "" for column in qa_results.WORKSHEET_QA_COLUMNS)


def test_version_export_upload_roundtrip_and_download_keeps_environment_bytes(temp_db, scope):
    row = filled_row(temp_db, scope)
    result, original = upload(temp_db, [row])
    report = qa_results_service.query(temp_db)
    saved = report["rows"][0]
    assert report["columns"] == qa_results.WORKSHEET_COLUMNS
    for column in qa_results.WORKSHEET_COLUMNS:
        assert saved[column] == row[column]
    assert saved["qa_digest_gerrit_commit_id"] == "bb46c60"
    assert qa_results_service.download(temp_db, result["report_id"])[0] == original
    # A saved result never pre-fills any qa_* cell in a fresh download.
    fresh = qa_commands_service.query(temp_db, release_id=scope[0], hpc_version="3.10.1.2")
    assert all(
        all(item[column] == "" for column in qa_results.WORKSHEET_QA_COLUMNS)
        for item in fresh["rows"]
    )


def test_hpc_patches_coexist_in_one_file_and_reupload_replaces_the_entire_cycle(
    temp_db, scope, monkeypatch
):
    first = filled_row(temp_db, scope)
    monkeypatch.setattr(
        harbor,
        "get_artifact",
        lambda *args: {
            "tags": [
                {"name": tag}
                for tag in TAGS + [tag.replace("3.10.1.2", "3.10.1.3") for tag in TAGS]
            ]
        },
    )
    second = {**first, "hpc_version": "3.10.1.3", "qa_result": "fail"}
    saved, _ = upload(temp_db, [first, second])
    assert saved["rows"] == 2 and saved["duplicate_rows"] == 0
    assert qa_results_service.query(temp_db)["total"] == 2
    updated, _ = upload(temp_db, [{**first, "qa_result": 42}])
    assert updated["replaced"] == 2
    rows = qa_results_service.query(temp_db)["rows"]
    assert {(row["hpc_version"], row["qa_result"]) for row in rows} == {("3.10.1.2", 42)}
    for row in rows:
        assert f"-{row['hpc_version']}-ubuntu22.04-amd64@{DIGEST}" in row["website_docker_cmd"]


def test_python_and_torch_combinations_are_saved_independently(temp_db, scope, live, monkeypatch):
    base = filled_row(temp_db, scope)
    raw = live[0]
    raw["app_build"]["ubuntu22.04_amd64"].update(
        python_label="py310,py312", pytorch_label="torch2.4,torch2.8"
    )

    def artifact(project, repository, digest):
        py, torch = ("py310", "torch2.4") if digest == DIGEST else ("py312", "torch2.8")
        return {
            "digest": digest,
            "tags": [
                {"name": tag.replace("-ubuntu22.04", f"-{torch}-{py}-ubuntu22.04")} for tag in TAGS
            ],
        }

    monkeypatch.setattr(harbor, "get_artifact", artifact)
    other = IMAGE.replace("8d" * 32, "9d" * 32)
    first = {
        **base,
        "py_label": "py310",
        "torch_label": "torch2.4",
        "qa_docker_cmd": "docker run "
        + IMAGE.replace(
            "@", ":" + TAGS[2].replace("-ubuntu22.04", "-torch2.4-py310-ubuntu22.04") + "@"
        )
        + " sh -c test",
    }
    second = {
        **base,
        "py_label": "py312",
        "torch_label": "torch2.8",
        "qa_digest": other,
        "qa_docker_cmd": "docker run "
        + other.replace(
            "@", ":" + TAGS[2].replace("-ubuntu22.04", "-torch2.8-py312-ubuntu22.04") + "@"
        )
        + " sh -c test",
    }
    result, _ = upload(temp_db, [first, second])
    assert result["rows"] == 2 and result["duplicate_rows"] == 0
    rows = qa_results_service.query(temp_db)["rows"]
    assert {(row["py_label"], row["torch_label"]) for row in rows} == {
        ("py310", "torch2.4"),
        ("py312", "torch2.8"),
    }
    assert all(row["website_docker_cmd"] for row in rows)


def test_exact_legacy_record_and_old_workbook_are_replaced_on_upload(temp_db, scope):
    row = filled_row(temp_db, scope)
    first, original = upload(temp_db, [row])
    legacy = {**row, "commit_id": "bb46c60"}
    temp_db.execute(
        "UPDATE qa_test_results SET result_key=?, data_json=?",
        (qa_results.result_key(row), json.dumps(legacy)),
    )
    temp_db.commit()
    second, _ = upload(temp_db, [{**row, "qa_result": "fail"}])
    assert second["replaced"] == 1
    assert qa_results_service.query(temp_db)["total"] == 1
    with pytest.raises(ApiError, match="测试报告不存在"):
        qa_results_service.download(temp_db, first["report_id"])


@pytest.mark.parametrize(
    "column,value",
    [
        ("hpc_version", "3.10.1.9"),
        ("GPU", "C500X"),
        ("OS", "ubuntu24.04"),
        ("arch", "arm"),
        ("test_name", "not-a-test"),
        ("app_id", "wrong"),
        ("git_branch", "wrong"),
        ("app_version", "99"),
        ("py_label", "py999"),
        ("torch_label", "torch99"),
        ("perf_golden", "incorrect"),
        ("perf_unit", "incorrect"),
        ("qa_env", "missing"),
        ("qa_status", "pending"),
        ("qa_digest", "bad-digest"),
    ],
)
def test_upload_dimensions_are_validated_atomically(temp_db, scope, column, value):
    row = filled_row(temp_db, scope)
    upload(temp_db, [row])
    with pytest.raises(ValueError, match="第 3 行"):
        upload(temp_db, [row, {**row, column: value}])
    assert temp_db.execute("SELECT COUNT(*) FROM qa_test_reports").fetchone()[0] == 1
    assert qa_results_service.query(temp_db)["rows"][0]["qa_result"] == 0


@pytest.mark.parametrize("column", qa_results.WORKSHEET_METADATA_COLUMNS)
def test_all_metadata_headers_required_even_without_website_column(temp_db, scope, column):
    row = filled_row(temp_db, scope)
    columns = [
        item for item in qa_results.WORKSHEET_COLUMNS if item not in (column, "website_docker_cmd")
    ]
    with pytest.raises(ValueError, match="缺少列.*" + column):
        upload(temp_db, [row], columns=columns)
    assert temp_db.execute("SELECT COUNT(*) FROM qa_test_reports").fetchone()[0] == 0


@pytest.mark.parametrize("golden", [0, 0.0, "0", "0.000", "0e0"])
def test_numeric_zero_performance_baseline_survives_excel_formatting(temp_db, scope, live, golden):
    for _, cfg in release_tests(live[0]):
        cfg.update(perf_golden=0, perf_unit="seconds")
    row = filled_row(temp_db, scope)
    assert row["perf_golden"] == "0"
    upload(temp_db, [{**row, "perf_golden": golden}])
    saved = qa_results_service.query(temp_db)["rows"][0]
    assert saved["perf_golden"] == "0" and saved["perf_unit"] == "seconds"


@pytest.mark.parametrize("field", ["perf_golden", "perf_unit"])
def test_declared_performance_metadata_cannot_be_erased(temp_db, scope, live, field):
    for _, cfg in release_tests(live[0]):
        cfg.update(perf_golden="max", perf_unit="GFlops")
    row = filled_row(temp_db, scope)
    with pytest.raises(ValueError, match="第 2 行.*" + field):
        upload(temp_db, [{**row, field: ""}])


@pytest.mark.parametrize("untrusted", ["docker run uploaded-command", "=1+2", "no_image"])
def test_uploaded_website_command_is_ignored_and_query_always_reads_live_sources(
    temp_db, scope, live, untrusted
):
    row = filled_row(temp_db, scope)
    expected = row["website_docker_cmd"]
    saved, original = upload(temp_db, [{**row, "website_docker_cmd": untrusted}])
    stored = json.loads(temp_db.execute("SELECT data_json FROM qa_test_results").fetchone()[0])
    assert stored["website_docker_cmd"] == expected
    assert qa_results_service.query(temp_db)["rows"][0]["website_docker_cmd"] == expected
    cfg = dict(release_tests(live[0]))[row["test_name"]]
    cfg["test_cmd"] = "live command after upload"
    report = qa_results_service.query(temp_db)["rows"][0]
    assert "live command after upload" in report["website_docker_cmd"]
    assert report["qa_docker_cmd"] == row["qa_docker_cmd"]
    assert qa_results_service.download(temp_db, saved["report_id"])[0] == original


@pytest.mark.parametrize(
    "operand,valid",
    [
        (IMAGE, True),
        (IMAGE.split("@")[0] + ":" + TAGS[1], True),
        (IMAGE.replace("8d" * 32, "9d" * 32), False),
        (IMAGE.replace("abacus-maca", "abacus-maca-dbg"), False),
        (IMAGE.replace("@", ":not-a-tag@"), False),
    ],
)
def test_qa_command_must_identify_same_live_artifact(temp_db, scope, operand, valid):
    row = {**filled_row(temp_db, scope), "qa_docker_cmd": f"docker run --rm {operand} sh -c test"}
    if valid:
        upload(temp_db, [row])
    else:
        with pytest.raises(ValueError, match="第 2 行.*qa_docker_cmd"):
            upload(temp_db, [row])


def test_real_http_payload_and_no_store_contract(temp_db, scope):
    app = create_app()
    app.dependency_overrides[get_db] = lambda: temp_db
    app.dependency_overrides[require_login] = lambda: {"username": "qa", "role": "QA"}
    with TestClient(app) as client:
        response = client.get(
            "/api/qa/test-commands", params={"release_id": scope[0], "hpc_version": "3.10.1.2"}
        )
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["columns"] == qa_results.WORKSHEET_COLUMNS


def test_latest_without_images_returns_placeholder_commands_over_http(temp_db, scope):
    scope[1]["missing"] = True
    app = create_app()
    app.dependency_overrides[get_db] = lambda: temp_db
    app.dependency_overrides[require_login] = lambda: {"username": "qa", "role": "QA"}
    with TestClient(app) as client:
        response = client.get(
            "/api/qa/test-commands", params={"release_id": scope[0], "hpc_version": "latest"}
        )
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        result = response.json()
        assert result["hpc_version"] == "latest"
        assert result["hpc_versions"] == []
        assert result["columns"] == qa_results.WORKSHEET_COLUMNS
        assert len(result["rows"]) == qa_commands_service.count_scope_tests(temp_db, scope[0])
        assert all(missing_image(row) and row["hpc_version"] == "" for row in result["rows"])
        assert not result["errors"]


def test_harbor_artifact_pagination_404_and_failure(monkeypatch):
    real_client = httpx.Client
    state = {"status": 200}

    def handler(request):
        assert request.url.params["q"] == "tags=~3.10.1"
        assert request.url.params["with_tag"] == "true"
        assert "team%252Fhpl" in request.url.raw_path.decode()
        data = [{"digest": "sha256:" + "a" * 64}] if request.url.params["page"] == "1" else []
        return httpx.Response(state["status"], json=data)

    monkeypatch.setattr(harbor, "ARTIFACT_PAGE_SIZE", 1)
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw)
    )
    assert len(harbor.list_artifacts("hpc-release", "team/hpl", "3.10.1")) == 1
    state["status"] = 404
    assert harbor.list_artifacts("hpc-release", "team/hpl", "3.10.1") == []
    state["status"] = 503
    with pytest.raises(ApiError, match="503"):
        harbor.list_artifacts("hpc-release", "team/hpl", "3.10.1")


def test_older_image_without_tests_for_expanded_target_uses_historical_commit_without_error(
    temp_db, scope, live, monkeypatch
):
    historical = deepcopy(live[0])
    historical["app_build"] = {
        "ubuntu24.04_amd64_manifest": {
            "arch": "amd64",
            "os": "ubuntu24.04",
            "python_label": "py312",
            "pytorch_label": "torch2.10",
            "spec": "manifest",
            "build_target": "dbg, release",
            "supported_chip": ["C500"],
        }
    }
    historical["app_test"] = {
        "smoke_test": {
            "img_target": "dbg",
            "test_cmd": "old-dbg-smoke",
            "supported_chip": {"C500": ["ubuntu24.04_amd64_manifest"]},
        },
        "legacy_unit": {
            "img_target": "dbg",
            "test_cmd": "old-dbg-unit",
            "supported_chip": {"C500": ["ubuntu24.04_amd64_manifest"]},
        },
    }
    expanded = deepcopy(historical)
    expanded["app_test"] = {
        "smoke_test": historical["app_test"]["smoke_test"],
        "new_benchmark": {
            "img_target": "release",
            "test_cmd": "new-release-bench",
            "supported_chip": {"C500": ["ubuntu24.04_amd64_manifest"]},
        },
    }
    store_app_info(temp_db, "testapp", expanded, commit_id="cc57d71")

    old_commit = "bb46c60"
    dbg_digest = "sha256:" + "7c" * 32
    release_digest = DIGEST
    base_tags = [
        f"3.9.0.27-{old_commit}-torch2.10-py312-ubuntu24.04-amd64-3012",
        "3.9.0.27-3.10.1.2-torch2.10-py312-ubuntu24.04-amd64-3012",
        "3.9.0.27-3.10.1.2-torch2.10-py312-ubuntu24.04-amd64",
    ]

    def listing(project, repository, version):
        if repository == "abacus-manifest-maca":
            return [{"digest": release_digest, "tags": [{"name": tag} for tag in base_tags]}]
        if repository == "abacus-manifest-maca-dbg":
            return [{"digest": dbg_digest, "tags": [{"name": tag} for tag in base_tags]}]
        return []

    def artifact(project, repository, digest):
        return {"digest": digest, "tags": [{"name": tag} for tag in base_tags]}

    monkeypatch.setattr(harbor, "list_artifacts", listing)
    monkeypatch.setattr(harbor, "get_artifact", artifact)
    monkeypatch.setattr(
        gerrit,
        "fetch_app_info_at",
        lambda url, commit, **kwargs: json.dumps(historical if commit == old_commit else expanded),
    )

    result = qa_commands_service.query(temp_db, release_id=scope[0], hpc_version="latest")
    assert result["errors"] == []
    assert result["hpc_versions"] == ["3.10.1.2"]
    assert [(row["test_name"], row["hpc_version"]) for row in result["rows"]] == [
        ("legacy_unit", "3.10.1.2"),
        ("smoke_test", "3.10.1.2"),
    ]
    assert all(
        f"abacus-manifest-maca-dbg:{base_tags[2]}@{dbg_digest}" in row["website_docker_cmd"]
        for row in result["rows"]
    )
    csv_text, filename = qa_commands_service.export_csv(
        temp_db, release_id=scope[0], hpc_version="latest"
    )
    assert filename == "test_commands_latest.csv"
    assert "legacy_unit" in csv_text and "smoke_test" in csv_text


def test_mismatched_historical_build_still_reports_error_and_blocks_csv(
    temp_db, scope, live, monkeypatch
):
    historical = deepcopy(live[0])
    historical["app_build"] = {
        "ubuntu22.04_amd64": {
            "arch": "amd64",
            "os": "ubuntu22.04",
            "python_label": "py310",
            "pytorch_label": "torch2.8",
            "build_target": "release",
            "supported_chip": ["C500"],
        }
    }
    historical["app_test"] = {
        "sanity": {
            "img_target": "release",
            "test_cmd": "old-py310-sanity",
            "supported_chip": {"C500": ["ubuntu22.04_amd64"]},
        }
    }
    expanded = deepcopy(historical)
    expanded["app_build"]["ubuntu22.04_amd64"]["python_label"] = "py310,py312"
    store_app_info(temp_db, "testapp", expanded, commit_id="cc57d72")

    tags = [
        "3.9.0.27-bb46c60-torch2.8-py310-ubuntu22.04-amd64-3012",
        "3.9.0.27-3.10.1.2-torch2.8-py310-ubuntu22.04-amd64",
        "3.9.0.27-3.10.1.2-torch2.8-py312-ubuntu22.04-amd64",
    ]
    artifact = {"digest": DIGEST, "tags": [{"name": tag} for tag in tags]}
    monkeypatch.setattr(
        harbor,
        "list_artifacts",
        lambda project, repo, version: [artifact] if repo == "abacus-maca" else [],
    )
    monkeypatch.setattr(harbor, "get_artifact", lambda *args: artifact)
    monkeypatch.setattr(
        gerrit,
        "fetch_app_info_at",
        lambda url, commit, **kwargs: json.dumps(historical),
    )

    result = qa_commands_service.query(temp_db, release_id=scope[0], hpc_version="latest")
    assert result["errors"] == [
        {"image": IMAGE, "error": "镜像历史 app_info 与当前报名构建不匹配"}
    ]
    with pytest.raises(ApiError) as exc_info:
        qa_commands_service.export_csv(temp_db, release_id=scope[0], hpc_version="latest")
    assert exc_info.value.status_code == 502


@pytest.mark.parametrize(
    "digest_host,cmd_host",
    [
        ("harbor.nx.mxcr.io", "harbor.nx.mxcr.io"),
        ("harbor.nx.mxcr.io", "harbor.sh.mxcr.io"),
        ("harbor.sh.mxcr.io", "harbor.nx.mxcr.io"),
    ],
)
def test_qa_upload_accepts_mirror_host_and_preserves_qa_digest(
    temp_db, scope, monkeypatch, digest_host, cmd_host
):
    row = filled_row(temp_db, scope)
    expected_digest = IMAGE.replace(harbor.HARBOR_HOST, digest_host)
    cmd = row["website_docker_cmd"].replace(harbor.HARBOR_HOST, cmd_host)
    calls = []
    real_get = harbor.get_artifact

    def tracked(project, repository, digest):
        calls.append((project, repository, digest))
        return real_get(project, repository, digest)

    monkeypatch.setattr(harbor, "get_artifact", tracked)
    upload(temp_db, [{**row, "qa_digest": expected_digest, "qa_docker_cmd": cmd}])
    assert calls == [("hpc-release", "abacus-maca", DIGEST)]
    queried = qa_results_service.query(temp_db)["rows"][0]
    assert queried["qa_digest"] == expected_digest
    assert queried["qa_docker_cmd"] == cmd
    assert queried["command_error"] == ""
    assert queried["website_docker_cmd"]


def test_qa_upload_bare_digest_with_mirror_host_command_passes(temp_db, scope):
    row = filled_row(temp_db, scope)
    nx_cmd = row["website_docker_cmd"].replace(harbor.HARBOR_HOST, "harbor.nx.mxcr.io")
    upload(temp_db, [{**row, "qa_digest": DIGEST, "qa_docker_cmd": nx_cmd}])
    queried = qa_results_service.query(temp_db)["rows"][0]
    assert queried["qa_digest"] == IMAGE.replace(harbor.HARBOR_HOST, "harbor.nx.mxcr.io")
    assert queried["command_error"] == ""


@pytest.mark.parametrize("bad_host", ["harbor.other.mxcr.io", "another.example"])
def test_qa_upload_rejects_unlisted_registry_in_digest_or_command(temp_db, scope, bad_host):
    row = filled_row(temp_db, scope)
    with pytest.raises(ValueError, match="仅支持 harbor.sh.mxcr.io 或 harbor.nx.mxcr.io 的镜像"):
        upload(temp_db, [{**row, "qa_digest": IMAGE.replace(harbor.HARBOR_HOST, bad_host)}])
    with pytest.raises(ValueError, match="qa_docker_cmd 的镜像仓库与 qa_digest 不匹配"):
        upload(
            temp_db,
            [
                {
                    **row,
                    "qa_docker_cmd": row["website_docker_cmd"].replace(
                        harbor.HARBOR_HOST, bad_host
                    ),
                }
            ],
        )


@pytest.mark.parametrize("requested", ["latest", "3.10.1.2"])
def test_commands_query_keeps_only_unnumbered_alias_digest_for_same_version(
    temp_db, scope, monkeypatch, requested
):
    old_digest = "sha256:" + "1a" * 32
    old_tags = [TAGS[0], TAGS[1]]
    artifacts = {DIGEST: TAGS, old_digest: old_tags}

    def listing(project, repository, version):
        if repository != "abacus-maca":
            return []
        return [
            {"digest": old_digest, "tags": [{"name": tag} for tag in old_tags]},
            {"digest": DIGEST, "tags": [{"name": tag} for tag in TAGS]},
        ]

    queried_digests = []

    def get_artifact(project, repository, digest):
        queried_digests.append(digest)
        return {"digest": digest, "tags": [{"name": tag} for tag in artifacts[digest]]}

    monkeypatch.setattr(harbor, "list_artifacts", listing)
    monkeypatch.setattr(harbor, "get_artifact", get_artifact)
    result = qa_commands_service.query(temp_db, release_id=scope[0], hpc_version=requested)
    assert not result["errors"]
    assert queried_digests == [DIGEST]
    real_rows = [row for row in result["rows"] if not missing_image(row)]
    assert real_rows
    expected = IMAGE.replace("@", ":" + TAGS[2] + "@")
    assert all(expected in row["website_docker_cmd"] for row in real_rows)
    assert len(
        {
            tuple(row[column] for column in qa_results.WORKSHEET_METADATA_COLUMNS)
            for row in real_rows
        }
    ) == len(real_rows)


@pytest.mark.parametrize(
    "requested,has_lower_alias,expected_version",
    [
        ("3.10.1.3", False, ""),
        ("latest", True, "3.10.1.2"),
        ("latest", False, ""),
    ],
)
def test_commands_query_ignores_build_numbered_only_images(
    temp_db, scope, monkeypatch, requested, has_lower_alias, expected_version
):
    numbered_digest = "sha256:" + "2b" * 32
    numbered_tags = [
        TAGS[0],
        TAGS[1].replace("3.10.1.2", "3.10.1.3").replace("3012", "3013"),
    ]
    available = [{"digest": numbered_digest, "tags": [{"name": tag} for tag in numbered_tags]}]
    artifacts = {numbered_digest: numbered_tags}
    if has_lower_alias:
        available.append({"digest": DIGEST, "tags": [{"name": tag} for tag in TAGS]})
        artifacts[DIGEST] = TAGS

    monkeypatch.setattr(
        harbor,
        "list_artifacts",
        lambda project, repository, version: available if repository == "abacus-maca" else [],
    )
    monkeypatch.setattr(
        harbor,
        "get_artifact",
        lambda project, repository, digest: {
            "digest": digest,
            "tags": [{"name": tag} for tag in artifacts[digest]],
        },
    )
    result = qa_commands_service.query(temp_db, release_id=scope[0], hpc_version=requested)
    assert not result["errors"]
    if expected_version:
        assert result["hpc_versions"] == [expected_version]
        real_rows = [row for row in result["rows"] if not missing_image(row)]
        assert real_rows and all(row["hpc_version"] == expected_version for row in real_rows)
        expected = IMAGE.replace("@", ":" + TAGS[2] + "@")
        assert all(expected in r["website_docker_cmd"] for r in real_rows)
    else:
        expected_row_version = "" if requested == "latest" else requested
        assert result["hpc_versions"] == ([] if requested == "latest" else [requested])
        assert all(
            missing_image(row) and row["hpc_version"] == expected_row_version
            for row in result["rows"]
        )
