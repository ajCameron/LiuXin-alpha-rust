from ._adapter.storage_cache import RustStorageCache as StorageCache

__all__ = ["StorageCache", "register"]

def register() -> None: ...
