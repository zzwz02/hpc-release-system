"""Reconcile immutable build attempts, never fill today's gaps from an older image."""

from __future__ import annotations

from collections import Counter, defaultdict
from functools import lru_cache
import re

from app.modules.release_lifecycle.cicd.gate_service import _repo

OS_LABELS = {
    "ubuntu18.04": "ub18",
    "ubuntu20.04": "ub20",
    "ubuntu22.04": "ub22",
    "ubuntu24.04": "ub24",
    "rocky10": "rl10",
    "debian12": "ub20",
    "kylinv11": "ky11",
    "kylinv10": "ky10",
    "kylin2309a": "ky2309a",
    "centos7": "ce7",
    "centos8": "ce8",
    "centos9": "ce9",
}
ALIASES = {"htx201": "hpcc", "mxc500": "maca", "insic100p": "insicc"}
TERMINAL = {"passed", "failed", "aborted", "timeout", "cancel", "exception"}
CANCELED = {"aborted", "not_built", "unstable", "cancelled"}
repo_name = lru_cache(maxsize=2048)(_repo)


def arch(value):
    return {"amd64": "x86", "x86_64": "x86", "arm64": "arm", "aarch64": "arm"}.get(value, value)


def identity(r):
    return repo_name(r.get("git_url") or ""), (r.get("git_branch") or "").removeprefix(
        "refs/heads/"
    )


def project(r):
    raw = (r.get("maca_project") or "").lower()
    return ALIASES.get(raw, raw)


def job(r):
    return r["job_name"], int(r["build_number"])


def digest(value):
    return (value or "").split("@")[-1].strip()


def same_commit(a, b):
    if not a or not b or min(len(a), len(b)) < 7:
        return False
    return a.lower().startswith(b.lower()) or b.lower().startswith(a.lower())


def candidates(info, rules, proj, cpu, mode):
    """Match Tools.initAppInfo / needTestLabel / test, including the release-only skip."""
    ready, ignored, plan = {}, set(), []
    name = str(info.get("app_name", "")).lower()
    labels = {
        alias: label
        for label, aliases in (info.get("platforms") or {}).items()
        for alias in aliases
    }
    for alias, b in (info.get("app_build") or {}).items():
        if b.get("enabled") is False or arch(b.get("arch")) != cpu:
            continue
        chips = {c.upper() for c in b.get("supported_chip") or [] if isinstance(c, str)}
        chips = {c for c in chips if rules.get(c, {}).get("project") == proj}
        if not chips or ("platforms" in info and alias not in labels):
            continue
        label = labels.get(alias) or OS_LABELS.get(b.get("os"), b.get("os", "")) + "_" + cpu
        targets = {v.strip() for v in (b.get("build_target") or "").split(",")}
        ready[alias] = (chips, targets, label)
    for case, c in (info.get("app_test") or {}).items():
        if (
            c.get("enabled") is False
            or c.get("test_period") not in (None, "daily")
            or (mode == "release" and c.get("ignore_release"))
        ):
            continue
        for chip, values in (c.get("supported_chip") or {}).items():
            chip = chip.upper()
            rule = rules.get(chip)
            if not rule or rule["project"] != proj:
                continue
            if not rule["enabled"] or (rule["apps"] and name not in rule["apps"]):
                ignored.add(chip)
                continue
            for alias in dict.fromkeys(values or []):
                if alias not in ready:
                    continue
                chips, targets, label = ready[alias]
                target = c.get("img_target") or "release"
                if chip not in chips or target not in targets:
                    continue
                modes = ["ON"]
                if c.get("test_eccoff") and rule["ecc_off"] and chip not in ("X301", "N300"):
                    modes.append("OFF")
                for ecc in modes:
                    plan.append(
                        dict(
                            chip=chip,
                            platform=label,
                            alias=alias,
                            target=target,
                            case=case,
                            ecc=ecc,
                            resource=c.get("test_gres") or "",
                        )
                    )
    return ready, sorted(ignored), plan


