# Large libraries: where a Rust cache could help

Written on 28 December 2026, while making LiuXin-alpha open large libraries cheaply. The
question was whether this backend could help. **It can't yet:** it copies every row into
memory, which is the cost that needed removing.

## Measurements

A generated library of 10,000 books, opened with `create_cache`, then searched for one word.
Each run used a fresh process on the same two-core Linux machine, once.

| | `rust_backed` | `schema_backed`, before | `schema_backed`, now |
| --- | ---: | ---: | ---: |
| Load | 69 s | 8.7 s | 1.2 s |
| Memory added by loading | 2.6 GB | 275 MB | 8 MB |
| First one-word search | 86 s | 0.1 s | 0.4 s |
| Next search | 48 s | 0.1 s | 0.06 s |

"Before" is host `main` at `5cd47c9f` plus the EPUB cover fix. "Now" is
[host PR 274](https://github.com/ajCameron/LiuXin-alpha/pull/274) at `ae12cb5b`, not merged
when this was written. `rust_backed` was built from `bc72aa1` and ran on that same host.

The gap is wider than in [the first benchmark](../benchmarks/RESULTS.md), which found 2.1
times the load time and 2.3 times the memory. That one used a few tables and a fake driver; a
real catalogue has over 200 tables.

## Why searches are so slow

The host now searches back from the matches: it asks each table for whole columns, and each
relation for its links by destination. A cache that doesn't offer them still gives the right
answer, but the host then follows the links of every candidate in turn. This backend offers
neither. In PR 274 they are:

- `search_columns(columns)` on a main table: each column's values by row ID;
- `links_back()` on a link view: `(source, destination, type)` by destination ID.

The host's `dev-docs/caches/searching.md` and `rows-on-demand.md` explain both.

## What would be worth building

The first search is now the slow part of the host's cache: about 3 s at 100,000 books,
growing with the library. It does three things in Python, all of them simple loops over many
values:

1. read a few columns of a table, and leave out the empty values;
2. index each relation's links by destination;
3. look for a word in every text value.

A small Rust helper for those three, reading SQLite directly, looks more promising than a
whole second cache. Nothing here has been prototyped, so measure before building it out. It
would have to keep to the host's rules:

- **Values** are converted as the host's driver converts them for the declared column type.
- **Text** is compared by the host's `text_key`, which normalizes Unicode. A quick path is
  safe only for plain ASCII.
- **Transactions:** a second connection sees only committed rows. A search inside a
  transaction that has written must read on the host's own connection.
- **PostgreSQL** catalogues still need the Python path.

## Keeping up with the host

Checked against PR 274 at `ae12cb5b`:

- The host's shared cache contracts pass (`scripts/run_contracts.py`, 101 tests).
- This repository's own tests: 28 pass and one fails,
  `test_failed_full_reindex_preserves_previous_index`. It fails on the host's `main` too. It
  expects both backends to refuse a value that can't be hashed while rows are replaced, and
  the host's no longer does.
- The contracts don't cover searching or reading rows on demand, so passing them says nothing
  about either.

## Rust follow-up

The [current-main review and implementation](../dev-docs/host-main-search-2026-12-28.md)
adds native selected-column and reverse-link hooks, with Linux/Windows search
equivalence tests and a separate synthetic benchmark. The original measurements
above remain historical: eager cache startup and memory use are still follow-up
work, and these measurements do not describe the independent database provider.
