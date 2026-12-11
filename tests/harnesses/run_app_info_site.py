"""Isolated App detail browser checks with local Gerrit responses."""

import argparse
import json
import os
import tempfile
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--signup", action="store_true", help="Include signup dialog scenarios")
    parser.add_argument(
        "--lookup", action="store_true", help="Include Harbor image lookup scenarios"
    )
    parser.add_argument(
        "--qa-commands",
        action="store_true",
        help="Include version-scoped QA worksheet scenarios (use with --lookup)",
    )
    parser.add_argument(
        "--qa-report-pagination",
        action="store_true",
        help="Seed 65 QA results for all-result filtering (use with --lookup)",
    )
    parser.add_argument(
        "--image-publications",
        action="store_true",
        help="Include multiple publications of one digest",
    )
    parser.add_argument(
        "--platforms", action="store_true", help="Include OS/architecture/chip mapping scenarios"
    )
    parser.add_argument(
        "--qa-delivery-display",
        action="store_true",
        help="Seed an untagged historical QA delivery (use with --platforms)",
    )
    parser.add_argument(
        "--releases", action="store_true", help="Include frozen publication history scenarios"
    )
    parser.add_argument(
        "--legacy-history",
        action="store_true",
        help="Include entry-only migrated publication history",
    )
    parser.add_argument(
        "--dependencies",
        action="store_true",
        help="Include paired Python/PyTorch dependency scenarios",
    )
    parser.add_argument(
        "--latest-running",
        action="store_true",
        help="Include latest successful running App publications",
    )
    args = parser.parse_args()
    if args.qa_delivery_display and not args.platforms:
        parser.error("--qa-delivery-display requires --platforms")
    with tempfile.TemporaryDirectory(prefix="app-info-site-") as temporary:
        folder = Path(temporary)
        os.environ.update(
            DB_PATH=str(folder / "main.db"),
            ADMIN_PASSWORD_FILE=str(folder / "admin"),
            RUNTIME_CONF_PATH=str(folder / "missing.conf"),
            ASSISTANT_DATABASE_URL=f"sqlite:///{folder}/assistant.db",
            JIRA_AGENT_DATABASE_URL=f"sqlite:///{folder}/agent.db",
            JIRA_AGENT_DATA_DIR=str(folder / "data"),
            JIRA_AGENT_RUNNER_ENABLED="false",
            JIRA_LEARNING_RUNNER_ENABLED="false",
            JIRA_TESTING_RUNNER_ENABLED="false",
            APP_INFO_SYNC_ENABLED="false",
        )
        import uvicorn

        from app.core.config import settings
        from app.core.security.passwords import hash_password
        from app.db_registries import connect
        from app.integrations import gerrit, harbor
        from app.main import create_app
        from app.modules.release_lifecycle.apps import catalog_service
        from app.modules.release_lifecycle.entries import service as entries_service
        from tests.conftest import (
            close_qa,
            close_signup,
            make_app_info,
            make_dependency_app_info,
            make_harbor_registry,
            make_platform_app_info,
            seed_app,
            seed_cycle,
            seed_legacy_qa,
            seed_signup,
        )

        register_artifacts, saved_artifact = make_harbor_registry()
        published_infos = {}
        dependency_infos = {}
        published_artifacts = {}
        harbor.get_artifact = saved_artifact
        conn = connect(settings.db_path)
        for username, role in [
            ("app_rm", "RM"),
            ("app_owner", "Owner"),
            ("app_other", "Owner"),
            ("app_qa", "QA"),
            ("app_guest", "Guest"),
            ("app_spd", "SPD"),
        ]:
            conn.execute(
                "INSERT INTO users(username,password_hash,role,display_name) VALUES (?,?,?,?)",
                (username, hash_password("test-password"), role, username),
            )
        conn.commit()
        for app_id in ["info-check", "info-error"]:
            seed_app(
                conn, app_id, official_name=app_id, owners=["app_owner"], app_type="性能基准测试"
            )
        catalog_service.update_profile(
            conn,
            "info-check",
            {"description": "保留的手册描述", "official_url": "https://example.test"},
            user="app_rm",
            role="RM",
        )
        if args.platforms:
            platform_info = make_platform_app_info()
            seed_app(
                conn,
                "platform-check",
                official_name="HPCG",
                app_info=platform_info,
                commit_id="b641bd0deac7c59ecb6a53c814ed3c150b7811a4",
            )
            from app.modules.release_lifecycle.qa.domain import delivery_images

            platform_builds = delivery_images.builds(platform_info)
            register_artifacts(
                [
                    {
                        **build,
                        "reference": f"harbor.sh.mxcr.io/hpc-release/hpcg-maca@sha256:{digit * 64}",
                    }
                    for build in platform_builds
                    if build["os"] == "ubuntu20.04"
                    for digit in (["a"] if build["arch"] == "amd64" else ["b"])
                ]
            )
        if args.dependencies:
            from app.modules.release_lifecycle.cycles import publish_service as cycle_service
            from app.modules.release_lifecycle.qa import verdict_service as qa_service

            for app_id in [
                "runtime-published",
                "runtime-unpublished",
                "runtime-stopped",
                "runtime-unknown",
                "runtime-never",
            ]:
                runtime_info = make_dependency_app_info(app_id)
                if app_id == "runtime-unknown":
                    runtime_info.pop("app_dependency")
                if app_id == "runtime-never":
                    runtime_info["app_dependency"] = ["never-registered-component"]
                if app_id == "runtime-published":
                    runtime_info["app_build"]["ubuntu20.04_amd64"]["supported_chip"].append("C500X")
                    runtime_info["app_test"]["sanity"]["supported_chip"]["C500X"] = [
                        "ubuntu20.04_amd64"
                    ]
                dependency_infos[app_id] = json.dumps(runtime_info)
                seed_app(
                    conn,
                    app_id,
                    official_name=app_id,
                    owners=["app_owner"],
                    app_info=runtime_info,
                    commit_id="0123456789abcdef0123456789abcdef01234567",
                    cicd_status="stopped" if app_id == "runtime-stopped" else "running",
                )
            dependency_release = seed_cycle(conn, name="runtime-published-cycle")
            seed_signup(conn, dependency_release, "runtime-unpublished")
            seed_signup(conn, dependency_release, "runtime-unknown")
            qa_service.set_qa_status_batch(
                conn,
                dependency_release,
                [{"app_id": "runtime-unknown", "status": "qa_passed"}],
                user="app_qa",
                role="QA",
            )
            entry = seed_signup(conn, dependency_release, "runtime-published")
            images = [
                {
                    **build,
                    "reference": "harbor.sh.mxcr.io/hpc-release/"
                    f"{build['image_pattern'].replace('<hpc_version>', 'abcdef1')}@sha256:"
                    f"{digit * 64}",
                }
                for build, digit in zip(
                    (build for build in entry["delivery_builds"] if build["os"] != "ubuntu24.04"),
                    "abcde",
                    strict=False,
                )
            ]
            register_artifacts(images)
            qa_service.set_qa_status_batch(
                conn,
                dependency_release,
                [
                    {
                        "app_id": "runtime-published",
                        "status": "qa_passed",
                        "deliverable_images": images,
                        "delivery_revision": entry["delivery_revision"],
                    }
                ],
                user="app_qa",
                role="QA",
            )
            close_qa(conn, dependency_release)
            cycle_service.publish(conn, dependency_release, user="app_rm", role="RM")
            from app.modules.release_lifecycle.apps.repo import official_repo
            from app.modules.release_lifecycle.qa.domain import qa_results
            from app.modules.release_lifecycle.qa.repo import qa_results_repo

            manifest = official_repo.current_by_app(conn)["runtime-published"]["test_manifest"]
            report_rows = []
            for flat in qa_results.flat_commands(
                {
                    "app_id": "runtime-published",
                    "git_branch": manifest["app"]["git_branch"],
                    "app_version": manifest["entry"]["target_version"],
                    "commit_id": manifest["app_info"]["commit_id"],
                    "test_commands": [
                        command
                        for command in manifest["commands"]
                        if command["image_target"] == "release"
                    ],
                }
            ):
                row = {
                    **qa_results.canonical_result(flat),
                    "hpc_version": "3.10.0.7",
                    "qa_digest": "harbor.sh.mxcr.io/hpc-release/runtime-published-maca@sha256:"
                    + "f" * 64,
                    "qa_status": "fail" if flat["GPU"] == "C500X" else "pass",
                    "qa_comment": "性能回退 8%" if flat["GPU"] == "C500X" else "回归通过",
                    "qa_docker_cmd": "QA command must not replace delivery command",
                }
                report_rows.append((qa_results.worksheet_result_key(row), row, row["qa_digest"]))
            qa_results_repo.save(
                conn,
                release_id=dependency_release,
                filename="compatibility-QA.xlsx",
                content=b"fixture",
                environments=[],
                uploaded_at="2026-11-15 23:00:00",
                uploaded_by="app_qa",
                rows=report_rows,
            )
            # An older publication has no publication-time manifest; reads must label
            # reconstruction.
            conn.execute(
                "UPDATE official_versions SET test_manifest_json=NULL WHERE "
                "app_id='runtime-unknown'"
            )
            conn.commit()
            development_info = make_dependency_app_info("runtime-published")
            development_info["app_dependency"] = ["development-sdk"]
            for build in development_info["app_build"].values():
                build.update(python_label="py313", pytorch_label="torch2.10")
            catalog_service.store_app_info(
                conn,
                "runtime-published",
                development_info,
                commit_id="development-runtime",
                source="test",
                user="app_rm",
                on_version_stored=entries_service.on_app_info_version,
            )
        if args.latest_running:
            from app.modules.release_lifecycle.cycles import publish_service as cycle_service
            from app.modules.release_lifecycle.qa import verdict_service as qa_service

            for name in ("amber", "hpl", "stopped"):
                dependency_infos[name] = json.dumps(make_dependency_app_info(name))
                seed_app(
                    conn, name, official_name=name.upper(), app_info=make_dependency_app_info(name)
                )
            for version in ("3.9", "3.10"):
                release_id = seed_cycle(conn, name=version)
                for name in ("amber", "hpl", "stopped"):
                    entry = seed_signup(conn, release_id, name, target_version=f"{name}-{version}")
                    images = [
                        {
                            **build,
                            "reference": "harbor.sh.mxcr.io/hpc-release/"
                            f"{build['image_pattern'].replace('<hpc_version>', 'abcdef1')}@"
                            f"sha256:{str(index + 1) * 64}",
                        }
                        for index, build in enumerate(entry["delivery_builds"])
                    ]
                    register_artifacts(images)
                    qa_service.set_qa_status_batch(
                        conn,
                        release_id,
                        [
                            {
                                "app_id": name,
                                "status": "cannot_release"
                                if name == "amber" and version == "3.10"
                                else "qa_passed",
                                "issue_note": "QA 测试未通过"
                                if name == "amber" and version == "3.10"
                                else "",
                                "deliverable_images": images,
                                "delivery_revision": entry["delivery_revision"],
                            }
                        ],
                        user="app_qa",
                        role="QA",
                    )
                close_qa(conn, release_id)
                cycle_service.publish(conn, release_id, user="app_rm", role="RM")
            conn.execute("UPDATE apps SET cicd_status='stopped' WHERE id='stopped'")
            conn.commit()
        if args.releases or args.legacy_history:
            from app.modules.release_lifecycle.cycles import publish_service as cycle_service
            from app.modules.release_lifecycle.qa import verdict_service as qa_service

            for app_id in [
                "release-pass",
                "release-issues",
                "release-failed",
                "release-withdrawn",
                "release-missing",
            ]:
                seed_app(conn, app_id, official_name=app_id, owners=["app_owner"])
            for index, name in enumerate(["history-empty", "history-3.9.0", "history-3.10.0"]):
                release_id = seed_cycle(conn, name=name)
                if index:
                    items = []
                    for app_id in [
                        "release-pass",
                        "release-issues",
                        "release-failed",
                        "release-withdrawn",
                        "release-missing",
                    ]:
                        entry = seed_signup(conn, release_id, app_id, target_version=f"{index}.0")
                        if app_id == "release-withdrawn":
                            entries_service.withdraw(conn, entry["id"], user="app_rm", role="RM")
                            continue
                        status = (
                            "has_issues"
                            if app_id == "release-issues"
                            else "cannot_release"
                            if app_id == "release-failed"
                            else "qa_passed"
                        )
                        item = {
                            "app_id": app_id,
                            "status": status,
                            "issue_note": f"版本 {index} 的 QA 说明",
                        }
                        if app_id != "release-missing":
                            item.update(
                                deliverable_image=f"harbor.sh.mxcr.io/hpc-release/{app_id}:v{index}",
                                deliverable_digest="sha256:" + str(index) * 64,
                            )
                        items.append(item)
                    seed_legacy_qa(conn, release_id, items, user="app_qa", role="QA")
                close_qa(conn, release_id)
                cycle_service.publish(conn, release_id, user="app_rm", role="RM")
                if args.legacy_history and name == "history-3.9.0":
                    conn.execute("DELETE FROM official_versions WHERE release_id=?", (release_id,))
                    conn.commit()
        for name in ["browser-cycle-a", "browser-cycle-b"]:
            release_id = seed_cycle(conn, name=name)
            seed_signup(conn, release_id, "info-check")
            if args.platforms:
                seed_signup(conn, release_id, "platform-check")
            close_signup(conn, release_id)
        if args.qa_delivery_display:
            from app.modules.release_lifecycle.entries import repo as entries_repo

            release_id = conn.execute(
                "SELECT id FROM releases WHERE name='browser-cycle-a'"
            ).fetchone()["id"]
            entry = entries_repo.find_entry(conn, release_id, "platform-check")
            build = next(
                build
                for build in delivery_images.builds(platform_info)
                if build["os"] == "ubuntu20.04" and build["arch"] == "amd64"
            )
            image = "harbor.sh.mxcr.io/hpc-release/hpcg-maca"
            digest = "sha256:" + "a" * 64
            entries_repo.update_entry(
                conn,
                entry["id"],
                {
                    "deliverable_images": [
                        {
                            **build,
                            "image": image,
                            "digest": digest,
                            "reference": image + "@" + digest,
                        }
                    ],
                    "deliverable_image": image,
                    "deliverable_digest": digest,
                },
                updated_at="2026-11-16 10:00:00",
                updated_by="test",
            )
            conn.commit()
        if args.lookup:
            historical = make_app_info(
                app_name="abacus",
                app_version="3.9.0.27",
                tests={"sanity": ["C500"], "dataset": ["C500"]},
            )
            historical["app_build"]["ubuntu22.04_amd64"] = historical["app_build"].pop(
                "ubuntu20.04_amd64"
            )
            historical["app_build"]["ubuntu22.04_amd64"]["os"] = "ubuntu22.04"
            historical["app_build"]["ubuntu22.04_amd64"]["build_target"] = "release, dbg"
            for cfg in historical["app_test"].values():
                cfg["supported_chip"] = {"C500": ["ubuntu22.04_amd64"]}
                cfg["img_target"] = "release"
                cfg["mount_dataset"] = True
                cfg["container_args"] = "--device=/dev/dri -u 0"
            historical["app_test"]["debug-sanity"] = {
                **historical["app_test"]["sanity"],
                "img_target": "dbg",
                "test_cmd": "run-debug-sanity",
            }
            if args.qa_report_pagination:
                historical["app_test"].update(
                    {
                        f"pagination{index}": {
                            **historical["app_test"]["sanity"],
                            "test_cmd": f"run-pagination-{index}",
                        }
                        for index in range(65)
                    }
                )
            seed_app(
                conn,
                "lookup-image",
                official_name="ABACUS",
                app_info=historical,
                commit_id="bb46c60",
            )
            catalog_service.store_app_info(
                conn,
                "lookup-image",
                make_app_info(app_name="abacus", app_version="4.0"),
                commit_id="new-head",
                source="test",
                user="app_rm",
            )
            from app.core.api.errors import ApiError

            def lookup_artifact(project, repository, digest):
                if repository.startswith("published-image"):
                    return published_artifacts[(project, repository, digest)]
                if repository not in (
                    "abacus-maca",
                    "abacus-maca-dbg",
                    "abacus-hpcc",
                    "abacus-hpcc-dbg",
                    "hpcg-maca",
                ):
                    return saved_artifact(project, repository, digest)
                if digest == "sha256:" + "e" * 64:
                    raise ValueError("Harbor 中未找到该镜像，请检查镜像名和 digest")
                if digest == "sha256:" + "d" * 64:
                    raise ApiError(502, "Harbor 查询失败（ReadTimeout），请稍后重试")
                tags = (
                    []
                    if digest == "sha256:" + "f" * 64
                    else [
                        "3.9.0.27-bb46c60-ubuntu22.04-amd64-3012",
                        "3.9.0.27-3.10.1.2-ubuntu22.04-amd64-3012",
                        "3.9.0.27-3.10.1.2-ubuntu22.04-amd64",
                    ]
                )
                architecture = "amd64"
                if repository == "hpcg-maca":
                    architecture = "arm64" if digest == "sha256:" + "b" * 64 else "amd64"
                    platform_tag = (
                        "ubuntu20.04-arm64" if architecture == "arm64" else "kylinv11-amd64"
                    )
                    tags = [f"0.9.0-bb46c60-{platform_tag}-3012"]
                return {
                    "digest": digest,
                    "tags": [{"name": tag} for tag in tags],
                    "extra_attrs": {"architecture": architecture},
                }

        if args.image_publications:
            from app.modules.release_lifecycle.cycles import publish_service as cycle_service
            from app.modules.release_lifecycle.qa import verdict_service as qa_service

            seed_app(
                conn,
                "image-published",
                official_name="Published Image",
                app_info=None,
                owners=["app_owner"],
            )
            for index in (1, 2):
                info = make_dependency_app_info("published-image")
                info["app_version"] = f"{index}.0"
                info["app_test"]["sanity"]["test_cmd"] = f"run-original-{index}"
                info["app_test"]["extra"] = {
                    **info["app_test"]["sanity"],
                    "test_cmd": f"extra-original-{index}",
                }
                catalog_service.store_app_info(
                    conn,
                    "image-published",
                    info,
                    commit_id=str(index) * 40,
                    source="test",
                    user="app_rm",
                    on_version_stored=entries_service.on_app_info_version,
                )
                release_id = seed_cycle(conn, name=f"image-publication-{index}")
                entry = seed_signup(
                    conn,
                    release_id,
                    "image-published",
                    target_version=f"{index}.0",
                    excluded_tests=["extra"] if index == 1 else [],
                )
                images = [
                    {
                        **build,
                        "reference": "harbor.sh.mxcr.io/hpc-release/"
                        f"{build['image_pattern'].replace('<hpc_version>', 'abcdef1')}@"
                        f"sha256:{digit * 64}",
                    }
                    for build, digit in zip(entry["delivery_builds"], "abcdef", strict=False)
                ]
                register_artifacts(images)
                published_infos[str(index) * 40] = info
                for image in images:
                    from app.modules.release_lifecycle.apps.domain.container_image import (
                        parse_base_image_reference,
                    )

                    parsed = parse_base_image_reference(image["reference"])
                    _, project, repository = parsed["image"].split("/", 2)
                    repository = repository.partition(":")[0]
                    pattern = image["image_pattern"].partition(":")[2]
                    published_artifacts[(project, repository, parsed["digest"])] = {
                        "digest": parsed["digest"],
                        "tags": [
                            {"name": pattern.replace("<hpc_version>", str(index) * 40)},
                            {"name": pattern.replace("<hpc_version>", f"3.10.0.{index}")},
                        ],
                    }
                qa_service.set_qa_status_batch(
                    conn,
                    release_id,
                    [
                        {
                            "app_id": "image-published",
                            "status": "has_issues",
                            "issue_note": f"original-QA-{index}",
                            "delivery_revision": entry["delivery_revision"],
                            "deliverable_images": images,
                        }
                    ],
                    user="app_qa",
                    role="QA",
                )
                close_qa(conn, release_id)
                cycle_service.publish(conn, release_id, user="app_rm", role="RM")
        if args.signup:
            from app.modules.release_lifecycle.cicd import request_service as cicd_service

            for app_id in [
                "own-ready-a",
                "own-ready-b",
                "own-race",
                "own-stopped",
                "own-missing",
                "own-stopping",
                "other-ready",
            ]:
                seed_app(
                    conn,
                    app_id,
                    official_name=app_id,
                    owners=["app_other"] if app_id == "other-ready" else ["app_owner"],
                    cicd_status="stopped" if app_id == "own-stopped" else "running",
                    app_info=None if app_id == "own-missing" else make_app_info(app_version="2.0"),
                )
            cicd_service.submit_request(
                conn,
                task_id="own-stopping",
                request_type="modify",
                payload={"status": {"old": "running", "new": "stopped"}},
                submitter="app_owner",
                submitter_role="Owner",
                submitter_display="Owner",
                source="app_workbench",
            )
            for index, name in enumerate(["signup-open-a", "signup-open-b"]):
                release_id = seed_cycle(conn, name=name)
                catalog = [
                    {"component": "Driver", "version": f"driver-{index}", "note": "驱动说明"},
                    {"component": "SDK", "version": f"sdk-{index}", "note": ""},
                    {"component": "PyTorch", "version": f"torch-{index}", "note": ""},
                ]
                from app.modules.release_lifecycle.cycles import (
                    environment_service as cycle_service,
                )

                cycle_service.save_environment(conn, release_id, catalog, user="app_rm", role="RM")
                if index == 0:
                    seed_signup(conn, release_id, "own-ready-b")
        if args.lookup:
            harbor.get_artifact = lookup_artifact

            def lookup_artifacts(project, repository, version):
                if repository == "abacus-maca":
                    return [lookup_artifact(project, repository, "sha256:" + "8d" * 32)]
                return []

            harbor.list_artifacts = lookup_artifacts
        if args.qa_commands or args.qa_report_pagination:
            if not conn.execute("SELECT 1 FROM releases WHERE name='3.9.0'").fetchone():
                seed_cycle(conn, name="3.9.0")
            release_id = seed_cycle(conn, name="3.10.1")
            entry = seed_signup(conn, release_id, "lookup-image")
            if args.platforms:
                seed_signup(conn, release_id, "platform-check")
            historical_id = conn.execute(
                "SELECT id FROM app_info_versions WHERE app_id='lookup-image' AND "
                "commit_id='bb46c60'"
            ).fetchone()[0]
            conn.execute(
                "UPDATE entries SET locked_version_id=? WHERE id=?", (historical_id, entry["id"])
            )
            if args.qa_commands:
                missing_release = seed_cycle(conn, name="3.10.2")
                missing_entry = seed_signup(conn, missing_release, "lookup-image")
                conn.execute(
                    "UPDATE entries SET locked_version_id=? WHERE id=?",
                    (historical_id, missing_entry["id"]),
                )
            conn.commit()
        if args.qa_report_pagination:
            from app.modules.release_lifecycle.qa.domain import qa_results
            from app.modules.release_lifecycle.qa.repo import qa_results_repo

            reference = "harbor.sh.mxcr.io/hpc-release/abacus-maca@sha256:" + "8d" * 32
            report_rows = [
                {
                    **dict.fromkeys(qa_results.WORKSHEET_COLUMNS, ""),
                    "app_id": "lookup-image",
                    "git_branch": "maca",
                    "hpc_version": "3.10.1.2",
                    "app_version": "3.9.0.27",
                    "arch": "x86",
                    "OS": "ubuntu22.04",
                    "GPU": "C500",
                    "test_name": f"pagination{index}",
                    "qa_digest": reference,
                    "qa_result": index,
                    "qa_env": "C500_server_1",
                    "qa_status": "pass" if index < 60 else "fail",
                }
                for index in range(65)
            ]
            qa_results_repo.save(
                conn,
                filename="pagination.xlsx",
                content=b"test-only",
                environments=["C500_server_1"],
                uploaded_at="2026-11-15 12:30:00",
                uploaded_by="app_qa",
                rows=[
                    (qa_results.worksheet_result_key(row), row, reference) for row in report_rows
                ],
            )
            conn.commit()
        conn.close()

        def head_commit(url, *_args, **_kwargs):
            if url.endswith("hpc_info-error"):
                raise RuntimeError("Gerrit 测试连接失败")
            return "expanded-head"

        gerrit.head_commit = head_commit

        def fetch_app_info(url, commit, **_kwargs):
            if url.rsplit("/hpc_", 1)[-1] in dependency_infos:
                return dependency_infos[url.rsplit("/hpc_", 1)[-1]]
            if args.image_publications and url.endswith("hpc_image-published"):
                return json.dumps(published_infos[commit])
            if args.platforms and url.endswith("hpc_platform-check"):
                return json.dumps(platform_info)
            if args.lookup and url.endswith("hpc_lookup-image"):
                return json.dumps(historical)
            return json.dumps(make_app_info(app_version="2.0", chips=["c500", "c600"]))

        gerrit.fetch_app_info_at = fetch_app_info
        uvicorn.run(create_app(), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
