"""Section 19 architecture test: app/domain must import no frameworks, DB, HTTP, or SDKs."""

import ast
from pathlib import Path

DOMAIN_DIR = Path(__file__).resolve().parents[1] / "app" / "domain"

FORBIDDEN_TOP_LEVEL = {
    "fastapi",
    "starlette",
    "sqlalchemy",
    "alembic",
    "asyncpg",
    "psycopg",
    "psycopg2",
    "httpx",
    "requests",
    "aiohttp",
    "google",
    "openai",
    "anthropic",
    "langchain",
    "langgraph",
    "kubernetes",
    "git",
    "pydantic",
    "pydantic_settings",
}

FORBIDDEN_APP_PREFIXES = (
    "app.api",
    "app.db",
    "app.integrations",
    "app.modules",
    "app.core",
)


def _iter_imports(py_file: Path) -> list[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    imports: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.append(node.module)
    return imports


def test_domain_core_has_no_framework_or_adapter_imports() -> None:
    py_files = list(DOMAIN_DIR.rglob("*.py"))
    assert py_files, "Expected Python files in app/domain/"

    violations: list[str] = []
    for py_file in py_files:
        for mod in _iter_imports(py_file):
            top = mod.split(".")[0]
            if top in FORBIDDEN_TOP_LEVEL or mod.startswith(FORBIDDEN_APP_PREFIXES):
                violations.append(f"{py_file.relative_to(DOMAIN_DIR.parent)}: imports '{mod}'")

    assert not violations, "Hexagonal boundary violations in app/domain/:\n" + "\n".join(violations)
