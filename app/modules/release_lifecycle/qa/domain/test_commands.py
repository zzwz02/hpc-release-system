"""Shared image naming, platform selection and Docker command assembly."""

from __future__ import annotations

import io
import itertools
import re
import shlex
from typing import Any

from app.modules.release_lifecycle.qa.domain.test_platforms import (
    build_platforms,
    normalize_arch,
    release_tests,
    test_platforms,
)
from app.modules.release_lifecycle.qa.domain.test_platforms import (
    build_target_matches as build_target_matches,
)
from app.modules.release_lifecycle.qa.domain.test_platforms import (
    split_values as split_image_values,
)


def denormalize_arch(value: Any) -> str:
    arch = normalize_arch(value)
    if arch == "arm64":
        return "arm"
    if arch == "amd64":
        return "x86"
    return arch


IMAGE_TARGET_SUFFIX = {
    "release": "maca",
    "dbg": "maca-dbg",
}


def image_tag_matches(pattern: str, tag: str, *, hpc_version: str | None = None) -> bool:
    """Match a generated tag, including the optional Jenkins build number."""
    version = re.escape(hpc_version) if hpc_version is not None else r"[^\s:/-]+"
    expected = re.escape(pattern).replace(re.escape("<hpc_version>"), version)
    return re.fullmatch(expected + r"(?:-\d+)?", tag) is not None


def image_tag_version(
    pattern: str, tag: str, *, allow_build_number: bool = True
) -> str | None:
    """Extract the version/commit slot using the complete app_info tag pattern."""
    expected = re.escape(pattern).replace(re.escape("<hpc_version>"), r"(?P<version>[^\s:/-]+)")
    suffix = r"(?:-\d+)?" if allow_build_number else ""
    match = re.fullmatch(expected + suffix, tag)
    return match.groupdict().get("version") if match else None


def select_image_tag(pattern: str, tags: list[str], versions: set[str] | None = None) -> str:
    """Choose an actual build tag, preferring its highest version and unnumbered alias."""
    matches = [
        (tag, version)
        for tag in tags
        if (version := image_tag_version(pattern, tag)) is not None
        and (not versions or version in versions)
    ]
    if not matches:
        raise ValueError("镜像缺少与 HPC 版本及构建配置匹配的实际 tag")
    numeric = {version for _, version in matches if re.fullmatch(r"\d+(?:\.\d+)+", version)}
    version = (
        max(numeric, key=lambda value: tuple(map(int, value.split("."))))
        if numeric
        else matches[0][1]
    )
    base = pattern.replace("<hpc_version>", version)
    return min(
        (tag for tag, value in matches if value == version),
        key=lambda tag: (tag != base, -int(tag[len(base) + 1 :]) if tag != base else 0, tag),
    )


def replace_command_image(command: str, reference: str, replacement: str) -> str:
    """Replace the generated Docker image operand, leaving quoted scripts untouched."""
    instream = io.StringIO(command)
    lexer = shlex.shlex(instream, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    tokens, start = [], 0
    for token in lexer:
        end = instream.tell()
        tokens.append((token, start, end))
        start = end
    for i, (token, start, end) in enumerate(tokens[:-2]):
        if token == reference and [item[0] for item in tokens[i + 1 : i + 3]] == ["sh", "-c"]:
            offset = command.rfind(reference, start, end)
            if offset >= 0:
                return command[:offset] + replacement + command[offset + len(reference) :]
    raise ValueError("无法定位自动命令的 Docker 镜像参数")


def image_field_options(raw: dict[str, Any], build_cfg: dict[str, Any], field: str) -> list[str]:
    if field == "sdk_version":
        return ["<hpc_version>"]
    if field in ("app_name", "app_version"):
        value = raw.get(field)
        if value in (None, ""):
            value = build_cfg.get(field)
    else:
        value = build_cfg.get(field)
        if value in (None, ""):
            value = raw.get(field)
    values = split_image_values(value)
    return values or [""]


def image_values_for_build(
    raw: dict[str, Any],
    build_cfg: dict[str, Any],
    image_target: str,
) -> list[tuple[str, str]]:
    suffix = IMAGE_TARGET_SUFFIX.get(image_target)
    if not suffix:
        return []
    name_fields = [
        image_field_options(raw, build_cfg, "app_name"),
        image_field_options(raw, build_cfg, "spec"),
        [suffix],
    ]
    app_versions = image_field_options(raw, build_cfg, "app_version")
    sdk_versions = image_field_options(raw, build_cfg, "sdk_version")
    pytorch_labels = image_field_options(raw, build_cfg, "pytorch_label")
    python_labels = image_field_options(raw, build_cfg, "python_label")
    os_values = image_field_options(raw, build_cfg, "os")
    arch_values = image_field_options(raw, build_cfg, "arch")

    images: list[tuple[str, str]] = []
    for name_parts in itertools.product(*name_fields):
        image_name = "-".join(part for part in name_parts if part)
        if not image_name:
            continue
        for (
            app_version,
            sdk_version,
            pytorch_label,
            python_label,
            os_value,
            arch,
        ) in itertools.product(
            app_versions, sdk_versions, pytorch_labels, python_labels, os_values, arch_values
        ):
            tag_parts = [app_version, sdk_version, pytorch_label, python_label, os_value, arch]
            tag = "-".join(part for part in tag_parts if part)
            image = f"{image_name}:{tag}" if tag else image_name
            images.append((denormalize_arch(arch), image))
    return images


def docker_cmd(test_cfg: dict[str, Any], docker_image: str | None = None) -> str:
    container_args = str(test_cfg.get("container_args") or "").strip()
    test_cmd = str(test_cfg.get("test_cmd") or "").strip()
    img_target = str(test_cfg.get("img_target") or "").strip().lower()
    if docker_image is not None:
        image = docker_image
    else:
        image = f"[docker_image_{img_target}]" if img_target else "[docker_image]"
    parts = ["docker run --pull always --rm -e MACA_PERF_DIR=/tmp"]
    if test_cfg.get("mount_dataset"):
        parts.append("-v /pde_hpc/dataset:/hpc_dataset:ro")
    if container_args:
        parts.append(container_args)
    parts.append(image)
    quoted_command = "'" + test_cmd.replace("'", "'\"'\"'") + "'"
    parts.append(f"sh -c {quoted_command}")
    return " ".join(parts)


def performance_fields(test_cfg: dict[str, Any]) -> dict[str, str]:
    return {
        field: "" if test_cfg.get(field) is None else str(test_cfg[field])
        for field in ("perf_golden", "perf_unit")
    }


def command_rows(raw: dict[str, Any], excluded: set[str] | None = None) -> list[dict[str, Any]]:
    rows = []
    platforms = build_platforms(raw)
    for path, cfg in release_tests(raw):
        if path in (excluded or set()):
            continue
        for platform in test_platforms(raw, cfg, platforms=platforms):
            for target in platform["image_targets"]:
                for _, image in image_values_for_build(raw, platform["config"], target):
                    rows.append(
                        {
                            **{
                                key: value
                                for key, value in platform.items()
                                if key not in ("config", "image_targets")
                            },
                            "test": path,
                            "image_target": target,
                            "image": image,
                            "command": docker_cmd(cfg, image),
                            **performance_fields(cfg),
                        }
                    )
    return rows
