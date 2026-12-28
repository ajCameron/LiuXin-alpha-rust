# SPDX-License-Identifier: GPL-3.0-only
# Adapted from LiuXin-alpha; see NOTICE.
from __future__ import annotations

from typing import TYPE_CHECKING

from liuxin_alpha_rust._native import ColumnStore
from liuxin_alpha_rust._views import RowView

if TYPE_CHECKING:
    from LiuXin_alpha.databases.api.database_api.database_api import DatabaseAPI
from collections.abc import Collection, Iterable, Mapping
from copy import deepcopy
from typing import Any, cast

from LiuXin_alpha.caches.api.storage_cache_api.storage_tables_api.base_table_api import (
    TableMetadata,
)
from LiuXin_alpha.caches.api.storage_cache_api.storage_tables_api.single_table_api import (
    StorageCacheSingleTableAPI,
)
from LiuXin_alpha.databases.row import Row
from LiuXin_alpha_plugins.api.database.schema import StorageTableSpec

from liuxin_alpha_rust._adapter.common import _column_type_map, _default_value_column, _ensure_db


class RustMainTableCache(StorageCacheSingleTableAPI):
    spec: StorageTableSpec

    def __init__(self, spec: StorageTableSpec, db: DatabaseAPI) -> None:
        metadata = TableMetadata(
            table_name=spec.name, main_table=True, is_interlink=False, is_intralink=False
        )
        super().__init__(table=spec.name, db=db, metadata=metadata)
        self.spec = spec
        self._loaded = False
        self._store = ColumnStore(self.column_headings)
        self._rows_by_id = RowView(self._store)

    @property
    def id_column(self) -> str:
        if self.spec.id_column is None:
            raise RuntimeError(f"Table {self.table!r} does not expose an id column")
        return self.spec.id_column

    @property
    def default_value_column(self) -> str | None:
        return _default_value_column(self.spec)

    @property
    def row_ids(self):
        return tuple(self._store.ids())

    @property
    def column_headings(self) -> list[str]:
        return [col.name for col in self.spec.columns]

    @property
    def column_types(self) -> dict[str, str]:
        return _column_type_map(self.spec)

    def _row_from_snapshot(self, row_dict: Mapping[str, Any]) -> Row:
        return Row(
            database=self._require_attachment(), row_dict=deepcopy(dict(row_dict)), read_only=True
        )

    def _refresh_indexes(self):
        self._store.reindex()

    def _replace_rows(self, row_dicts):
        rows = []
        for row in row_dicts:
            copied = deepcopy(dict(row))
            row_id = copied.get(self.id_column)
            if row_id is not None:
                rows.append((int(row_id), copied))
        self._store.replace(rows)
        self._loaded = True

    def read(self, db: DatabaseAPI | None) -> None:
        db = _ensure_db(self.db, db)
        self.db = db
        try:
            row_dicts = db.driver_wrapper.get_all_rows(self.table)
        except AttributeError:
            rows = db.get_all_rows(self.table, iterator_return=False)
            row_dicts = [cast(dict[str, Any], row.row_dict) for row in rows]
        self._replace_rows(row_dicts)

    def reload(self, db: DatabaseAPI | None) -> None:
        self.read(db=db)

    def linked_to(self) -> Iterable[str]:
        return tuple(self.spec.linked_tables)

    def get_values_for(self, column):
        return self._store.values(column)

    def search_columns(self, columns: Collection[str]) -> Mapping[str, Mapping[int, Any]]:
        """Copy selected columns for host search, omitting only missing/None values.

        The host holds its cache lock while reading. The table retains no copies,
        so refreshes and reloads need no additional search-cache invalidation.
        Callers must not mutate the returned values.
        """
        return self._store.search_columns(list(columns))

    def get_unique_values(self, column):
        return set(self._store.unique(column))

    def get_ids_for_value(self, column, value):
        return set(self._store.lookup(column, value))

    def get_col_value_from_id(self, table_id: int) -> Any:
        row_dict = self.get_row_snapshot(table_id)
        default_column = self.default_value_column
        if default_column is None:
            return row_dict
        return row_dict.get(default_column)

    def has_id(self, table_id):
        return self._store.contains(int(table_id))

    def get_row_snapshot(self, table_id):
        row_id = int(table_id)
        if not self._store.contains(row_id):
            raise KeyError(row_id)
        return deepcopy(self._store.row(row_id))

    def get_row(self, table_id: int) -> Row:
        return self._row_from_snapshot(self.get_row_snapshot(table_id))

    def _normalize_row_payload(
        self, table_id_val_map: Mapping[int, Any], target_column: str | None
    ) -> dict[int, dict[str, Any]]:
        payloads: dict[int, dict[str, Any]] = {}
        chosen_column = target_column or self.default_value_column
        if chosen_column is None:
            raise RuntimeError(f"Table {self.table!r} has no sensible default value column")
        for table_id, value in table_id_val_map.items():
            row_id = int(table_id)
            if isinstance(value, Mapping):
                payload = deepcopy(dict(value))
                payload[self.id_column] = row_id
            else:
                payload = {self.id_column: row_id, chosen_column: value}
            payloads[row_id] = payload
        return payloads

    def _refresh_ids(self, table_ids):
        db = _ensure_db(self.db)
        for row_id in {int(value) for value in table_ids}:
            row = db.get_row_from_id(self.table, row_id)
            payload = None if row is None else deepcopy(dict(row.row_dict))
            self._store.patch(row_id, payload)

    def create(
        self,
        table_id_val_map: Mapping[int, Any],
        db: DatabaseAPI | None,
        target_column: str | None = None,
        allow_case_change: bool = False,
    ) -> None:
        del allow_case_change
        self._create_to_db(table_id_val_map, db, target_column=target_column)
        self._create_to_cache(table_id_val_map, target_column=target_column)

    def _create_to_cache(
        self,
        table_id_val_map: Mapping[int, Any],
        target_column: str | None = None,
        allow_case_change: bool = False,
    ) -> None:
        del target_column, allow_case_change
        self._refresh_ids(table_id_val_map.keys())

    def _create_to_db(
        self,
        table_id_val_map: Mapping[int, Any],
        db: DatabaseAPI | None,
        target_column: str | None = None,
        allow_case_change: bool = False,
    ) -> None:
        del allow_case_change
        db = _ensure_db(self.db, db)
        payloads = self._normalize_row_payload(table_id_val_map, target_column)
        for payload in payloads.values():
            db.driver_wrapper.add_row(payload)

    def update(
        self,
        table_id_val_map: Mapping[int, Any],
        db: DatabaseAPI | None,
        target_column: str | None = None,
        allow_case_change: bool = False,
    ) -> None:
        self._update_db(
            table_id_val_map, db, target_column=target_column, allow_case_change=allow_case_change
        )
        self._update_cache(
            table_id_val_map, target_column=target_column, allow_case_change=allow_case_change
        )

    def _update_cache(
        self,
        table_id_val_map: Mapping[int, Any],
        target_column: str | None = None,
        allow_case_change: bool = False,
    ) -> None:
        del target_column, allow_case_change
        self._refresh_ids(table_id_val_map.keys())

    def _update_db(
        self,
        table_id_val_map: Mapping[int, Any],
        db: DatabaseAPI | None,
        target_column: str | None = None,
        allow_case_change: bool = False,
    ) -> None:
        db = _ensure_db(self.db, db)
        payloads = self._normalize_row_payload(table_id_val_map, target_column)
        chosen_column = target_column or self.default_value_column
        for row_id, payload in payloads.items():
            if isinstance(table_id_val_map[row_id], Mapping):
                current = db.get_row_from_id(self.table, row_id)
                if current is None:
                    raise KeyError(f"No such row in {self.table!r}: {row_id}")
                merged = deepcopy(cast(dict[str, Any], current.row_dict))
                merged.update(payload)
                db.driver_wrapper.update_row(merged)
                continue
            if chosen_column is None:
                raise RuntimeError(f"Table {self.table!r} has no sensible default value column")
            current_value = None
            if self.has_id(row_id):
                current_value = self._rows_by_id[row_id].get(chosen_column)
            new_value = payload.get(chosen_column)
            if (
                not allow_case_change
                and isinstance(current_value, str)
                and isinstance(new_value, str)
                and (current_value.lower() == new_value.lower())
            ):
                continue
            db.driver_wrapper.update_column(self.table, row_id, chosen_column, new_value)

    def delete(self, table_ids: Iterable[int], db: DatabaseAPI | None) -> None:
        self._delete_from_db(table_ids, db)
        self._delete_from_cache(table_ids)

    def _delete_from_cache(self, table_ids):
        self._store.delete(list({int(value) for value in table_ids}))

    def _delete_from_db(self, table_ids: Iterable[int], db: DatabaseAPI | None) -> None:
        db = _ensure_db(self.db, db)
        ids = {int(table_id) for table_id in table_ids}
        if ids:
            db.driver_wrapper.delete_by_id(self.table, ids)


__all__ = ["RustMainTableCache"]
