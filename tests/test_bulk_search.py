"""Selected-column/reverse-link hooks and current-host search integration."""

from decimal import Decimal

import pytest
from liuxin_alpha_rust._native import ColumnStore, LinkRecord, LinkStore


def test_selected_columns_preserve_values_and_follow_mutations():
    values = [None, False, 0, "", "Straße ﬁ e\u0301 雪", b"", Decimal("1.2"), 2**100]
    store = ColumnStore(["id", "value"])
    store.replace([(i, {"id": i, "value": value}) for i, value in enumerate(values)])
    expected = {i: value for i, value in enumerate(values) if value is not None}
    found = store.search_columns(["value", "absent", "value"])
    assert found == {"value": expected, "absent": {}}
    assert {i: type(value) for i, value in found["value"].items()} == {
        i: type(value) for i, value in expected.items()
    }
    store.patch(1, {"id": 1, "value": "changed"})
    store.delete([2])
    assert store.search_columns(["value"])["value"] == {
        **{i: value for i, value in expected.items() if i != 2},
        1: "changed",
    }
    assert found["value"] == expected
    store.replace([])
    assert store.search_columns(["value"]) == {"value": {}}
    assert store.search_columns([]) == {}


def test_selected_columns_use_last_duplicate_payload_without_hashing():
    store = ColumnStore(["id"])
    store.replace(
        [
            (8, {"id": 8, "extra": "old"}),
            (-2, {"id": -2}),
            (8, {"id": 8, "extra": ["unhashable"]}),
            (2**100, {"id": 2**100, "extra": False}),
        ]
    )
    assert store.search_columns(["extra"]) == {"extra": {8: ["unhashable"], 2**100: False}}
    assert list(store.search_columns(["id"])["id"]) == [-2, 8, 2**100]


def test_reverse_links_preserve_raw_types_duplicates_and_identity():
    store = LinkStore()
    records = []
    for sequence, (row_id, src, dst, kind) in enumerate(
        [
            (7, 1, 2, "old"),
            (8, 1, 2, False),
            (7, -2, 2**100, "雪"),
            (9, 1, 2, "aut"),
            (10, 2, 1, None),
        ]
    ):
        item = LinkRecord(
            src_id=src,
            dst_id=dst,
            row_id=row_id,
            row_dict={"id": row_id, "kind": kind, "unused": ["large payload"]},
            link_type=None if kind is None else str(kind),
            priority=None,
            sequence=sequence,
        )
        records.append(item)
        store.insert(item)
    expected = {2**100: [(-2, 2**100, "雪")], 2: [(1, 2, False), (1, 2, "aut")], 1: [(2, 1, None)]}
    assert store.links_back("id", "kind") == expected
    assert list(store.links_back("id", "kind")) == list(expected)
    # Without a physical identity column, every record survives.
    assert store.links_back(None, "kind")[2] == [(1, 2, "old"), (1, 2, False), (1, 2, "aut")]
    assert store.links_back("id", None)[2] == [(1, 2, None), (1, 2, None)]
    store.remove(records[1])
    assert store.links_back("id", "kind")[2] == [(1, 2, "aut")]
    store.clear()
    assert store.links_back("id", "kind") == {}


@pytest.fixture
def search_db(host):
    from LiuXin_alpha.databases.schema_specs import (
        LinkCardinality,
        StorageLinkSpec,
        StorageSchemaSpec,
    )

    tables = {
        "books": host.make_table(
            "books", ("id", "title"), is_main_table=True, linked_tables=("tags",)
        ),
        "tags": host.make_table(
            "tags", ("id", "tag"), is_main_table=True, linked_tables=("books",)
        ),
        "book_tags": host.make_table(
            "book_tags", ("id", "book_id", "tag_id", "kind"), is_link_table=True
        ),
    }
    link = StorageLinkSpec(
        primary_table="books",
        secondary_table="tags",
        link_table="book_tags",
        cardinality=LinkCardinality.MANY_TO_MANY,
        primary_link_col="book_id",
        secondary_link_col="tag_id",
        type_link_col="kind",
        typed=True,
    )
    return host.make_fake_db(
        StorageSchemaSpec(tables=tables, interlinks=(link,), intralinks=()),
        {
            "books": [
                {"id": 0, "title": "Straße"},
                {"id": 1, "title": "ﬁre"},
                {"id": 2, "title": "e\u0301 雪"},
            ],
            "tags": [{"id": 10, "tag": "Novel"}, {"id": 11, "tag": "雪"}],
            "book_tags": [
                {"id": 100, "book_id": 0, "tag_id": 10, "kind": "aut"},
                {"id": 101, "book_id": 1, "tag_id": 10, "kind": "trl"},
                {"id": 102, "book_id": 2, "tag_id": 11, "kind": "aut"},
                {"id": 103, "book_id": 2, "tag_id": 11, "kind": "aut"},
            ],
        },
    )


