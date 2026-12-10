"""Release-build comparison with identical datasets and one fresh process per backend."""

from __future__ import annotations

import argparse
import gc
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def median_seconds(action, repeats):
    samples = []
    for _ in range(repeats):
        started = time.perf_counter()
        action()
        samples.append(time.perf_counter() - started)
    return statistics.median(samples)


def worker(args):
    sys.dont_write_bytecode = True
    sys.path[:0] = [str(args.host), str(args.host / "src")]
    if args.sdk:
        sys.path.insert(0, str(args.sdk / "src"))
    import psutil
    from LiuXin_alpha.caches.cache_plugins.registry import create_storage_cache
    from LiuXin_alpha.databases.schema_specs import (
        LinkCardinality,
        StorageLinkSpec,
        StorageSchemaSpec,
    )
    from liuxin_alpha_rust._native import IdMap
    from liuxin_alpha_rust.cache import register
    from tests.support.storage_cache_test_harness import make_fake_db, make_table

    register()
    tag_count = max(args.fanout, args.rows // 10)
    schema = StorageSchemaSpec(
        tables={
            "books": make_table(
                "books", ("id", "title", "group_name"), is_main_table=True, linked_tables=("tags",)
            ),
            "tags": make_table(
                "tags", ("id", "name"), is_main_table=True, linked_tables=("books",)
            ),
            "book_tags": make_table(
                "book_tags",
                ("id", "book_id", "tag_id"),
                is_link_table=True,
                linked_tables=("books", "tags"),
            ),
        },
        interlinks=(
            StorageLinkSpec(
                primary_table="books",
                secondary_table="tags",
                link_table="book_tags",
                cardinality=LinkCardinality.MANY_TO_MANY,
                primary_link_col="book_id",
                secondary_link_col="tag_id",
            ),
        ),
        intralinks=(),
    )
    rows = {
        "books": [
            {
                "id": i,
                "title": f"Book {i:08d} — Cafe\u0301 雪 📚 " + "x" * 100,
                "group_name": f"group-{i % 100}",
            }
            for i in range(args.rows)
        ],
        "tags": [{"id": i, "name": f"Tag {i:08d} 雪"} for i in range(tag_count)],
        "book_tags": [
            {"id": i * args.fanout + j, "book_id": i, "tag_id": (i + j) % tag_count}
            for i in range(args.rows)
            for j in range(args.fanout)
        ],
    }
    db = make_fake_db(schema, rows)
    process = psutil.Process()
    cache = create_storage_cache(db, cache_type=args.backend)
    gc.collect()
    rss_before = process.memory_info().rss
    started = time.perf_counter()
    cache.read()
    load_seconds = time.perf_counter() - started
    gc.collect()
    rss_loaded = process.memory_info().rss
    table = cache.get_main_table("books")
    links = cache.get_link_table("books", "tags")
    ids = [i % args.rows for i in range(1000)]
    timings = {
        "load": load_seconds,
        "scalar_reads_1000": median_seconds(
            lambda: [table.get_col_value_from_id(i) for i in ids], args.repeat
        ),
        "column_read_all": median_seconds(lambda: table.get_values_for("title"), args.repeat),
        "reverse_lookup_1000": median_seconds(
            lambda: [table.get_ids_for_value("group_name", f"group-{i % 100}") for i in ids],
            args.repeat,
        ),
        "relations_1000": median_seconds(lambda: [links.get_dst_ids(i) for i in ids], args.repeat),
    }

    def refresh():
        rows["books"][0]["title"] += "!"
        cache.reload_ids("books", {0})

    timings["refresh_one_row"] = median_seconds(refresh, args.repeat)
    native_map = IdMap()
    native_map[1] = "value"
    python_map = {1: "value"}
    timings["native_mapping_calls_10000"] = median_seconds(
        lambda: [native_map[1] for _ in range(10000)], args.repeat
    )
    timings["python_mapping_calls_10000"] = median_seconds(
        lambda: [python_map[1] for _ in range(10000)], args.repeat
    )
    return {
        "backend": args.backend,
        "seconds": timings,
        "rss_before_bytes": rss_before,
        "rss_loaded_bytes": rss_loaded,
        "cache_rss_delta_bytes": rss_loaded - rss_before,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, required=True)
    parser.add_argument("--sdk", type=Path)
    parser.add_argument("--rows", type=int, default=10000)
    parser.add_argument("--fanout", type=int, default=8)
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--backend", choices=["schema_backed", "rust_backed"])
    args = parser.parse_args()
    if min(args.rows, args.fanout, args.repeat) < 1:
        parser.error("rows, fanout and repeat must be positive")
    args.host = args.host.resolve()
    args.sdk = args.sdk.resolve() if args.sdk else None
    if args.backend:
        with tempfile.TemporaryDirectory(prefix="liuxin-rust-benchmark-") as scratch:
            for kind in ("PREFS", "CONFIG", "SCRATCH"):
                path = Path(scratch) / kind.lower()
                path.mkdir()
                os.environ[f"LIUXIN_{kind}_DIR"] = str(path)
            print(json.dumps(worker(args)))
        return
    results = []
    for backend in ("schema_backed", "rust_backed"):
        command = [
            sys.executable,
            str(Path(__file__).resolve()),
            "--host",
            str(args.host),
            "--rows",
            str(args.rows),
            "--fanout",
            str(args.fanout),
            "--repeat",
            str(args.repeat),
            "--backend",
            backend,
        ]
        if args.sdk:
            command += ["--sdk", str(args.sdk)]
        completed = subprocess.run(command, text=True, capture_output=True, check=False)
        if completed.returncode:
            raise RuntimeError(f"{backend} benchmark failed:\n{completed.stderr}")
        results.append(json.loads(completed.stdout))
    report = {
        "python": sys.version,
        "platform": platform.platform(),
        "rows": args.rows,
        "fanout": args.fanout,
        "repeats": args.repeat,
        "host_revision": subprocess.check_output(
            ["git", "-C", str(args.host), "rev-parse", "HEAD"], text=True
        ).strip(),
        "results": results,
        "rust_over_schema_time_ratio": {
            name: results[1]["seconds"][name] / seconds
            for name, seconds in results[0]["seconds"].items()
        },
    }
    content = json.dumps(report, indent=2) + "\n"
    if args.output:
        args.output.write_text(content)
    print(content, end="")


if __name__ == "__main__":
    main()
