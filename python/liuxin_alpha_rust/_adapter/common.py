# SPDX-License-Identifier: GPL-3.0-only
# Adapted from LiuXin-alpha; see NOTICE.
from __future__ import annotations

from typing import Any

from LiuXin_alpha.databases.api import DatabaseAPI
from LiuXin_alpha_plugins.api.database.schema import StorageTableSpec


def _column_type_map(spec: StorageTableSpec) -> dict[str, str]:
    return {col.name: col.declared_type or col.affinity or "UNKNOWN" for col in spec.columns}


def _default_value_column(spec: StorageTableSpec) -> str | None:
    skip = {spec.id_column, spec.parent_column, spec.datestamp_column, spec.scratch_column}
    for col in spec.columns:
        if col.name not in skip:
            return col.name
    return spec.id_column


def _sort_key(value: Any) -> tuple[int, str]:
    if value is None:
        return (1, "")
    return (0, str(value))


def _ensure_db(current_db: DatabaseAPI | None, passed_db: DatabaseAPI | None = None) -> DatabaseAPI:
    db = passed_db if passed_db is not None else current_db
    if db is None:
        raise RuntimeError("Storage cache requires an attached database")
    return db


def _canonical_field_key(table_name: str, column_name: str) -> str:
    return f"{table_name}.{column_name}"


__all__ = [
    "_CachedLinkRecord",
    "_canonical_field_key",
    "_column_type_map",
    "_default_value_column",
    "_ensure_db",
    "_sort_key",
]
from liuxin_alpha_rust._native import LinkRecord as _CachedLinkRecord
