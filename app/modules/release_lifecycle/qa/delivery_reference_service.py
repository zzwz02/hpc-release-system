"""Read-time delivery tag completion; never rewrite persisted image references."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

from app.core.api.errors import ApiError
from app.integrations import harbor
from app.integrations.read_session import read_session
from app.modules.release_lifecycle.apps.domain import image_lookup
from app.modules.release_lifecycle.qa.domain import qa_results
from app.modules.release_lifecycle.qa.domain.test_commands import (
    image_tag_version,
    replace_command_image,
    select_image_tag,
)

TAG_LOOKUP_WORKERS = 16


def _tags(reference: str) -> list[str] | Exception:
    try:
        image = image_lookup.parse_lookup_image(reference)
        if not harbor.is_allowed_host(image["host"]):
            raise ValueError(f"仅支持 {harbor.allowed_hosts_label()} 的镜像")
        artifact = harbor.get_artifact(image["project"], image["repository"], image["digest"])
        return [
            tag["name"]
            for tag in artifact.get("tags") or []
            if isinstance(tag, dict) and isinstance(tag.get("name"), str)
        ]
    except (ValueError, RuntimeError, ApiError) as exc:
        return exc


def _pin_delivery(row: dict[str, Any], tags: dict[str, list[str] | Exception]) -> dict[str, Any]:
    reference = row.get("delivery_reference", "")
    if not reference or ":" in reference.split("@", 1)[0].rsplit("/", 1)[-1]:
        return row
    try:
        pattern = row.get("image_pattern", "").partition(":")[2]
        if not pattern:
            raise ValueError("缺少构建配置，无法确定实际 tag")
        actual = tags[reference]
        if isinstance(actual, Exception):
            raise actual
        versions = {
            version
            for tag in actual
            if (version := image_tag_version(pattern, tag))
            and row["hpc_version"] in qa_results.hpc_families(version)
        }
        tag = select_image_tag(pattern, actual, versions)
        address, digest = reference.split("@", 1)
        tagged = f"{address}:{tag}@{digest}"
        result = {**row, "delivery_reference": tagged, "image": tagged}
        if row.get("command"):
            result["command"] = replace_command_image(row["command"], reference, tagged)
        return result
    except (ValueError, RuntimeError, ApiError) as exc:
        return {**row, "reference_error": str(exc)}


def resolve_references(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Reuse artifact reads within this request and preserve explicitly recorded tags."""
    references = list(
        dict.fromkeys(
            row["delivery_reference"]
            for row in rows
            if row.get("delivery_reference")
            and row.get("image_pattern")
            and ":" not in row["delivery_reference"].split("@", 1)[0].rsplit("/", 1)[-1]
        )
    )
    with read_session() as batch, ThreadPoolExecutor(max_workers=TAG_LOOKUP_WORKERS) as pool:
        tags = dict(
            zip(
                references,
                pool.map(lambda ref: batch.run(_tags, ref), references),
                strict=True,
            )
        )
    return [_pin_delivery(row, tags) for row in rows]