def artifact_attempts(data):
    """Fold observations by Jenkins job and number. A single matrix result is not success."""
    builds, tests, problems = {}, {}, []

    def attempt(event):
        key = job(event)
        return builds.setdefault(key, {"status": "observed", **event, "images": {}, "failures": []})

    def add_image(run, image):
        run["images"][(image["image_alias"], image["image_target"])] = image

    for b in data["builds"]:
        attempt(b)
    for e in data["events"]:
        phase = e["phase"]
        if phase in ("test_start", "entered", "lookup_failed"):
            test = tests.setdefault(job(e), {**e, "entered": []})
            if phase == "test_start":
                test.update(
                    {k: e[k] for k in ("task_result", "task_url", "report_error") if k in e}
                )
            if phase == "entered":
                test["entered"].append((e["platform"], e.get("ecc")))
            elif phase == "lookup_failed":
                test["lookup_failed"] = True
            continue
        b = attempt(e)
        if phase == "build_start":
            b["started_at"] = e["started_at"]
            if b["status"] == "observed":
                b["status"] = "started"
        elif phase == "plan":
            b["plan"] = e["plan"]
        elif phase == "gate" and e.get("reason") != "allowed":
            b["status"] = "gate"
            b["reason"] = e.get("reason")
        elif phase == "artifacts":
            for image in e["images"]:
                add_image(b, image)
        if e.get("commit"):
            b["commit"] = e["commit"]
    for f in data["failures"]:
        if f["job_type"] == "test" or f["job_name"].lower().endswith("_test"):
            problems.append(f)
            continue
        b = attempt({**f, "started_at": f["created_at"]})
        b["failures"].append(f)
        if b["status"] not in ("success", "skipped", "gate"):
            b["status"] = "gate" if f["record_source"] == "release_gate" else "failure"
    for image in data["images"]:
        number = (image.get("image_tag") or "").rsplit("-", 1)[-1]
        if not number.isdigit():
            continue
        key = image["job_name"], int(number)
        # Some MySQL records contain JOB_BASE_NAME rather than the folder path.
        if key not in builds:
            matches = [k for k in builds if k[1] == key[1] and k[0].split("/")[-1] == key[0]]
            if len(matches) == 1:
                key = matches[0]
        b = builds.get(key) or attempt({**image, "build_number": key[1], "status": "observed"})
        if project(b) == project(image) and b["maca_version"] == image["maca_version"]:
            add_image(b, image)
            b["started_at"] = min(b["started_at"], image["started_at"])
            if not b.get("commit") and re.fullmatch(
                "[a-fA-F0-9]{7,40}", image.get("git_commit") or ""
            ):
                b["commit"] = image["git_commit"]
    for b in builds.values():
        if b.get("source_kind") == "git":
            b["commit"] = b["source_revision"]
        if b["status"] == "success" and not b.get("published"):
            b["status"] = "unconfirmed"
        if (
            b["status"] == "unconfirmed"
            and b.get("finish") == "SUCCESS"
            and not b.get("published")
            and not b["images"]
        ):
            b["status"] = "no_output"
    return list(builds.values()), tests, problems


def matches(r, app, group):
    ver, pr, cpu = group
    return (
        r.get("maca_version") == ver
        and project(r) == pr
        and arch(r.get("arch")) == cpu
        and identity(r) == identity(app)
    )


