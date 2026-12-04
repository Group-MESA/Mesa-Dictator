"""Shared pytest configuration and fixtures for Registration unit tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
import sys

import pytest

REGISTRATION_DIR = (
    Path(__file__).resolve().parents[3] / "src" / "backend" / "registration"
)
TESTS_REGISTRATION_DIR = Path(__file__).resolve().parent


def _activate_registration_app() -> None:
    """Ensure imports of `app.*` resolve to the registration service package."""
    reg_dir_str = str(REGISTRATION_DIR)
    if reg_dir_str in sys.path:
        sys.path.remove(reg_dir_str)
    sys.path.insert(0, reg_dir_str)

    loaded_app = sys.modules.get("app")
    if loaded_app is not None:
        app_file = getattr(loaded_app, "__file__", None)
        if app_file is None or not Path(app_file).resolve().is_relative_to(
            REGISTRATION_DIR
        ):
            for mod_name in list(sys.modules):
                if mod_name == "app" or mod_name.startswith("app."):
                    del sys.modules[mod_name]


_activate_registration_app()

from app.config import Settings, get_settings, load_settings  # noqa: E402


def pytest_runtest_setup(item: pytest.Item) -> None:
    """Ensure registration `app` stays active when running tests across services."""
    if Path(item.path).resolve().is_relative_to(TESTS_REGISTRATION_DIR):
        _activate_registration_app()


@pytest.fixture
def anyio_backend() -> str:
    """Force anyio tests to run on asyncio."""
    return "asyncio"


@pytest.fixture(autouse=True)
def clear_settings_cache() -> Iterator[None]:
    """Reset cached settings around every test."""
    _activate_registration_app()
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    """Return fast, isolated Settings for Registration unit tests."""
    return load_settings(
        {
            "SQLITE_PATH": str(tmp_path / "registration.db"),
            "PASSWORD_PEPPER": "unit-test-pepper-value-123",
            "INTERNAL_SERVICE_TOKEN": "unit-test-internal-token-123",
            "PBKDF2_ITERATIONS": "100000",
        },
        require_tls_files=False,
    )
