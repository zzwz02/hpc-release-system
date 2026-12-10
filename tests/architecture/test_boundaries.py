"""AST-enforced architectural boundary tests (SPEC.md §2.4).

Five structural rules verified over ``app/`` without external linters:
1. No cross-subsystem internal imports (must import ``app.modules.<B>.public``).
2. Acyclic subsystem DAG + clean ``app/core/`` & ``app/integrations/`` layers.
3. No raw SQL outside ``app/core/db/``, repositories, schemas, or ``archive_repo.py``.
4. Thin routers (no ``app.integrations.*``, no repositories, no ``.execute``/``transaction(``).
5. No module-level background singletons in ``app/core/`` or ``app/modules/``.

``LEGACY_EXEMPT_PREFIXES`` lists legacy paths not yet migrated into
``app/modules/`` during Phase 2; it shrinks across Phases 3A-3D and must be
empty at Phase 3E exit. ``app/core/`` has ZERO exemptions.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
APP_ROOT = PROJECT_ROOT / "app"
MODULES_ROOT = APP_ROOT / "modules"

SUBSYSTEMS = frozenset({"platform", "release_lifecycle", "cicd_agent", "jira_agent", "ai_tools"})

ALLOWED_DAG_EDGES: dict[str, frozenset[str]] = {
    "platform": frozenset(),
    "release_lifecycle": frozenset({"platform"}),
    "cicd_agent": frozenset({"platform"}),
    "jira_agent": frozenset({"platform"}),
    "ai_tools": frozenset({"platform", "release_lifecycle"}),
}

LEGACY_APP_PREFIXES = (
    "app.api",
    "app.services",
    "app.domain",
    "app.repositories",
    "app.db",
)

_INTEGRATION_FORBIDDEN_PREFIXES = (
    "app.modules",
    "app.domain",
    "app.services",
    "app.repositories",
    "app.db",
)

# Permanent compatibility shims retained solely for unmodified deploy/ scripts.
_DEPLOY_COMPAT_SHIMS = frozenset({"app/integrations/knowledge_runtime.py"})

# Transitional exemptions while legacy directories are migrated in Phases 3A-3E.
# app/core/ MUST NEVER appear here.
LEGACY_EXEMPT_PREFIXES: tuple[str, ...] = ()

_SQL_DML_DDL_RE = re.compile(
    r"\b("
    r"SELECT\s+.+?\s+FROM"
    r"|INSERT\s+INTO"
    r"|UPDATE\s+[A-Za-z_][A-Za-z0-9_]*\s+SET"
    r"|DELETE\s+FROM"
    r"|CREATE\s+(?:UNIQUE\s+)?(?:TABLE|INDEX|TRIGGER)"
    r"|ALTER\s+TABLE"
    r")\b",
    re.IGNORECASE | re.DOTALL,
)

_SINGLETON_SUFFIX_RE = re.compile(r"(Runner|Poller|Registry|Manager)$")
_SINGLETON_EXACT_NAMES = frozenset({"ProcessPoolExecutor", "ThreadPoolExecutor"})


def _rel(path: Path) -> str:
    return path.relative_to(PROJECT_ROOT).as_posix()


def _is_exempt(path: Path) -> bool:
    rel = _rel(path)
    return any(rel.startswith(prefix) for prefix in LEGACY_EXEMPT_PREFIXES)


def _iter_py_files(root: Path) -> list[Path]:
    if not root.exists():
        return []
    return sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)


def _module_dotted_name(path: Path) -> str:
    rel = path.relative_to(PROJECT_ROOT).with_suffix("")
    parts = list(rel.parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _resolve_import_from(current_file: Path, node: ast.ImportFrom) -> list[str]:
    """Resolve an ImportFrom node into full dotted target module/symbol paths."""
    if node.level == 0:
        base = node.module or ""
    else:
        current_mod = _module_dotted_name(current_file)
        pkg_parts = (
            current_mod.split(".")
            if current_file.name == "__init__.py"
            else current_mod.split(".")[:-1]
        )
        up = node.level - 1
        anchor = pkg_parts[: len(pkg_parts) - up] if up <= len(pkg_parts) else []
        base = ".".join([*anchor, node.module]) if node.module else ".".join(anchor)

    if not base:
        return []
    targets = [base]
    for alias in node.names:
        if alias.name != "*":
            targets.append(f"{base}.{alias.name}")
    return targets


def _iter_imports(path: Path, tree: ast.AST) -> list[tuple[int, str]]:
    """Return ``(lineno, dotted_target)`` for every import in *tree*."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            for target in _resolve_import_from(path, node):
                found.append((node.lineno, target))
    return found