def measure(run, app, group, rules, mode, evidence, start, stop, open_window):
    batches, mysql, tests, issues = evidence
    ver, pr, cpu = group
    info = run.get("plan") or run.get("commit_info") or app["info"]
    ready, ignored, plan = candidates(info, rules, pr, cpu, mode)
    row = dict(
        number=run["build_number"],
        job=run["job_name"],
        url=run.get("url"),
        started=run["started_at"],
        commit=run.get("commit", ""),
        status=run["status"],
        reason=run.get("reason", ""),
        reference=run.get("reference"),
        failures=run["failures"],
        tasks=[],
        items=[],
        skipped=[],
        ignored=ignored,
        source="构建快照"
        if run.get("plan")
        else ("按提交匹配" if run.get("commit_info") else "工作台配置"),
        images=[
            dict(alias=k[0], target=k[1], digest=digest(v.get("image_digest")))
            for k, v in run["images"].items()
        ],
    )
    historical = run["status"] in ("observed", "unconfirmed") and bool(run["images"])
    if run["status"] != "success" and not historical:
        if run["status"] in CANCELED:
            row["status"] = "cancelled"
        return row
    if not info.get("app_name") or info.get("include") or not info.get("app_build"):
        row["status"] = "config"
        return row
    if not run["images"]:
        row["status"] = "unknown_images"
        return row

    def in_window(when):
        return start <= when and (not stop or when < stop)

    relevant = {
        k: v for k, v in tests.items() if matches(v, app, group) and in_window(v["started_at"])
    }
    for t in relevant.values():
        row["tasks"].append(
            dict(
                number=t["build_number"],
                job=t["job_name"],
                chip=t.get("chip", "").upper(),
                resource=t.get("resource", ""),
                entered=t["entered"],
                task_url=t.get("task_url"),
                task_result=t.get("task_result"),
                report_error=t.get("report_error"),
                lookup_failed=t.get("lookup_failed", False),
            )
        )
    for f in issues:
        if matches(f, app, group) and (
            job(f) in relevant or (job(f) not in tests and in_window(f["created_at"]))
        ):
            row["failures"].append(f)
    # Historical failures can lack a receipt with HOST_TYPE. Display the stage
    # as a clue without assigning the failure to either resource group.
    unassigned = {
        (f.get("chip") or "").upper(): f
        for f in row["failures"]
        if f["record_source"] != "test_case_result" and job(f) not in tests
    }

    def mysql_key(item):
        image = run["images"].get((item["alias"], item["target"])) or {}
        return (
            item["chip"],
            item["platform"],
            item["ecc"],
            item["case"],
            digest(image.get("image_digest")),
        )

    aliases = Counter(mysql_key(i) for i in plan)
    for item in plan:
        alias, target, chip = item["alias"], item["target"], item["chip"]
        image = run["images"].get((alias, target))
        chips = (image or {}).get("image_chips") or (image or {}).get("app_chip") or ""
        if not image or (chips and chip not in {c.strip().upper() for c in chips.split(",")}):
            row["skipped"].append(item)
            continue
        sha = digest(image.get("image_digest"))
        key = (ver, chip, cpu, item["platform"], item["ecc"], item["case"])
        found = {}
        conflicting_jobs = set()
        for result in batches.get((*key, alias), ()):
            when = result["build_started_at"]
            if not matches(result, app, group) or not in_window(when):
                continue
            task = tests.get(job(result))
            actual = digest(result.get("image_digest"))
            if sha and actual and sha != actual:
                continue
            if task and task.get("resource", "") != item["resource"]:
                if sha and actual:
                    conflicting_jobs.add(result["job_name"].split("/")[-1])
                continue
            if not (sha and actual) and (
                not task
                or not result.get("image")
                or not image.get("image_tag")
                or not run.get("unique_batch")
            ):
                continue
            if not (sha and actual):
                tag = image["image_tag"].rsplit("-", 1)[0]
                if not result["image"].endswith(":" + tag):
                    continue
            found.update(
                cicd=result["status"],
                test_number=result["build_number"],
                test_job=result["job_name"],
            )
        # MySQL has no alias column. A shared digest cannot cover two aliases.
        if sha and aliases[mysql_key(item)] == 1:
            for record in mysql.get((*key, sha), ()):
                # MySQL cannot disambiguate two runs of a job. Do not use it to
                # override a known mismatch between the case and the requested GPU count.
                if (record.get("job_name") or "").split("/")[-1] in conflicting_jobs:
                    continue
                if (record.get("app_name") or "").lower() == info["app_name"].lower() and in_window(
                    record["started_at"]
                ):
                    found["mysql"] = record["status"]
        branch = [
            t for t in row["tasks"] if t["chip"] == chip and t["resource"] == item["resource"]
        ]
        linked = [
            f
            for f in row["failures"]
            if f["record_source"] != "test_case_result"
            and any(job(f) == (t["job"], t["number"]) for t in branch)
        ]
        if not found:
            if branch and all(t.get("task_result") == "ABORTED" for t in branch):
                found["missing"] = "任务已中止，未收到用例结果"
                found["task_aborted"] = True
            elif linked and not any(
                (item["platform"], item["ecc"]) in t["entered"] for t in branch
            ):
                found["missing"] = "任务失败，平台待核实"
            elif any(t["lookup_failed"] for t in branch):
                found["missing"] = "未找到构建镜像"
            elif branch:
                found["missing"] = (
                    "已进入测试，缺结果"
                    if any((item["platform"], item["ecc"]) in t["entered"] for t in branch)
                    else "已启动，未见测试入口"
                )
            elif chip in unassigned:
                f = unassigned[chip]
                found["missing"] = f"同芯片有异常记录 #{f['id']}，资源和平台待核实"
            else:
                found["missing"] = "待测试" if open_window else "未发现启动记录"
        if len(branch) == 1 and not found.get("cicd") and branch[0].get("task_url"):
            t = branch[0]
            found.update(test_job=t["job"], test_number=t["number"], test_url=t["task_url"])
            if t.get("report_error"):
                found["report_error"] = t["report_error"]
        item.update(found)
        row["items"].append(item)
    items = row["items"]
    count = sum(1 for i in items if not i.get("missing"))
    if historical:
        row["status"] = "history"
    elif not items:
        row["status"] = "no_images" if row["skipped"] else ("excluded" if ignored else "no_tests")
    elif count == len(items):
        row["status"] = "complete"
    elif count:
        row["status"] = "partial"
    elif any("失败" in i["missing"] or "未找到" in i["missing"] for i in items):
        row["status"] = "prep_failed"
    elif any(i["chip"] in unassigned for i in items):
        row["status"] = "test_failed"
    else:
        applicable = {(i["chip"], i["resource"]) for i in items}
        started = any((t["chip"], t["resource"]) in applicable for t in row["tasks"])
        row["status"] = "pending_test" if open_window else ("no_results" if started else "no_start")
    return row


