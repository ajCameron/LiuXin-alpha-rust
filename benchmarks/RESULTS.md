# Initial release-build measurements

Measured on 2026-12-10, CPython 3.14.10, Rust 1.100.1, x86-64 Linux/WSL2.
The host revision, exact timings, platform, and process memory measurements are in
[the raw JSON report](results-linux-10000.json). Command:

```sh
python benchmarks/cache_paths.py --host ../LiuXin-alpha --sdk ../LiuXin-alpha-plugins \
  --rows 10000 --fanout 8 --repeat 5 --output benchmark-results.json
```

Dataset: 10,000 string-heavy book rows, 1,000 tags, and 80,000 physical links.
Each backend runs in a fresh process. Load is one observation; operations use the
median of five samples. No concurrent build/test was run during this comparison.

| Operation | schema_backed | rust_backed | Rust / Python time |
| --- | ---: | ---: | ---: |
| Load | 10.23 s | 21.90 s | 2.14× |
| 1,000 scalar reads | 11.70 ms | 19.56 ms | 1.67× |
| Read full title column | 2.89 ms | 24.99 ms | 8.63× |
| 1,000 reverse-value lookups | 17.74 ms | 62.99 ms | 3.55× |
| 1,000 relation reads | 7.02 ms | 18.63 ms | 2.66× |
| Refresh one row | 38.49 ms | 46.15 ms | 1.20× |
| Cache load RSS increase | 113.50 MiB | 256.67 MiB | 2.26× memory |

**This implementation is slower and uses more process memory in this workload.**
These results establish a reproducible compatibility baseline, not a reason to
switch the application's default backend. RSS includes allocator retention and
transient loading allocations; it is not a measurement of logical retained values.
The in-memory fake driver also contributes to loading and refresh times.

The mapping microbenchmark within the Rust run took 4.10 ms for 10,000 native
lookups versus 1.73 ms for Python dictionary lookups. This is a rough view of the
Python/native call and value-conversion costs, not a universal FFI overhead figure.

Likely optimization targets, inferred from the implementation rather than a
profiler: reuse native scalar storage across field snapshots; share physical link
payloads between directed views; avoid per-value conversion during column reads;
and batch projection work across the Python/native boundary. Any change must retain
the snapshot, equality, ordering, and selective-refresh contracts covered by tests.
