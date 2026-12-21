"""BeanMind 5.0 可执行架构与治理不变量守卫。

强制校验：绝对零 float、绝对零 AI/LLM 依赖、单一账本写入口、严格分层隔离、
SQLite v5 零浮点列、公共配置白名单、单一版本来源跨端一致与标准 Beancount 语法合法性。
"""

from __future__ import annotations

import ast
import json
import re
import tomllib
from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.api.v5 import APP_VERSION, PublicConfigResponse, create_app
from backend.config.settings import Settings
from backend.ledger.coordinator import LedgerTransactionCoordinator
from backend.ledger.format import skeleton
from backend.ledger.loader_adapter import load
from backend.main import build_app
from backend.persistence.database import open_database
from backend.persistence.projection import Projection
from backend.persistence.schema import SCHEMA

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOT = REPO_ROOT / "backend"

# 财务运算零 float 守卫：白名单必须为空
LEGACY_FLOAT_CALL_ALLOWLIST: dict[str, int] = {}

FORBIDDEN_AI_MODULES = (
    "openai",
    "anthropic",
    "litellm",
    "backend.ai",
    "llm_client",
)


def _iter_python_files(directory: Path) -> list[Path]:
    if not directory.exists():
        return []
    return sorted(p for p in directory.rglob("*.py") if "__pycache__" not in p.parts)


def _extract_import_targets(tree: ast.AST) -> list[tuple[int, str]]:
    targets: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                targets.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom) and node.module:
            targets.append((node.lineno, node.module))
    return targets


def check_forbidden_imports(
    directory: Path,
    forbidden_prefixes: tuple[str, ...],
) -> list[str]:
    violations: list[str] = []
    for path in _iter_python_files(directory):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for lineno, module in _extract_import_targets(tree):
            if any(module == prefix or module.startswith(f"{prefix}.") for prefix in forbidden_prefixes):
                violations.append(f"{path}:{lineno} imports forbidden module '{module}'")
    return violations


def check_float_calls(backend_root: Path, repo_root: Path | None = None) -> list[str]:
    base = repo_root or backend_root.parent
    violations: list[str] = []
    for path in _iter_python_files(backend_root):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        float_lines = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "float"
        ]
        if float_lines:
            rel = path.relative_to(base).as_posix()
            allowed = LEGACY_FLOAT_CALL_ALLOWLIST.get(rel, 0)
            if len(float_lines) > allowed:
                violations.append(
                    f"{rel}: found {len(float_lines)} float() call(s), exceeds allowlist ({allowed}); "
                    "use Decimal instead"
                )
    return violations


def check_single_ledger_writer(backend_root: Path, repo_root: Path | None = None) -> list[str]:
    """确保整个 backend/ 中仅 backend/ledger/coordinator.py 可执行文件原子替换或直接落盘写账本。"""
    base = repo_root or backend_root.parent
    allowed_writers = {"backend/ledger/coordinator.py"}
    violations: list[str] = []
    for path in _iter_python_files(backend_root):
        rel = path.relative_to(base).as_posix()
        if rel in allowed_writers:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr in ("write_text", "write_bytes"):
                    violations.append(f"{rel}:{node.lineno} calls {node.func.attr}() outside coordinator")
                elif (
                    node.func.attr == "replace"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "os"
                ):
                    violations.append(f"{rel}:{node.lineno} calls os.replace() outside coordinator")
    return violations


# ---------------------------------------------------------------------------
# 1. 绝对零 float 与零 AI 守卫
# ---------------------------------------------------------------------------

def test_zero_float_calls_in_backend_and_zero_float_columns_in_schema() -> None:
    assert LEGACY_FLOAT_CALL_ALLOWLIST == {}
    assert check_float_calls(BACKEND_ROOT, REPO_ROOT) == []
    assert not re.search(r"\b(?:REAL|FLOAT|DOUBLE)\b", SCHEMA, re.IGNORECASE)


