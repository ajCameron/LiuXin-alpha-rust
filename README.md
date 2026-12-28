# LiuXin-alpha Rust

An opt-in Rust snapshot storage plugin for LiuXin-alpha. The package is importable
from Python and implements the host's existing storage cache API, including
main tables, all four link cardinalities, fields, invalidation, and legacy writes.

**This initial implementation is a compatibility baseline, not a demonstrated
performance improvement.** See [benchmark results](benchmarks/RESULTS.md).
For real libraries, and where Rust could help instead, see
[the notes on large libraries](docs/large-libraries-2026-12-28.md).

## Use

Requires standard, GIL-enabled **CPython 3.14**, plus a compatible LiuXin-alpha
installation and SDK. Importing the package does not register the backend.

```python
from liuxin_alpha_rust.cache import register, StorageCache
from LiuXin_alpha.caches.cache import create_cache

register()  # Safe to call repeatedly.
cache = create_cache(database, storage_type="rust_backed")
# Or construct the storage layer directly:
storage = StorageCache(database)
storage.read()
```

`rust` is an alias for `rust_backed`. Registration does not change the host's
default backend. Database connections remain owned by the caller. External writes
require explicit reload/invalidation; held child objects follow the existing
snapshot-backend contract. No TTL, eviction, disk persistence, optional vectorized
helpers, or free-threaded Python support is advertised.

Install a locally built wheel with `python -m pip install path/to/wheel.whl`.
A wheel consumer does not need Rust. This repository does not publish packages.

## Build and test

Install stable Rust with rustfmt and Clippy, and CPython 3.14. In a virtual
environment:

```sh
python -m pip install "maturin>=1.9,<2" pytest ruff psutil chardet cssselect lxml numpy python-dateutil
maturin develop --release --locked
cargo test --workspace --locked
cargo fmt --all --check
cargo clippy --workspace --all-targets --locked -- -D warnings
python -m ruff check python scripts tests benchmarks
python -m ruff format --check python scripts tests benchmarks
python -m pytest -c pyproject.toml tests
```

The last command runs standalone tests and skips integration checks when no host
checkout is provided. To run the full local suite and the host contracts:

```sh
python -m pytest -c pyproject.toml tests --host ../LiuXin-alpha --sdk ../LiuXin-alpha-plugins
python scripts/run_contracts.py --host ../LiuXin-alpha --sdk ../LiuXin-alpha-plugins -q
```

The runners add checkout sources to their own process, redirect host runtime data
to temporary directories, and disable bytecode writes. They do not edit either
checkout or register anything in other processes. The contract runner includes
Rust in the host's shared backend matrix and substitutes it in the reference
backend's legacy-write tests. The SDK argument is optional if already installed.

Compatibility is tested against:

- LiuXin-alpha: `72f3b5e11c09b626966955eb29e1ed248bc5fe60`
- LiuXin-alpha-plugins: `85119623a28076e985a3dbc0eeefe2cc2a1b7ae7`

The published LiuXin-alpha revision
`814a59c5c8808246b4da14da2b3325a8e15a9e96` also passes the same tests. CI pins
that revision because the newer local reference is not yet on published `main`.

The host is pre-alpha; its nominal version alone does not establish API
compatibility. Adapter changes should be checked against these contracts before
updating the pinned host revision.

Build distributable artifacts with `maturin build --release --locked --out dist`
and `maturin sdist --out dist`. The CI workflow builds and tests installed wheels
on Linux and Windows; it does not publish them. Linux builds use the compatibility
tag selected by maturin for the build machine's libraries. Use a chosen manylinux
build image when targeting older Linux distributions.

## Architecture

- `crates/cache-core`: Python-independent column storage and directed link indexes.
  Missing values and missing keys remain distinct. IDs and link sequences preserve
  duplicate/order behavior; freed row slots are reused.
- `crates/python`: PyO3 bindings, native scalar values, column-value indexes, field
  maps, and physical link records. Python integers retain arbitrary precision.
  Reverse lookup uses Python hashes and equality, including numeric equivalence
  and identity-sensitive NaNs. Uncommon/custom values remain Python objects; they
  are never pickled, stringified, or silently discarded. GC traverses those references.
- `python/liuxin_alpha_rust/_adapter`: attributed Python API and database coordination
  adapted from the pinned host. Its retained row storage, field maps, and link
  indexes are native. Database reads/writes, schema discovery, ordering policy, and
  lifecycle orchestration remain Python. Returned rows/collections are materialized
  on demand; opaque values keep the reference backend's copying boundaries.

Field snapshots still duplicate projections to preserve held-object semantics.
Scalar accesses cross the Python/Rust boundary and may allocate new Python values.
These costs matter: moving storage to Rust alone does not guarantee speed or memory
improvements. The private `_native` and `_adapter` interfaces are not a stable API.

## Benchmarks

Use an optimized build and run without concurrent builds/tests:

```sh
python benchmarks/cache_paths.py --host ../LiuXin-alpha --sdk ../LiuXin-alpha-plugins \
  --rows 10000 --fanout 8 --repeat 5 --output benchmark-results.json
```

Each backend runs in a separate process with identical string-heavy data. The
report includes load time, 1,000 scalar reads, a full column read, 1,000 reverse
lookups, 1,000 relation traversals, single-row refresh, process RSS, and a small
Python/native mapping-call comparison. Read/refresh timings are medians; loading
is measured once. RSS includes allocator overhead and temporary allocation retention,
not just logical cache size. Ratios above 1 mean Rust took longer. Timing results
are informational and are not flaky CI pass/fail thresholds.

Licensed under GPL-3.0-only. See [NOTICE](NOTICE), [COPYRIGHT](COPYRIGHT), and
[LICENSE](LICENSE) for the inherited LiuXin-alpha attribution.
