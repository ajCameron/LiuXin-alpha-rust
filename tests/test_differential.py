"""Compare observable Python behavior against the host's reference snapshot backend."""

import random
from copy import deepcopy
from decimal import Decimal

import pytest


def table_pair(host, rows):
    from LiuXin_alpha.caches.cache_plugins.schema_backed.storage_tables.single_table import (
        SchemaBackedMainTableCache,
    )
    from LiuXin_alpha.databases.schema_specs import StorageSchemaSpec
    from liuxin_alpha_rust._adapter.storage_tables.single_table import RustMainTableCache

    spec = host.make_table("items", ("id", "value"), is_main_table=True)
    db = host.make_fake_db(
        StorageSchemaSpec(tables={"items": spec}, interlinks=(), intralinks=()), {"items": rows}
    )
    tables = [cls(spec, db) for cls in (SchemaBackedMainTableCache, RustMainTableCache)]
    for table in tables:
        table.read(db)
    return db, tables


def check_tables(tables):
    reference, rust = tables
    assert rust.row_ids == reference.row_ids
    assert rust.column_headings == reference.column_headings
    for row_id in rust.row_ids:
        expected = reference.get_row_snapshot(row_id)
        actual = rust.get_row_snapshot(row_id)
        assert actual == expected
        assert list(actual) == list(expected)
        assert {k: type(v) for k, v in actual.items()} == {k: type(v) for k, v in expected.items()}
    for column in reference.column_headings:
        assert rust.get_values_for(column) == reference.get_values_for(column)
        assert rust.get_unique_values(column) == reference.get_unique_values(column)
        for value in reference.get_unique_values(column):
            assert rust.get_ids_for_value(column, value) == reference.get_ids_for_value(
                column, value
            )


def test_values_duplicates_missing_ids_and_snapshot_copy(host):
    rows = [
        {"id": 8, "value": "old"},
        {"value": "ignored"},
        {"id": None},
        {"value": "雪", "id": 8, "extra": {"nested": [1]}},
        {"id": -2},
        {"id": 2**100, "value": 2**200},
    ]
    _, tables = table_pair(host, rows)
    check_tables(tables)
    for table in tables:
        snapshot = table.get_row_snapshot(8)
        snapshot["extra"]["nested"].append(2)
        assert table.get_row_snapshot(8)["extra"] == {"nested": [1]}


def test_randomized_bounded_refresh_and_reverse_indexes(host):
    rng = random.Random(761)
    values = [None, 1, True, 1.0, "雪", "Cafe\u0301", "Café", b"\x00", Decimal("3.14")]
    rows = [{"id": i, "value": rng.choice(values)} for i in range(30)]
    db, tables = table_pair(host, deepcopy(rows))
    for _ in range(80):
        row_id = rng.randrange(40)
        population = db.driver_wrapper._rows_by_table["items"]
        population[:] = [row for row in population if row["id"] != row_id]
        if rng.randrange(4):
            population.append({"id": row_id, "value": rng.choice(values)})
        for table in tables:
            table._refresh_ids({row_id})
        check_tables(tables)


def test_errors_and_database_failure_propagate(host, monkeypatch):
    db, tables = table_pair(host, [{"id": 1, "value": "old"}])
    for table in tables:
        with pytest.raises(KeyError) as err:
            table.get_row_snapshot(9)
        assert err.value.args == (9,)
        with pytest.raises(KeyError):
            table.get_values_for("missing")
        with pytest.raises(TypeError):
            table.get_ids_for_value("value", [])

    def fail(*args, **kwargs):
        raise OSError("driver failed")

    monkeypatch.setattr(db.driver_wrapper, "get_all_rows", fail, raising=False)
    for table in tables:
        with pytest.raises(OSError, match="driver failed"):
            table.read(db)
        assert table.get_row_snapshot(1)["value"] == "old"


def test_registration_and_native_ownership(host):
    from LiuXin_alpha.caches.cache_plugins.registry import load_cache_plugin
    from LiuXin_alpha.databases.schema_specs import StorageSchemaSpec
    from liuxin_alpha_rust._native import ColumnStore, IdMap, LinkStore
    from liuxin_alpha_rust.cache import StorageCache, register

    register()
    register()
    assert load_cache_plugin("rust") is StorageCache
    assert load_cache_plugin("rust_backed") is StorageCache
    spec = host.make_table("items", ("id", "value"), is_main_table=True)
    db = host.make_fake_db(
        StorageSchemaSpec(tables={"items": spec}, interlinks=(), intralinks=()),
        {"items": [{"id": 1, "value": "x"}]},
    )
    cache = StorageCache(db)
    cache.read()
    table = cache.get_main_table("items")
    field = cache.get_field("items.value")
    assert isinstance(table._store, ColumnStore)
    assert isinstance(field._ids_values_map, IdMap)
    assert not isinstance(table._rows_by_id, dict)
    assert all(isinstance(link._store, LinkStore) for link in cache.link_tables.values())
    cache.close()
    assert not cache.is_loaded
    assert cache.db is None


def test_failed_full_reindex_preserves_previous_index(host):
    _, (reference, rust) = table_pair(host, [{"id": 1, "value": "old"}])
    tables = [rust]
    if hasattr(reference, "search_columns"):
        # Current main builds value indexes on demand. The Rust snapshot cache
        # still hashes eagerly; bulk search support does not change that contract.
        reference._replace_rows([{"id": 2, "value": []}])
        assert reference.row_ids == (2,)
        assert reference.search_columns(["value"])["value"] == {2: []}
        with pytest.raises(TypeError):
            reference.get_ids_for_value("value", "old")
    else:
        tables.append(reference)
    for table in tables:
        with pytest.raises(TypeError):
            table._replace_rows([{"id": 2, "value": []}])
        assert table.get_ids_for_value("value", "old") == {1}
        assert table.row_ids == (2,)
        assert table.get_row_snapshot(2)["value"] == []
