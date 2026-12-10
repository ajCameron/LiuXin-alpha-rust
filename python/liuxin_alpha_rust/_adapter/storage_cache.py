# SPDX-License-Identifier: GPL-3.0-only
# Adapted from LiuXin-alpha; see NOTICE for source revision and attribution.
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from LiuXin_alpha.databases.api.database_api.database_api import DatabaseAPI
    from LiuXin_alpha_plugins.api.database.schema import StorageSchemaSpec
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from LiuXin_alpha.databases.api import DatabaseAPI
from collections import defaultdict
from collections.abc import Iterable, Sequence
from typing import Any

from LiuXin_alpha.caches.api.storage_cache_api.storage_cache_api import (
    FieldKey,
    StorageCacheAPI,
    StorageCacheCapabilities,
)
from LiuXin_alpha.caches.api.storage_cache_api.storage_fields_api.base_field_api import (
    FieldBasicInterfaceAPI,
)
from LiuXin_alpha.caches.api.storage_cache_api.storage_tables_api.base_table_api import (
    StorageCacheBaseTableAPI,
    TableTypes,
)
from LiuXin_alpha.caches.api.storage_cache_api.storage_tables_api.link_tables_api.many_many_tables_api import (
    StorageCacheManyToManyLinkTable,
)
from LiuXin_alpha.caches.api.storage_cache_api.storage_tables_api.link_tables_api.many_one_tables_api import (
    StorageCacheManyToOneLinkTable,
)
from LiuXin_alpha.caches.api.storage_cache_api.storage_tables_api.link_tables_api.one_many_tables_api import (
    StorageCacheOneToManyLinkTable,
)
from LiuXin_alpha.caches.api.storage_cache_api.storage_tables_api.link_tables_api.one_one_tables_api import (
    StorageCacheOneToOneLinkTable,
)
from LiuXin_alpha.caches.api.storage_cache_api.storage_tables_api.single_table_api import (
    StorageCacheSingleTableAPI,
)

from liuxin_alpha_rust._adapter.common import _ensure_db
from liuxin_alpha_rust._adapter.storage_fields.many_many_field import RustManyManyField
from liuxin_alpha_rust._adapter.storage_fields.many_one_field import RustManyOneField
from liuxin_alpha_rust._adapter.storage_fields.one_many_field import RustOneManyField
from liuxin_alpha_rust._adapter.storage_fields.one_one_field import (
    RustSameTableField,
    RustTwoTableOneOneField,
)
from liuxin_alpha_rust._adapter.storage_tables.link_tables.link_table import RustLinkTable
from liuxin_alpha_rust._adapter.storage_tables.single_table import RustMainTableCache