@pytest.mark.parametrize("variant", ["regular", "identityless", "duplicates", "missing"])
def test_hooks_match_current_host_and_reload(search_db, variant, monkeypatch):
    from LiuXin_alpha.caches.cache_plugins.schema_backed.storage_cache import (
        SchemaBackedStorageCache,
    )
    from liuxin_alpha_rust.cache import StorageCache

    if variant == "identityless":
        get_id = search_db.driver_wrapper.get_id_column
        monkeypatch.setattr(
            search_db.driver_wrapper,
            "get_id_column",
            lambda table: None if table == "book_tags" else get_id(table),
        )
    rows = search_db.driver_wrapper._rows_by_table
    if variant == "duplicates":
        rows["book_tags"].append({"id": 100, "book_id": 2, "tag_id": 11, "kind": False})
    elif variant == "missing":
        rows["book_tags"].extend(
            [
                {"id": 104, "book_id": None, "tag_id": 10},
                {"id": 105, "book_id": 0, "tag_id": None},
            ]
        )
    reference, rust = [cls(search_db) for cls in (SchemaBackedStorageCache, StorageCache)]
    try:
        for cache in (reference, rust):
            cache.read()
        if not hasattr(reference.get_main_table("books"), "search_columns"):
            pytest.skip("Host predates optional bulk search hooks")
        for generation in range(2):
            for name, columns in (("books", ["title", "id"]), ("tags", ["tag"])):
                assert rust.get_main_table(name).search_columns(
                    columns
                ) == reference.get_main_table(name).search_columns(columns)
            for left, right in (("books", "tags"), ("tags", "books")):
                assert (
                    rust.get_link_table(left, right).links_back()
                    == reference.get_link_table(left, right).links_back()
                )
            rows = search_db.driver_wrapper._rows_by_table
            rows["books"][0]["title"] = "changed"
            rows["book_tags"].pop()
            rows["book_tags"][0]["tag_id"] = 11
            for cache in (reference, rust):
                cache.reload()
    finally:
        reference.close()
        rust.close()


@pytest.fixture
def query_cache(search_db):
    pytest.importorskip("LiuXin_alpha.caches.whole_table_search")
    from LiuXin_alpha.caches.cache import create_cache
    from liuxin_alpha_rust.cache import register

    register()
    cache = create_cache(search_db, "rust_backed")
    yield cache
    cache.close()


def test_whole_table_search_matches_forward_without_candidate_walk(query_cache, monkeypatch):
    from LiuXin_alpha.caches.api import CacheQuery
    from LiuXin_alpha.caches.predicates import PredicateEvaluator
    from LiuXin_alpha.caches.whole_table_search import WholeTableSearch
    from LiuXin_alpha.databases.db_types.query_types import BooleanMatch, LinkedMatch, TextMatch

    cache = query_cache
    engine = cache._query_engine
    spec = cache.storage.get_link_table("books", "tags").link_spec
    predicates = [TextMatch(("title",), text) for text in ("strasse", "fire", "é", "雪", "absent")]
    predicates += [
        LinkedMatch(spec, TextMatch(("tag",), "novel"), link_type=role) for role in ("aut", "trl")
    ]
    predicates.append(BooleanMatch("not", (predicates[-1],)))
    forward = PredicateEvaluator(engine)
    expected = [
        forward.evaluate("books", predicate, engine._all_ids("books")) for predicate in predicates
    ]
    assert expected[:2] == [{0}, {1}]
    assert expected[-3:-1] == [{0}, {1}]

    def no_walk(*args, **kwargs):
        raise AssertionError("Search fell back to walking each candidate")

    monkeypatch.setattr(PredicateEvaluator, "relations", no_walk)
    for predicate, ids in zip(predicates, expected, strict=True):
        engine.reset()
        assert WholeTableSearch(engine).matching("books", predicate) == ids
        assert cache.query(CacheQuery("books", where=predicate)).total_count == len(ids)


def test_dangling_links_keep_host_error_and_count_keeps_fallback(query_cache):
    from LiuXin_alpha.caches.api import CacheQuery
    from LiuXin_alpha.caches.whole_table_search import WholeTableSearch
    from LiuXin_alpha.databases.db_types.query_types import (
        CountMatch,
        LinkedMatch,
        MissingSearchReference,
        TextMatch,
    )

    cache = query_cache
    assert (
        WholeTableSearch(cache._query_engine).matching("books", CountMatch("title", "gte", 1))
        is None
    )
    spec = cache.storage.get_link_table("books", "tags").link_spec
    where = LinkedMatch(spec, TextMatch(("tag",), "novel"))
    cache.storage.get_main_table("tags")._store.delete([10])
    cache._query_engine.reset()
    assert WholeTableSearch(cache._query_engine).matching("books", where) is None
    with pytest.raises(MissingSearchReference):
        cache.query(CacheQuery("books", where=where))