def _subsystem_of(path: Path) -> str | None:
    try:
        rel = path.relative_to(MODULES_ROOT)
    except ValueError:
        return None
    return rel.parts[0] if rel.parts else None


def _is_sql_allowed_file(path: Path) -> bool:
    rel = _rel(path)
    if rel.startswith("app/core/db/"):
        return True
    parts = path.relative_to(APP_ROOT).parts
    if "repositories" in parts or "schema" in parts:
        return True
    stem = path.stem
    return stem == "repo" or stem.endswith("_repo") or "repo" in parts


def _is_router_file(path: Path) -> bool:
    return path.stem == "router" or path.stem.endswith("_router") or "routers" in path.parts


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def test_rule1_no_cross_subsystem_internal_imports() -> None:
    """Inside app/modules/<A>, imports from app.modules.<B> (B != A) must target .public."""
    violations: list[str] = []
    for path in _iter_py_files(MODULES_ROOT):
        if _is_exempt(path):
            continue
        owner = _subsystem_of(path)
        if not owner:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    parts = alias.name.split(".")
                    if len(parts) >= 3 and parts[:2] == ["app", "modules"]:
                        target_sub = parts[2]
                        if target_sub != owner and target_sub in SUBSYSTEMS:
                            if len(parts) < 4 or parts[3] != "public":
                                violations.append(
                                    f"{_rel(path)}:{node.lineno} imports internal target "
                                    f"{alias.name!r} (must use app.modules.{target_sub}.public)"
                                )
            elif isinstance(node, ast.ImportFrom):
                targets = _resolve_import_from(path, node)
                if not targets:
                    continue
                base = targets[0]
                parts = base.split(".")
                if parts == ["app", "modules"]:
                    for alias in node.names:
                        if alias.name != owner and (alias.name in SUBSYSTEMS or alias.name == "*"):
                            violations.append(
                                f"{_rel(path)}:{node.lineno} imports subsystem package "
                                f"'app.modules.{alias.name}' "
                                f"(must use app.modules.{alias.name}.public)"
                            )
                    continue
                if len(parts) < 3 or parts[:2] != ["app", "modules"]:
                    continue
                target_sub = parts[2]
                if target_sub == owner or target_sub not in SUBSYSTEMS:
                    continue
                if len(parts) == 3:
                    # `from app.modules.<B> import public` -> only `public` is allowed.
                    for alias in node.names:
                        if alias.name != "public":
                            violations.append(
                                f"{_rel(path)}:{node.lineno} imports internal symbol "
                                f"'app.modules.{target_sub}.{alias.name}' "
                                f"(must use app.modules.{target_sub}.public)"
                            )
                elif parts[3] != "public":
                    violations.append(
                        f"{_rel(path)}:{node.lineno} imports internal target {base!r} "
                        f"(must use app.modules.{target_sub}.public)"
                    )
    assert not violations, "Cross-subsystem internal imports:\n" + "\n".join(violations)


def test_rule2_acyclic_subsystem_dag_and_layer_isolation() -> None:
    """Enforce allowed DAG edges and zero reverse dependencies from core/integrations."""
    violations: list[str] = []

    # app/core/ must NEVER import app.integrations.*, app.modules.*, or legacy dirs.
    for path in _iter_py_files(APP_ROOT / "core"):
        assert not _is_exempt(path), f"app/core/ file must never be exempt: {_rel(path)}"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for lineno, target in _iter_imports(path, tree):
            if target.startswith(("app.integrations", "app.modules", *LEGACY_APP_PREFIXES)):
                violations.append(f"{_rel(path)}:{lineno} app/core/ imports forbidden {target!r}")

    # app/integrations/ must not import app.modules.* (or legacy app.domain/services/repos/db).
    for path in _iter_py_files(APP_ROOT / "integrations"):
        if _is_exempt(path) or _rel(path) in _DEPLOY_COMPAT_SHIMS:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for lineno, target in _iter_imports(path, tree):
            if target.startswith(_INTEGRATION_FORBIDDEN_PREFIXES):
                violations.append(
                    f"{_rel(path)}:{lineno} app/integrations/ imports forbidden {target!r}"
                )

    # Subsystem DAG check inside app/modules/
    for path in _iter_py_files(MODULES_ROOT):
        if _is_exempt(path):
            continue
        owner = _subsystem_of(path)
        if not owner or owner not in ALLOWED_DAG_EDGES:
            continue
        allowed = ALLOWED_DAG_EDGES[owner]
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for lineno, target in _iter_imports(path, tree):
            if not target.startswith("app.modules."):
                continue
            parts = target.split(".")
            if len(parts) < 3:
                continue
            target_sub = parts[2]
            if target_sub != owner and target_sub in SUBSYSTEMS and target_sub not in allowed:
                violations.append(
                    f"{_rel(path)}:{lineno} forbidden DAG edge {owner} -> {target_sub} ({target!r})"
                )

    assert not violations, "Layer/DAG violations:\n" + "\n".join(violations)