def test_zero_ai_or_llm_dependencies_and_config() -> None:
    assert not (BACKEND_ROOT / "ai").exists()
    assert check_forbidden_imports(BACKEND_ROOT, FORBIDDEN_AI_MODULES) == []
    for field_name in Settings.model_fields:
        assert not field_name.startswith("LLM_"), f"Unexpected AI config field: {field_name}"
    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "LLM_" not in env_example
    assert not re.search(r"sk-[A-Za-z0-9]{16,}", env_example)


# ---------------------------------------------------------------------------
# 2. 单一账本写入口与严格分层守卫
# ---------------------------------------------------------------------------

def test_single_ledger_writer_boundary() -> None:
    assert check_single_ledger_writer(BACKEND_ROOT, REPO_ROOT) == []


def test_domain_and_fx_and_api_layering() -> None:
    domain_violations = check_forbidden_imports(
        BACKEND_ROOT / "domain",
        (
            "backend.api",
            "backend.services",
            "backend.persistence",
            "backend.ledger",
            "fastapi",
            "sqlalchemy",
            "beancount",
            "httpx",
            "apscheduler",
        ),
    )
    assert domain_violations == []

    fx_violations = check_forbidden_imports(
        BACKEND_ROOT / "infrastructure" / "fx",
        ("backend.persistence", "backend.api", "backend.services", "backend.ledger"),
    )
    assert fx_violations == []

    api_violations = check_forbidden_imports(
        BACKEND_ROOT / "api",
        ("sqlalchemy", "backend.persistence.database"),
    )
    assert api_violations == []


def test_safe_fx_client_parses_numbers_as_decimal_without_cookies() -> None:
    src = (BACKEND_ROOT / "infrastructure" / "fx" / "safe_fx_client.py").read_text(encoding="utf-8")
    assert "parse_float=Decimal" in src
    assert "parse_int=Decimal" in src
    assert "cookies=httpx.Cookies()" in src


# ---------------------------------------------------------------------------
# 3. SQLite v5 单机边界、API 安全与隔离测试脚本守卫
# ---------------------------------------------------------------------------

def test_sqlite_v5_schema_matches_single_machine_boundary() -> None:
    tables = set(re.findall(r"CREATE TABLE IF NOT EXISTS\s+([a-z0-9_]+)", SCHEMA))
    forbidden_tables = {"users", "sync_logs", "backups", "monthly_reviews"}
    assert tables.isdisjoint(forbidden_tables)
    expected = {
        "proj_meta",
        "proj_files",
        "proj_commodities",
        "proj_accounts",
        "proj_transactions",
        "proj_postings",
        "proj_tags",
        "proj_links",
        "proj_prices",
        "proj_assertions",
        "app_currencies",
        "app_tag_labels",
        "app_write_operations",
        "app_monthly_budgets",
        "app_monthly_budget_items",
        "app_recurring_rules",
        "app_recurring_runs",
        "app_templates",
        "app_preferences",
    }
    assert tables == expected


