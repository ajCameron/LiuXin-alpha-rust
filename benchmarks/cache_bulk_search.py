"""Compare host queries with/without Rust bulk hooks on the same synthetic cache.

Run each mode in a fresh process, after other validation workers finish. This
measures searches after eager loading, not large-library startup or memory.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, required=True)
    parser.add_argument("--sdk", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rows", type=int, default=10_000)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--without-bulk", action="store_true")
    args = parser.parse_args()
    if args.rows < 100 or args.repeats < 1:
        parser.error("Require at least 100 rows and one repeat")
    sys.path[:0] = [str(args.sdk / "src"), str(args.host / "src"), str(args.host)]
    spec = importlib.util.spec_from_file_location(
        "_bulk_benchmark_harness", args.host / "tests/support/storage_cache_test_harness.py"
    )
    harness = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = harness
    spec.loader.exec_module(harness)
    from LiuXin_alpha.caches.api import CacheQuery
    from LiuXin_alpha.caches.cache import create_cache
    from LiuXin_alpha.databases.db_types.query_types import LinkedMatch, TextMatch
    from LiuXin_alpha.databases.schema_specs import (
        LinkCardinality,
        StorageLinkSpec,
        StorageSchemaSpec,
    )
    from liuxin_alpha_rust._adapter.storage_tables.link_tables.link_table import RustLinkTable
    from liuxin_alpha_rust._adapter.storage_tables.single_table import RustMainTableCache
    from liuxin_alpha_rust.cache import register

    if args.without_bulk:
        del RustMainTableCache.search_columns
        del RustLinkTable.links_back
    register()
    table = harness.make_table
    link = StorageLinkSpec(
        primary_table="books",
        secondary_table="tags",
        link_table="book_tags",
        cardinality=LinkCardinality.MANY_TO_MANY,
        primary_link_col="book_id",
        secondary_link_col="tag_id",
    )
    schema = StorageSchemaSpec(
        tables={
            "books": table("books", ("id", "title"), is_main_table=True, linked_tables=("tags",)),
            "tags": table("tags", ("id", "tag"), is_main_table=True, linked_tables=("books",)),
            "book_tags": table("book_tags", ("id", "book_id", "tag_id"), is_link_table=True),
        },
        interlinks=(link,),
        intralinks=(),
    )
    db = harness.make_fake_db(
        schema,
        {
            "books": [
                {"id": i, "title": "River" if i % 1000 == 0 else "Other"} for i in range(args.rows)
            ],
            "tags": [{"id": 10, "tag": "Novel"}, {"id": 11, "tag": "Common"}],
            "book_tags": [
                {"id": i, "book_id": i, "tag_id": 10 if i % 100 == 7 else 11}
                for i in range(args.rows)
            ],
        },
    )
    started = time.perf_counter()
    cache = create_cache(db, "rust_backed")
    report = {
        "mode": "candidate-walk" if args.without_bulk else "bulk-hooks",
        "rows": args.rows,
        "repeats": args.repeats,
        "python": sys.version,
        "load_seconds": time.perf_counter() - started,
        "queries": {},
    }
    workloads = {
        "title": (TextMatch(("title",), "river"), tuple(range(0, args.rows, 1000))),
        "linked": (
            LinkedMatch(link, TextMatch(("tag",), "novel")),
            tuple(range(7, args.rows, 100)),
        ),
    }
    try:
        for name, (where, expected) in workloads.items():
            samples = []
            plan = CacheQuery("books", where=where, limit=20)
            for _ in range(args.repeats):
                cache._query_engine.reset()
                started = time.perf_counter()
                result = cache.query(plan)
                samples.append(time.perf_counter() - started)
                assert result.ids == expected[:20]
                assert result.total_count == len(expected)
            payload = json.dumps([result.ids, result.total_count]).encode()
            report["queries"][name] = {
                "seconds": samples,
                "median_seconds": statistics.median(samples),
                "payload_sha256": hashlib.sha256(payload).hexdigest(),
            }
    finally:
        cache.close()
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    import os

    with tempfile.TemporaryDirectory(prefix="liuxin-bulk-benchmark-") as scratch:
        for kind in ("PREFS", "CONFIG", "SCRATCH"):
            path = Path(scratch) / kind.lower()
            path.mkdir()
            os.environ[f"LIUXIN_{kind}_DIR"] = str(path)
        main()
