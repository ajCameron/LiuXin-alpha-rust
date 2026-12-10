"""Optional host-checkout integration; isolate host runtime state under pytest temp dirs."""

import os
import sys
import tempfile
from pathlib import Path

import pytest


def pytest_addoption(parser):
    parser.addoption("--host", type=Path, help="LiuXin-alpha checkout for integration tests")
    parser.addoption("--sdk", type=Path, help="LiuXin-alpha-plugins checkout")


def pytest_configure(config):
    host = config.getoption("--host")
    sdk = config.getoption("--sdk")
    if host:
        sys.dont_write_bytecode = True
        sys.path[:0] = [str(host.resolve()), str(host.resolve() / "src")]
        if sdk:
            sys.path.insert(0, str(sdk.resolve() / "src"))
        config._rust_scratch = tempfile.TemporaryDirectory(prefix="liuxin-rust-tests-")
        for kind in ("PREFS", "CONFIG", "SCRATCH"):
            directory = Path(config._rust_scratch.name) / kind.lower()
            directory.mkdir()
            os.environ[f"LIUXIN_{kind}_DIR"] = str(directory)


def pytest_unconfigure(config):
    if hasattr(config, "_rust_scratch"):
        config._rust_scratch.cleanup()


@pytest.fixture
def host(request):
    if not request.config.getoption("--host"):
        pytest.skip("Pass --host and optionally --sdk to run host integration tests")
    import tests.support.storage_cache_test_harness as harness

    return harness