def test_deploy_compat_shims_are_strictly_scoped() -> None:
    """Verify deploy compat shims only re-export public symbols and are unused by app/."""
    violations: list[str] = []

    for rel in sorted(_DEPLOY_COMPAT_SHIMS):
        path = PROJECT_ROOT / rel
        if not path.is_file():
            violations.append(f"{rel} is missing")
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        non_future_imports = [
            (lineno, target)
            for lineno, target in _iter_imports(path, tree)
            if target != "__future__" and not target.startswith("__future__.")
        ]
        if not non_future_imports:
            violations.append(f"{rel} does not import app.modules.jira_agent.public")
        for lineno, target in non_future_imports:
            if target != "app.modules.jira_agent.public" and not target.startswith(
                "app.modules.jira_agent.public."
            ):
                violations.append(
                    f"{rel}:{lineno} compat shim imports forbidden target {target!r} "
                    f"(must only import app.modules.jira_agent.public)"
                )

    for path in _iter_py_files(APP_ROOT):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for lineno, target in _iter_imports(path, tree):
            if target == "app.integrations.knowledge_runtime" or target.startswith(
                "app.integrations.knowledge_runtime."
            ):
                violations.append(
                    f"{_rel(path)}:{lineno} app/ must not import deploy compat shim {target!r}"
                )

    assert not violations, "Deploy compat shim violations:\n" + "\n".join(violations)


def test_rule3_no_raw_sql_outside_repositories_and_core_db() -> None:
    """Forbid .execute*/executescript and SQL DML/DDL strings outside db/repos/schema."""
    violations: list[str] = []
    for path in _iter_py_files(APP_ROOT):
        if _is_exempt(path) or _is_sql_allowed_file(path):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"execute", "executemany", "executescript"}
            ):
                violations.append(
                    f"{_rel(path)}:{node.lineno} calls .{node.func.attr}() outside repo/core.db"
                )
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and _SQL_DML_DDL_RE.search(node.value)
            ):
                snippet = " ".join(node.value.split())[:60]
                violations.append(
                    f"{_rel(path)}:{node.lineno} embeds SQL outside repo/core.db: {snippet!r}"
                )

    assert not violations, "Raw SQL boundary violations:\n" + "\n".join(violations)


def test_rule4_thin_routers() -> None:
    """Routers must not import integrations/repositories or call .execute/transaction(."""
    violations: list[str] = []
    for path in _iter_py_files(APP_ROOT):
        if _is_exempt(path) or not _is_router_file(path):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for lineno, target in _iter_imports(path, tree):
            if target.startswith("app.integrations"):
                violations.append(f"{_rel(path)}:{lineno} router imports integration {target!r}")
            parts = target.split(".")
            if any(
                part == "repositories" or part.endswith("_repo") or part == "repo" for part in parts
            ):
                violations.append(f"{_rel(path)}:{lineno} router imports repository {target!r}")
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = _call_name(node.func)
                if name in {"execute", "executemany", "executescript", "transaction"}:
                    violations.append(f"{_rel(path)}:{node.lineno} router calls {name}()")

    assert not violations, "Thin-router violations:\n" + "\n".join(violations)


def test_rule5_no_module_level_background_singletons() -> None:
    """Forbid module-level runners/pollers/registries/executors/Lock+dict singletons."""
    singleton_exempt = {"app/core/context.py", "app/core/db/registries.py"}
    violations: list[str] = []

    for root in (APP_ROOT / "core", MODULES_ROOT):
        for path in _iter_py_files(root):
            rel = _rel(path)
            if _is_exempt(path) or rel in singleton_exempt:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            has_module_lock = False
            has_module_dict = False
            for stmt in tree.body:
                value = None
                if isinstance(stmt, ast.Assign):
                    value = stmt.value
                elif isinstance(stmt, ast.AnnAssign):
                    value = stmt.value
                if isinstance(value, ast.Call):
                    callee = _call_name(value.func)
                    if callee in _SINGLETON_EXACT_NAMES or _SINGLETON_SUFFIX_RE.search(callee):
                        violations.append(
                            f"{rel}:{stmt.lineno} instantiates module-level singleton {callee}()"
                        )
                    if callee == "Lock":
                        has_module_lock = True
                if isinstance(value, ast.Dict):
                    has_module_dict = True
            if has_module_lock and has_module_dict:
                violations.append(
                    f"{rel} pairs module-level dict with Lock() (move state into AppContext)"
                )

    assert not violations, "Module-level singleton violations:\n" + "\n".join(violations)