def test_public_config_routes_and_spa_fallback(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        PublicConfigResponse(
            recurring_enabled=False,
            llm_enabled=True,  # type: ignore[call-arg]
        )

    cfg = Settings(
        DATA_DIR=tmp_path / "data",
        LEDGER_FILE=tmp_path / "data" / "ledger" / "main.beancount",
        DATABASE_FILE=tmp_path / "data" / "beanmind.db",
        LOG_DIR=tmp_path / "logs",
        SCHEDULER_ENABLED=False,
    )
    app = build_app(cfg)
    forbidden_prefixes = ("/api/test", "/api/auth", "/api/sync", "/api/backup")
    for route in app.routes:
        if isinstance(route, APIRoute):
            assert not any(route.path.startswith(p) for p in forbidden_prefixes), route.path

    client = TestClient(app)
    resp = client.get("/api/config")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {
        "single_machine",
        "backup_managed_externally",
        "recurring_enabled",
        "version",
    }
    assert body["single_machine"] is True
    assert body["backup_managed_externally"] is True
    assert body["version"] == APP_VERSION

    main_src = (BACKEND_ROOT / "main.py").read_text(encoding="utf-8")
    assert 'if path.startswith("api/"):' in main_src
    assert "status_code=404" in main_src


def test_run_tests_script_enforces_isolation() -> None:
    script = (REPO_ROOT / "run_tests.sh").read_text(encoding="utf-8")
    for required in (
        "PYTHON_DOTENV_DISABLED=1",
        "DATA_DIR=",
        "LEDGER_FILE=",
        "DATABASE_FILE=",
        "LOG_DIR=",
        "SCHEDULER_ENABLED=false",
    ):
        assert required in script, f"run_tests.sh missing isolation guard: {required}"


# ---------------------------------------------------------------------------
# 4. 单一版本来源（pyproject.toml）与合成账本原生语法守卫
# ---------------------------------------------------------------------------

def test_app_version_is_read_from_single_source(tmp_path: Path) -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    source_version = pyproject["project"]["version"]
    pkg = json.loads((REPO_ROOT / "frontend" / "package.json").read_text(encoding="utf-8"))
    api_src = (BACKEND_ROOT / "api" / "v5.py").read_text(encoding="utf-8")
    app_vue = (REPO_ROOT / "frontend" / "src" / "v5" / "App.vue").read_text(encoding="utf-8")
    health_vue = (REPO_ROOT / "frontend" / "src" / "v5" / "HealthPage.vue").read_text(
        encoding="utf-8"
    )

    root = tmp_path / "ledger"
    proj = Projection(root, open_database(tmp_path / "v5.db"))
    app = create_app(root, proj)
    client = TestClient(app)
    api_version = client.get("/api").json()["version"]
    config_version = client.get("/api/config").json()["version"]

    assert APP_VERSION == source_version
    assert app.version == source_version
    assert api_version == source_version
    assert config_version == source_version
    assert not re.search(r"APP_VERSION\s*=\s*['\"]", api_src)
    assert "version" not in pkg
    assert "fetch('/api/config'" in app_vue
    assert not re.search(r"appVersion\s*=\s*['\"]", health_vue)
    assert "shell?.appVersion" in health_vue


def test_synthetic_empty_and_chinese_mapped_tag_ledger_pass_beancount_validation(tmp_path: Path) -> None:
    root = tmp_path / "ledger"
    proj = Projection(root, open_database(tmp_path / "v5.db"))
    writer = LedgerTransactionCoordinator(proj)
    writer.initialize(uuid4(), skeleton(date(2026, 12, 19), "CNY", 2))
    assert load(root).currency == "CNY"


# ---------------------------------------------------------------------------
# 5. 自校验：验证静态检查原语能捕获注入违规
# ---------------------------------------------------------------------------

def test_no_direct_beancount_account_is_valid_calls() -> None:
    """beancount.core.account.is_valid rejects valid Beancount 3.x Unicode leaf segments; always use format.is_valid_account."""
    offenders: list[str] = []
    for path in sorted(BACKEND_ROOT.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "account.is_valid(" in text:
            offenders.append(str(path.relative_to(REPO_ROOT)))
    assert offenders == [], f"Use backend.ledger.format.is_valid_account instead of account.is_valid: {offenders}"


def test_static_guards_catch_injected_violations(tmp_path: Path) -> None:
    bad_domain = tmp_path / "backend" / "domain" / "bad"
    bad_domain.mkdir(parents=True)
    (bad_domain / "leak.py").write_text("from fastapi import APIRouter\n", encoding="utf-8")
    assert check_forbidden_imports(tmp_path / "backend" / "domain", ("fastapi",))

    bad_service = tmp_path / "backend" / "services"
    bad_service.mkdir(parents=True)
    (bad_service / "calc.py").write_text("def total(x):\n    return float(x) * 2\n", encoding="utf-8")
    assert check_float_calls(tmp_path / "backend", tmp_path)

    (bad_service / "rogue_writer.py").write_text(
        "import os\ndef bad(a, b):\n    os.replace(a, b)\n", encoding="utf-8"
    )
    assert check_single_ledger_writer(tmp_path / "backend", tmp_path)
