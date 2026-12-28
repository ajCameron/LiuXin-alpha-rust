"""Run host cache contracts against Rust without editing the host checkout."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def configure_sources(host: Path, sdk: Path | None) -> None:
    sys.dont_write_bytecode = True
    sys.path[:0] = [str(host), str(host / "src")]
    if sdk:
        sys.path.insert(0, str(sdk / "src"))


class RustContracts:
    def pytest_configure(self, config):
        from liuxin_alpha_rust.cache import register
        from tests.support.storage_cache_test_harness import CACHE_PLUGIN_KWARGS

        register()
        CACHE_PLUGIN_KWARGS["rust_backed"] = {}

    def pytest_collection_modifyitems(self, items):
        # Exercise the host's backend-specific legacy-write tests with Rust too.
        from liuxin_alpha_rust.cache import StorageCache
        from tests.support.storage_cache_test_harness import create_loaded_test_cache

        def create(db, name="schema_backed", **kwargs):
            return create_loaded_test_cache(
                db, "rust_backed" if name == "schema_backed" else name, **kwargs
            )

        for module in {item.module for item in items}:
            if module.__name__.endswith("test_storage_cache_schema_backed"):
                module.SchemaBackedStorageCache = StorageCache
                module.create_loaded_test_cache = create
            elif module.__name__.endswith("test_whole_table_search"):
                from LiuXin_alpha.caches.cache import create_cache

                def query_cache(db, storage_type="schema_backed", **kwargs):
                    return create_cache(
                        db,
                        "rust_backed" if storage_type == "schema_backed" else storage_type,
                        **kwargs,
                    )

                module.create_cache = query_cache
        for item in items:
            if (
                item.module.__name__.endswith("test_whole_table_search")
                and item.name == "test_a_dangling_link_is_still_reported"
            ):
                import pytest

                item.add_marker(
                    pytest.mark.skip(
                        reason="Mutates Python-private row dictionaries; Rust equivalent is in test_bulk_search.py"
                    )
                )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, required=True)
    parser.add_argument("--sdk", type=Path)
    parser.add_argument(
        "--whole-table-search",
        action="store_true",
        help="Also run current-host search equivalence tests with the Rust cache",
    )
    args, extra = parser.parse_known_args()
    host = args.host.resolve()
    configure_sources(host, args.sdk.resolve() if args.sdk else None)
    revision = subprocess.check_output(
        ["git", "-C", str(host), "rev-parse", "HEAD"], text=True
    ).strip()
    print(f"Host revision: {revision}", flush=True)
    import pytest

    suite = host / "tests/databases/caches"
    with tempfile.TemporaryDirectory(prefix="liuxin-rust-contracts-") as scratch:
        for kind in ("PREFS", "CONFIG", "SCRATCH"):
            directory = Path(scratch) / kind.lower()
            directory.mkdir()
            os.environ[f"LIUXIN_{kind}_DIR"] = str(directory)
        return pytest.main(
            [
                "--noconftest",
                "-c",
                str(Path(__file__).resolve().parents[1] / "pyproject.toml"),
                "-o",
                f"cache_dir={scratch}/pytest-cache",
                "--basetemp",
                f"{scratch}/tests",
                str(suite / "test_cache_plugin_contract.py"),
                str(suite / "test_storage_cache_schema_backed.py"),
                *([str(suite / "test_whole_table_search.py")] if args.whole_table_search else []),
                *extra,
            ],
            plugins=[RustContracts()],
        )


if __name__ == "__main__":
    raise SystemExit(main())
