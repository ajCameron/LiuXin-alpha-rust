"""Small protocol adapters over native storage; these retain no row snapshots."""

from collections.abc import Mapping
from typing import Any

from ._native import IdMap


class NativeMapSlot:
    """Convert assigned field snapshots into Rust-owned ID maps."""

    def __init__(self, name: str) -> None:
        self.name = "_native" + name

    def __get__(self, instance, owner=None):
        if instance is None:
            return self
        return instance.__dict__[self.name]

    def __set__(self, instance, value) -> None:
        if not isinstance(value, IdMap):
            native = IdMap()
            for key, item in value.items():
                native[key] = item
            value = native
        instance.__dict__[self.name] = value


class RowView(Mapping[int, dict[str, Any]]):
    def __init__(self, store) -> None:
        self.store = store

    def __getitem__(self, key):
        return self.store.row(key)

    def __iter__(self):
        return iter(dict.fromkeys(self.store.ids()))

    def __len__(self):
        return len(set(self.store.ids()))


class LinkView(Mapping):
    def __init__(self, store, kind: str) -> None:
        self.store = store
        self.kind = kind

    def __getitem__(self, key):
        if self.kind == "row":
            result = self.store.row(key)
            if result is None:
                raise KeyError(key)
            return result
        first, second = key if self.kind == "pair" else (key, None)
        result = self.store.get(self.kind, first, second)
        if not result:
            raise KeyError(key)
        return result

    def __iter__(self):
        return iter(self.store.pairs() if self.kind == "pair" else self.store.keys(self.kind))

    def __len__(self):
        return len(self.store.pairs() if self.kind == "pair" else self.store.keys(self.kind))