def reconcile(catalog, data, mode, version, open_window, sealed=False):
    rules = catalog["policy"]["rules"]
    builds, tests, issues = artifact_attempts(data)
    batches, mysql = defaultdict(list), defaultdict(list)
    for bucket in ("batches", "mysql"):
        for b in data[bucket]:
            if not all(b.get(k) for k in ("maca_version", "chip", "arch", "platform", "ecc_state")):
                continue
            key = (
                b["maca_version"],
                b["chip"].upper(),
                arch(b["arch"]),
                b["platform"],
                b["ecc_state"].upper(),
            )
            if bucket == "batches":
                for case in b["cases"]:
                    if case["status"].lower() in TERMINAL:
                        batches[(*key, case["name"], b["image_alias"])].append({**b, **case})
            elif (b.get("status") or "").lower() in TERMINAL:
                mysql[(*key, b["name"], digest(b["image_digest"]))].append(b)
    versions = sorted({b["maca_version"] for b in builds if b.get("maca_version")}, reverse=True)
    if mode == "master" and version and version not in versions:
        raise ValueError("所选日期没有此 MACA_VERSION 的构建记录")
    apps = catalog["apps"]
    by_app = defaultdict(list)
    xml = defaultdict(list)
    for a in apps:
        xml[identity(a)[0]].append(identity(a))
    for b in builds:
        ident = identity(b)
        if ident[0].endswith(".xml") and len(xml[ident[0]]) == 1 and b["status"] == "observed":
            ident = xml[ident[0]][0]
        if not version or b.get("maca_version") == version:
            by_app[ident].append(b)
    rows = []
    for app in apps:
        info = app["info"]
        for b in by_app[identity(app)]:
            if b.get("commit") and app.get("by_commit"):
                b["commit_info"] = app["by_commit"].get(b["commit"].lower())
        groups = defaultdict(list)
        for b in by_app[identity(app)]:
            if b.get("maca_version") and project(b) and b.get("arch"):
                groups[(b["maca_version"], project(b), arch(b["arch"]))].append(b)
        projects = {v["project"] for v in rules.values() if v["enabled"]}
        planned = {p for p in projects if candidates(info, rules, p, "x86", mode)[0]}
        for v in [version] if version else versions or [""]:
            for p in planned:
                groups.setdefault((v, p, "x86"), [])
        if not groups:
            groups[(version or (versions[0] if versions else ""), "", "x86")] = []
        for group, runs in groups.items():
            v, p, cpu = group
            ready, ignored, planned_cases = candidates(info, rules, p, cpu, mode)
            if not ready and runs and all(b["status"] == "no_output" for b in runs) and planned:
                continue
            runs.sort(key=lambda r: (r["started_at"], r["build_number"]))
            history = []
            success = []
            batches_with_images = [x for x in runs if x["status"] == "success" or x["images"]]
            for n, b in enumerate(runs):
                b["unique_batch"] = len(batches_with_images) == 1
                stop = next(
                    (
                        x["started_at"]
                        for x in runs[n + 1 :]
                        if x["status"] == "success" or x["images"]
                    ),
                    None,
                )
                item = measure(
                    b,
                    app,
                    group,
                    rules,
                    mode,
                    (batches, mysql, tests, issues),
                    b["started_at"],
                    stop,
                    open_window,
                )
                history.append(item)
                if b["status"] == "success":
                    success.append(n)
            current = success[-1] if success else len(history) - 1
            state = (
                history[current]["status"]
                if history
                else ("pending_build" if open_window else "no_build")
            )
            if not history and not ready:
                state = (
                    "config"
                    if not info.get("app_name") or info.get("include")
                    else "not_applicable"
                )
            if mode == "release":
                commit = app.get("commit_id")
                if not commit:
                    state = "config"
                    current = -1
                elif history:
                    matched = [i for i, h in enumerate(history) if same_commit(h["commit"], commit)]
                    published = [i for i in matched if i in success]
                    if published or matched:
                        current = (published or matched)[-1]
                        state = history[current]["status"]
                    elif (
                        history[-1]["status"]
                        in ("gate", "failure", "started", "running", "finishing", "cancelled")
                        and not history[-1]["commit"]
                    ):
                        current = len(history) - 1
                        state = history[current]["status"]
                    else:
                        current = -1
                        state = "changed" if any(h["commit"] for h in history) else "unverified"

                if (sealed or app.get("locked")) and not history:
                    state = "locked"
            rows.append(
                dict(
                    app_id=app["id"],
                    name=app["official_name"] or app["id"],
                    owners=app["owners"],
                    repo=app["git_url"],
                    branch=app["git_branch"],
                    expected_commit=app.get("commit_id"),
                    app_name=info.get("app_name", ""),
                    app_version=info.get("app_version", ""),
                    version=v,
                    project=p,
                    arch=cpu,
                    locked=bool(app["locked"]),
                    status=state,
                    current=current,
                    history=history[::-1],
                    planned=planned_cases if current < 0 or not history[current]["items"] else [],
                    aliases=list(ready),
                    ignored=ignored,
                )
            )
            rows[-1]["current"] = len(history) - 1 - current if current >= 0 else -1
    return {"versions": versions, "rows": rows, "warning": data.get("warning", "")}