class RustStorageCache(StorageCacheAPI):
    plugin_name = "rust_backed"
    _main_table_type = RustMainTableCache
    plugin_capabilities = StorageCacheCapabilities(
        live_reads=False,
        live_child_objects=False,
        vectorized_helpers=False,
        requires_reload_for_external_changes=True,
    )

    def __init__(self, db: DatabaseAPI | None) -> None:
        super().__init__(db)
        self._main_tables: dict[str, RustMainTableCache] = {}
        self._link_tables: dict[tuple[str, str], RustLinkTable] = {}
        self._fields: dict[str, FieldBasicInterfaceAPI[Any]] = {}
        self._field_objects: dict[str, FieldBasicInterfaceAPI[Any]] = {}
        self._schema: StorageSchemaSpec | None = None
        self._is_loaded = False
        self._is_initialized = False
        self._stale_main_tables: set[str] = set()
        self._stale_link_tables: set[tuple[str, str]] = set()
        self._stale_fields: set[str] = set()
        self._stale_ids: dict[str, set[int]] = defaultdict(set)

    @property
    def is_loaded(self) -> bool:
        return self._is_loaded

    @property
    def is_initialized(self) -> bool:
        return self._is_initialized

    def _require_db(self, db: DatabaseAPI | None = None) -> DatabaseAPI:
        resolved = _ensure_db(self.db, db)
        self.db = resolved
        return resolved

    def read(self, db: DatabaseAPI | None = None) -> None:
        self._require_db(db)
        self.clear()
        self.read_tables(self.db)
        self.initialize_tables(self.db)
        self.read_fields(self.db)
        self.initialize_fields(self.db)
        self._is_loaded = True
        self._is_initialized = True

    def reload(self, db: DatabaseAPI | None = None) -> None:
        self.read(db=db)

    def reload_data(self, db: DatabaseAPI | None = None) -> None:
        db = self._require_db(db)
        if not self._main_tables or not self._field_objects:
            self.read(db=db)
            return
        self.initialize_tables(db)
        self.initialize_fields(db)
        self._stale_main_tables.clear()
        self._stale_link_tables.clear()
        self._stale_fields.clear()
        self._stale_ids.clear()
        self._is_loaded = True
        self._is_initialized = True

    def clear(self) -> None:
        self._main_tables = {}
        self._link_tables = {}
        self._fields = {}
        self._field_objects = {}
        self._schema = None
        self._is_loaded = False
        self._is_initialized = False
        self._stale_main_tables.clear()
        self._stale_link_tables.clear()
        self._stale_fields.clear()
        self._stale_ids.clear()

    def detach_db(self) -> Any | None:
        old_db = self.db
        self.db = None
        for table in self._main_tables.values():
            table.db = None
        for link_table in self._link_tables.values():
            link_table.db = None
        for field in self._field_objects.values():
            field._db = None
        return old_db

    def close(self) -> None:
        self.clear()
        self.detach_db()

    def read_tables(self, db: DatabaseAPI | None = None) -> None:
        db = self._require_db(db)
        schema = db.driver_wrapper.get_schema_spec(force_refresh=False)
        self._schema = schema
        self._main_tables = {
            table_name: self._main_table_type(spec, db)
            for table_name, spec in schema.tables.items()
            if spec.is_main_table and spec.id_column is not None
        }
        link_tables: dict[tuple[str, str], RustLinkTable] = {}
        for link_spec in schema.interlinks + schema.intralinks:
            src_table = self._main_tables.get(link_spec.primary_table)
            dst_table = self._main_tables.get(link_spec.secondary_table)
            if src_table is None or dst_table is None:
                continue
            forward = RustLinkTable(
                db=db,
                link_spec=link_spec,
                src_table=src_table,
                dst_table=dst_table,
                src_table_name=link_spec.primary_table,
                dst_table_name=link_spec.secondary_table,
                src_link_col=link_spec.primary_link_col,
                dst_link_col=link_spec.secondary_link_col,
            )
            link_tables[link_spec.primary_table, link_spec.secondary_table] = forward
            if link_spec.primary_table != link_spec.secondary_table:
                reverse = RustLinkTable(
                    db=db,
                    link_spec=link_spec,
                    src_table=dst_table,
                    dst_table=src_table,
                    src_table_name=link_spec.secondary_table,
                    dst_table_name=link_spec.primary_table,
                    src_link_col=link_spec.secondary_link_col,
                    dst_link_col=link_spec.primary_link_col,
                )
                link_tables[link_spec.secondary_table, link_spec.primary_table] = reverse
        self._link_tables = link_tables

    def initialize_tables(self, db: DatabaseAPI | None = None) -> None:
        db = self._require_db(db)
        for table in self._main_tables.values():
            table.read(db)
        for link_table in self._link_tables.values():
            link_table.read(db)

    def read_fields(self, db: DatabaseAPI | None = None) -> None:
        db = self._require_db(db)
        field_objects: dict[str, FieldBasicInterfaceAPI[Any]] = {}
        raw_name_counts: dict[str, int] = defaultdict(int)
        field: FieldBasicInterfaceAPI[Any]
        for table_name, table in self._main_tables.items():
            for column in table.column_headings:
                field = RustSameTableField(self, table_name, column, db)
                field_objects[field.field_key] = field
                raw_name_counts[column] += 1
        for (src_table_name, dst_table_name), link_table in sorted(self._link_tables.items()):
            dst_table = self._main_tables[dst_table_name]
            dst_columns = [
                column for column in dst_table.column_headings if column != dst_table.id_column
            ]
            for column in dst_columns:
                if link_table.table_type == TableTypes.ONE_ONE:
                    field = RustTwoTableOneOneField(
                        self,
                        src_table_name,
                        self._main_tables[src_table_name].id_column,
                        dst_table_name,
                        column,
                        db,
                    )
                elif link_table.table_type == TableTypes.ONE_MANY:
                    field = RustOneManyField(
                        self,
                        src_table_name,
                        self._main_tables[src_table_name].id_column,
                        dst_table_name,
                        column,
                        db,
                    )
                elif link_table.table_type == TableTypes.MANY_ONE:
                    field = RustManyOneField(
                        self,
                        src_table_name,
                        self._main_tables[src_table_name].id_column,
                        dst_table_name,
                        column,
                        db,
                    )
                else:
                    field = RustManyManyField(
                        self,
                        src_table_name,
                        self._main_tables[src_table_name].id_column,
                        dst_table_name,
                        column,
                        db,
                    )
                field_objects[field.field_key] = field
        fields: dict[str, FieldBasicInterfaceAPI[Any]] = dict(field_objects)
        for field in field_objects.values():
            column_name = getattr(field, "column_name", None)
            if (
                isinstance(field, RustSameTableField)
                and column_name is not None
                and (raw_name_counts.get(column_name, 0) == 1)
            ):
                fields[str(column_name)] = field
        self._field_objects = field_objects
        self._fields = fields

    def initialize_fields(self, db: DatabaseAPI | None = None) -> None:
        db = self._require_db(db)
        for field in self._field_objects.values():
            field.read(db)

    def _resolve_field_name(self, name: FieldKey | FieldBasicInterfaceAPI[Any]) -> str:
        if hasattr(name, "field_key"):
            return str(name.field_key)
        requested = str(name)
        if requested in self._fields:
            return requested
        if "." not in requested:
            matches = [
                field.field_key
                for field in self._field_objects.values()
                if getattr(field, "column_name", None) == requested
            ]
            if len(matches) == 1:
                return matches[0]
        raise KeyError(requested)

    def _field_owner_table(self, field: FieldBasicInterfaceAPI[Any]) -> str | None:
        owner = getattr(field, "table_name", None)
        if owner is not None:
            return str(owner)
        owner = getattr(field, "src_table_name", None)
        if owner is not None:
            return str(owner)
        return None

    def _field_tables(self, field: FieldBasicInterfaceAPI[Any]) -> set[str]:
        tables: set[str] = set()
        for attr_name in ("table_name", "src_table_name", "dst_table_name"):
            table_name = getattr(field, attr_name, None)
            if table_name:
                tables.add(str(table_name))
        return tables

    def _field_link_key(self, field: FieldBasicInterfaceAPI[Any]) -> tuple[str, str] | None:
        src_table_name = getattr(field, "src_table_name", None)
        dst_table_name = getattr(field, "dst_table_name", None)
        if src_table_name is None or dst_table_name is None:
            return None
        return (str(src_table_name), str(dst_table_name))

    def _ensure_main_table_fresh(self, table_name: str) -> None:
        if table_name in self._stale_main_tables:
            self.reload_main_table(table_name)
        elif self._stale_ids.get(table_name):
            self.reload_ids(table_name, self._stale_ids[table_name])

    def _ensure_link_table_fresh(self, key: tuple[str, str]) -> None:
        if key in self._stale_link_tables:
            self.reload_link_table(*key)

    def _ensure_field_fresh(self, field_name: str) -> None:
        field = self._fields[field_name]
        for table_name in sorted(self._field_tables(field)):
            self._ensure_main_table_fresh(table_name)
        link_key = self._field_link_key(field)
        if link_key is not None and link_key in self._stale_link_tables:
            self.reload_link_table(*link_key)
        if field_name in self._stale_fields:
            self.reload_field(field_name)

    def has_main_table(self, name: str) -> bool:
        return str(name) in self._main_tables

    def get_main_table(self, name: str | StorageCacheSingleTableAPI) -> RustMainTableCache:
        table_name = name.table if isinstance(name, StorageCacheSingleTableAPI) else str(name)
        self._ensure_main_table_fresh(table_name)
        return self._main_tables[table_name]

    def iter_main_tables(self) -> Iterable[RustMainTableCache]:
        for table_name in sorted(self._main_tables):
            yield self.get_main_table(table_name)

    def get_table(self, name: str) -> StorageCacheBaseTableAPI:
        if name in self._main_tables:
            return self.get_main_table(name)
        for key, table in self._link_tables.items():
            if table.table == name:
                self._ensure_link_table_fresh(key)
                return table
        raise KeyError(name)

    def iter_tables(self) -> Iterable[StorageCacheBaseTableAPI]:
        yielded: set[int] = set()
        for table in self.iter_main_tables():
            yielded.add(id(table))
            yield table
        for key in sorted(self._link_tables):
            link_table = self.get_link_table(*key)
            if id(link_table) in yielded:
                continue
            yielded.add(id(link_table))
            yield link_table

    def has_link_table(
        self,
        src_table: str | StorageCacheSingleTableAPI,
        dst_table: str | StorageCacheSingleTableAPI,
        table_type: TableTypes | None = None,
    ) -> bool:
        src_name = self.get_main_table(src_table).table
        dst_name = self.get_main_table(dst_table).table
        table = self._link_tables.get((src_name, dst_name))
        if table is None:
            return False
        self._ensure_link_table_fresh((src_name, dst_name))
        return table_type is None or table.table_type == table_type

    def get_link_table(
        self,
        src_table: str | StorageCacheSingleTableAPI,
        dst_table: str | StorageCacheSingleTableAPI,
        table_type: TableTypes | None = None,
    ) -> RustLinkTable:
        src_name = self.get_main_table(src_table).table
        dst_name = self.get_main_table(dst_table).table
        key = (src_name, dst_name)
        self._ensure_link_table_fresh(key)
        table = self._link_tables[key]
        if table_type is not None and table.table_type != table_type:
            raise KeyError(
                f"Link table {src_name!r}->{dst_name!r} is {table.table_type}, not {table_type}"
            )
        return table

    def get_one_one_link_table(
        self,
        src_table: str | StorageCacheSingleTableAPI,
        dst_table: str | StorageCacheSingleTableAPI,
    ) -> StorageCacheOneToOneLinkTable[Any]:
        return self.get_link_table(src_table, dst_table, table_type=TableTypes.ONE_ONE)

    def get_one_many_link_table(
        self,
        src_table: str | StorageCacheSingleTableAPI,
        dst_table: str | StorageCacheSingleTableAPI,
    ) -> StorageCacheOneToManyLinkTable:
        return self.get_link_table(src_table, dst_table, table_type=TableTypes.ONE_MANY)

    def get_many_one_link_table(
        self,
        src_table: str | StorageCacheSingleTableAPI,
        dst_table: str | StorageCacheSingleTableAPI,
    ) -> StorageCacheManyToOneLinkTable:
        return self.get_link_table(src_table, dst_table, table_type=TableTypes.MANY_ONE)

    def get_many_many_link_table(
        self,
        src_table: str | StorageCacheSingleTableAPI,
        dst_table: str | StorageCacheSingleTableAPI,
    ) -> StorageCacheManyToManyLinkTable:
        return self.get_link_table(src_table, dst_table, table_type=TableTypes.MANY_MANY)

    def iter_link_tables(self) -> Iterable[RustLinkTable]:
        for key in sorted(self._link_tables):
            yield self.get_link_table(*key)

    def has_field(self, name: FieldKey) -> bool:
        try:
            self._resolve_field_name(name)
        except KeyError:
            return False
        return True

    def get_field(
        self, name: FieldKey | FieldBasicInterfaceAPI[Any]
    ) -> FieldBasicInterfaceAPI[Any]:
        field_name = self._resolve_field_name(name)
        self._ensure_field_fresh(field_name)
        return self._fields[field_name]

    def iter_fields(self) -> Iterable[FieldBasicInterfaceAPI[Any]]:
        for field_name in sorted(self._field_objects):
            yield self.get_field(field_name)

    def get_fields_for_table(
        self, table: str | StorageCacheSingleTableAPI
    ) -> Sequence[FieldBasicInterfaceAPI[Any]]:
        table_name = self.get_main_table(table).table
        return tuple(
            field for field in self.iter_fields() if self._field_owner_table(field) == table_name
        )

    def reload_main_table(
        self, name: str | StorageCacheSingleTableAPI, db: DatabaseAPI | None = None
    ) -> None:
        table_name = name.table if isinstance(name, StorageCacheSingleTableAPI) else str(name)
        table = self._main_tables[table_name]
        table.reload(self._require_db(db))
        self._stale_main_tables.discard(table.table)
        self._stale_ids.pop(table.table, None)
        for field in self._field_objects.values():
            if table.table in self._field_tables(field):
                field.read(self._require_db())
                self._stale_fields.discard(field.field_key)

    def reload_ids(
        self,
        table: str | StorageCacheSingleTableAPI,
        ids: Iterable[int],
        db: DatabaseAPI | None = None,
    ) -> None:
        table_name = table.table if isinstance(table, StorageCacheSingleTableAPI) else str(table)
        if table_name in self._stale_main_tables:
            self.reload_main_table(table_name, db=db)
            return
        table_cache = self._main_tables[table_name]
        changed_ids = {int(row_id) for row_id in ids}
        if not changed_ids:
            return
        self._require_db(db)
        table_cache._refresh_ids(changed_ids)
        for field in self._field_objects.values():
            if table_name not in self._field_tables(field):
                continue
            refresh_from_table = getattr(field, "refresh_from_table", None)
            if callable(refresh_from_table) and self._field_owner_table(field) == table_name:
                refresh_from_table(changed_ids)
                continue
            refresh_table_ids = getattr(field, "refresh_table_ids", None)
            if callable(refresh_table_ids):
                refresh_table_ids(table_name, changed_ids)
        stale_ids = self._stale_ids.get(table_name)
        if stale_ids is not None:
            stale_ids.difference_update(changed_ids)
            if not stale_ids:
                self._stale_ids.pop(table_name, None)

    def reload_link_table(
        self,
        src_table: str | StorageCacheSingleTableAPI,
        dst_table: str | StorageCacheSingleTableAPI,
        db: DatabaseAPI | None = None,
        table_type: TableTypes | None = None,
    ) -> None:
        src_name = (
            src_table.table if isinstance(src_table, StorageCacheSingleTableAPI) else str(src_table)
        )
        dst_name = (
            dst_table.table if isinstance(dst_table, StorageCacheSingleTableAPI) else str(dst_table)
        )
        table = self._link_tables[src_name, dst_name]
        if table_type is not None and table.table_type != table_type:
            raise KeyError(
                f"Link table {src_name!r}->{dst_name!r} is {table.table_type}, not {table_type}"
            )
        table.reload(self._require_db(db))
        key = (table.primary_table, table.secondary_table)
        self._stale_link_tables.discard(key)
        for field in self._field_objects.values():
            if self._field_link_key(field) == key:
                field.read(self._require_db())
                self._stale_fields.discard(field.field_key)

    def reload_link_rows(
        self, link_table: str, row_ids: Iterable[int], db: DatabaseAPI | None = None
    ) -> None:
        changed = {int(row_id) for row_id in row_ids}
        if not changed:
            return
        root_db = self._require_db(db)
        for key, view in list(self._link_tables.items()):
            if view.table != link_table:
                continue
            affected = None if key in self._stale_link_tables else view.refresh_rows(changed)
            if affected is None:
                self.reload_link_table(*key)
                continue
            sources = affected[0]
            for field in self._field_objects.values():
                if self._field_link_key(field) != key:
                    continue
                refresh_table_ids = getattr(field, "refresh_table_ids", None)
                if field.field_key in self._stale_fields or not callable(refresh_table_ids):
                    field.read(root_db)
                    self._stale_fields.discard(field.field_key)
                elif sources:
                    refresh_table_ids(key[0], sources)

    def reload_field(
        self, name: FieldKey | FieldBasicInterfaceAPI[Any], db: DatabaseAPI | None = None
    ) -> None:
        field_name = self._resolve_field_name(name)
        field = self._field_objects[field_name]
        field.read(self._require_db(db))
        self._stale_fields.discard(field.field_key)

    def invalidate_table(self, table: str | StorageCacheSingleTableAPI) -> None:
        table_name = table.table if isinstance(table, StorageCacheSingleTableAPI) else str(table)
        if table_name not in self._main_tables:
            raise KeyError(table_name)
        self._stale_main_tables.add(table_name)

    def invalidate_link_table(
        self,
        src_table: str | StorageCacheSingleTableAPI,
        dst_table: str | StorageCacheSingleTableAPI,
        table_type: TableTypes | None = None,
    ) -> None:
        src_name = (
            src_table.table if isinstance(src_table, StorageCacheSingleTableAPI) else str(src_table)
        )
        dst_name = (
            dst_table.table if isinstance(dst_table, StorageCacheSingleTableAPI) else str(dst_table)
        )
        key = (src_name, dst_name)
        table = self._link_tables[key]
        if table_type is not None and table.table_type != table_type:
            raise KeyError(
                f"Link table {src_name!r}->{dst_name!r} is {table.table_type}, not {table_type}"
            )
        self._stale_link_tables.add(key)

    def invalidate_field(self, name: FieldKey | FieldBasicInterfaceAPI[Any]) -> None:
        field_name = self._resolve_field_name(name)
        self._stale_fields.add(field_name)

    def invalidate_ids(self, table: str | StorageCacheSingleTableAPI, ids: Iterable[int]) -> None:
        table_name = table.table if isinstance(table, StorageCacheSingleTableAPI) else str(table)
        if table_name not in self._main_tables:
            raise KeyError(table_name)
        self._stale_ids[table_name].update(int(row_id) for row_id in ids)

    @property
    def main_tables(self) -> dict[str, RustMainTableCache]:
        return self._main_tables

    @property
    def link_tables(self) -> dict[tuple[str, str], RustLinkTable]:
        return self._link_tables

    @property
    def fields(self) -> dict[str, FieldBasicInterfaceAPI[Any]]:
        return self._fields


__all__ = ["RustStorageCache"]
