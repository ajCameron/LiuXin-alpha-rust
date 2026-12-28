# Applying the large-library changes from host main

This cache port targets host **94bb9313c06e29f824e35679999406e8cb68628c** (PR 274)
and SDK **3a03105e197e14e8d6b8f5d7a03eb3f44d8702af**. CI now checks those pins and
runs the whole-table search contracts on Linux and Windows. The active sibling
checkout was not changed. Independent database-provider work remains outside this
review; its development reference gates still use host
**38fa44df991ea2b9bb9cf4d014d481697ad8ddec**.

## What matters for the port

Host main now opens `schema_backed` tables on demand, batches requested IDs,
copies selected columns for searches, and searches backwards from matching linked
rows. SQL paging avoids materializing an entire catalogue to display one page.
Transaction participants distinguish committed reads, caller-owned writes and
older read snapshots. These changes alter the useful unit of native work: selected
columns and bounded reads take priority over copying an entire Python cache.

The [large-library measurements](../docs/large-libraries-2026-12-28.md) concern
the older `rust_backed` snapshot cache. They do not measure the independent Rust
database provider completed in stage 3. Keep those two components separate when
choosing defaults or comparing performance.

## Implemented now

* `RustMainTableCache.search_columns` copies only requested columns from native
  storage, with one logical entry per row ID and the last duplicate payload.
  Only missing values and `None` are omitted; zero, false and empty strings remain.
* `RustLinkTable.links_back` returns minimal source/destination/raw-type triples.
  Direction, duplicate physical pairs, physical row identity, absent identity
  columns, missing endpoints and arbitrary-size IDs follow the current host hooks.
* Native loops avoid building complete Python row dictionaries. The host retains
  its predicates, Unicode text policy, unsupported-query fallback and dangling-link
  errors. Neither table retains a new search-copy cache; every call reflects its
  current native store after refresh/reload. Calls retain the GIL and use the
  host's existing cache-lock discipline.
* The contract runner can execute the upstream randomized whole-table search suite
  against Rust with `--whole-table-search`. The one upstream test which mutates
  Python-private row dictionaries has an explicit Rust equivalent in
  `tests/test_bulk_search.py`.

The changed unhashable-value test records an intentional remaining difference:
current host builds value indexes lazily, whereas Rust still hashes declared
columns during replacement. It asserts both behaviors rather than assuming the
old host's eager failure is universal.

## Next porting priorities

1. Extend **current-host provider acceptance** around deferred cache reads and
   `column_reads`, `ordered_pages` and transaction participants. Explicitly test
   caller-owned writes, rollback, old WAL snapshots and external change-log catch-up
   before moving the nine reference gates to the new host pin.
2. Make **opening and browsing bounded**. Use the host's on-demand coordinator with
   the native database provider, then add native column/batch/page primitives where
   profiling warrants them. For the optional Rust snapshot cache, defer table and
   field population together; deferring only row storage still leaves eager field
   maps. Avoid implicit all-row reads through compatibility properties.
3. Add **transaction-aware bounded caching** only with ownership and invalidation
   tests. The host's 20,000-row retention and 10,000-ID promotion thresholds are
   starting measurements, not universal native defaults. Uncommitted values must
   be forgotten at transaction completion, and read snapshots must not undo a
   cache's newer committed state.
4. Profile **native search loops** after those boundaries are right. Preserve host
   Unicode and typed-value semantics, use explicit fallback for unsupported values,
   and compare identical outputs on Linux and Windows before accepting speed claims.

## Reproduction and evidence

This review branch is based on Rust `main` and contains only the cache search
changes. The independent database-provider work remains in the development
checkout. Its earlier 64-case integration result and 170-file wheel manifest do
not describe this smaller branch. Branch-specific validation and wheel provenance
are recorded in [structured evidence](host-main-search-2026-12-28.json).

Validation of this branch: **38 repository tests pass on each platform**, and
**115 upstream cache/search tests pass on each platform** with one documented
private-internals skip. Rust workspace tests (two), Clippy with warnings denied,
formatting and Ruff checks pass. A Linux cache-path benchmark smoke check also
passes. All **19 package files and the native binary** match each platform's
fresh wheel before and after tests. CI is configured to repeat the checks; local
results do not claim a completed remote CI run.

Use an installed, freshly built wheel; the native extension beside repository
Python sources may be older. With Python 3.14 and explicit host/SDK checkouts:

```sh
python -B -m pytest -q tests/test_native.py tests/test_differential.py tests/test_bulk_search.py --host=HOST --sdk=SDK
python -B scripts/run_contracts.py --host=HOST --sdk=SDK --whole-table-search -q
python -B benchmarks/cache_bulk_search.py --host=HOST --sdk=SDK --output=bulk.json
python -B benchmarks/cache_bulk_search.py --host=HOST --sdk=SDK --without-bulk --output=walk.json
```

Run benchmark modes in separate processes after validation workers finish. This
synthetic workload measures post-load searches; it does not establish startup,
memory, concurrency or whole-catalogue speed guarantees.

Raw build logs, wheels, JUnit reports, verification manifests and benchmark outputs
for this branch are under `dist/host-main-review-20261228/pr-{linux,windows}/`
and the adjacent `pr-*` logs. Earlier development-checkout evidence is kept
separately in the parent artifact directory. Tests use isolated fresh-wheel
overlays so the development environment's installed provider package is preserved.
