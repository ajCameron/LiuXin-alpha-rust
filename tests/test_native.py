"""Native storage regressions independent of the LiuXin host installation."""

import gc
import math
import weakref
from decimal import Decimal

import pytest
from liuxin_alpha_rust._native import ColumnStore, IdMap, LinkRecord, LinkStore


class StringSubclass(str):
    pass


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        False,
        -3,
        2**200,
        1.25,
        -0.0,
        float("inf"),
        float("-inf"),
        "Cafe\u0301 雪 👩‍💻",
        "\ud800",
        b"\x00\xff",
        Decimal("1.2"),
        StringSubclass("hello"),
        ("a", 4, None),
    ],
)
def test_scalar_roundtrip_preserves_type_and_value(value):
    store = ColumnStore(["id", "value"])
    store.replace([(2, {"id": 2, "value": value})])
    actual = store.values("value")[0]
    assert actual == value
    assert type(actual) is type(value)
    assert store.lookup("value", value) == [2]
    if isinstance(value, float) and value == 0:
        assert math.copysign(1, value) == math.copysign(1, actual)


def test_numeric_equality_and_nan_identity():
    nan = float("nan")
    other_nan = float("nan")
    store = ColumnStore(["value"])
    store.replace(
        [(i, {"value": v}) for i, v in enumerate([True, 1, 1.0, Decimal(1), nan, other_nan])]
    )
    assert store.lookup("value", True) == [0, 1, 2, 3]
    assert store.lookup("value", Decimal(1)) == [0, 1, 2, 3]
    assert store.lookup("value", nan) == [4]
    assert store.lookup("value", other_nan) == [5]
    assert store.lookup("value", float("nan")) == []


def test_duplicate_ids_patch_delete_and_missing_keys():
    store = ColumnStore(["id", "value"])
    store.replace(
        [
            (8, {"id": 8, "value": "old", "extra": "retained"}),
            (2, {"id": 2}),
            (8, {"id": 8, "value": "new", "extra": 3}),
        ]
    )
    assert store.ids() == [2, 8, 8]
    assert store.values("value") == [None, "new", "new"]
    assert store.row(8) == {"id": 8, "value": "new", "extra": 3}
    store.patch(8, {"id": 8, "value": "changed"})
    assert store.lookup("value", "new") == []
    assert store.lookup("value", "changed") == [8]
    assert "extra" not in store.row(8)
    store.delete([8])
    assert store.ids() == [2]
    store.patch(9, {"id": 9, "value": False})
    assert store.ids() == [2, 9]
    store.patch(2, None)
    assert store.ids() == [9]
    assert store.lookup("value", None) == []


def test_unhashable_values_and_unknown_columns_raise():
    store = ColumnStore(["value"])
    with pytest.raises(KeyError):
        store.values("value")
    store.replace([(1, {"value": "ok"})])
    with pytest.raises(TypeError):
        store.lookup("value", [])
    with pytest.raises(KeyError):
        store.lookup("unknown", None)
    with pytest.raises(TypeError):
        store.replace([(1, {"value": []})])


def test_id_map_supports_arbitrary_ids_and_mapping_protocol():
    values = IdMap()
    values[2**200] = ("雪", 1)
    values[-2] = False
    assert dict(values) == {2**200: ("雪", 1), -2: False}
    values[2**200] = "changed"
    assert list(values) == [2**200, -2]
    assert values.pop(-2) is False
    assert values.get(9, "missing") == "missing"
    del values[2**200]
    assert not values


def record(sequence, src=1, dst=2, row_id=None):
    return LinkRecord(
        src_id=src,
        dst_id=dst,
        row_id=row_id,
        row_dict={"id": row_id, "text": "雪"},
        link_type="author",
        priority=1.0,
        sequence=sequence,
    )


def test_link_index_duplicate_pairs_reverse_and_bounded_removal():
    store = LinkStore()
    first, second, reverse = record(0, row_id=8), record(1, row_id=9), record(2, 2, 1)
    for item in (first, second, reverse):
        store.insert(item)
    assert store.get("pair", 1, 2) == [first, second]
    assert store.get("src", 2, None) == [reverse]
    assert store.get("dst", 2, None) == [first, second]
    assert store.row(8) is first
    assert store.repeated("src") == 1
    store.remove(first)
    assert store.get("pair", 1, 2) == [second]
    assert store.row(8) is None
    assert store.repeated("src") == 0
    assert second.row_dict == {"id": 9, "text": "雪"}


def test_opaque_cycles_are_visible_to_python_gc():
    class Payload:
        pass

    value = Payload()
    reference = weakref.ref(value)
    values = IdMap()
    values[1] = value
    value.owner = values
    del value, values
    gc.collect()
    assert reference() is None


def test_link_record_cycle_is_collectable():
    class Payload:
        pass

    value = Payload()
    reference = weakref.ref(value)
    item = LinkRecord(
        src_id=1,
        dst_id=2,
        row_id=3,
        row_dict={"custom": value},
        link_type=None,
        priority=None,
        sequence=0,
    )
    value.owner = item
    del value, item
    gc.collect()
    assert reference() is None


def test_column_store_cycle_is_collectable():
    class Payload:
        pass

    value = Payload()
    reference = weakref.ref(value)
    store = ColumnStore(["value"])
    store.replace([(1, {"value": value})])
    value.owner = store
    del value, store
    gc.collect()
    assert reference() is None


def test_native_link_keys_follow_first_insertion_order():
    store = LinkStore()
    store.insert(record(0, 5, 9))
    store.insert(record(1, 2, 8))
    store.insert(record(2, 5, 8))
    assert store.keys("src") == [5, 2]
    assert store.keys("dst") == [9, 8]
    assert store.pairs() == [(5, 9), (2, 8), (5, 8)]
