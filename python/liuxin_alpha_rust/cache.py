"""Explicit registration of the Rust snapshot storage plugin."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ._adapter.storage_cache import RustStorageCache as StorageCache


def register() -> None:
    """Register ``rust_backed`` (alias ``rust``); repeated calls are harmless."""
    try:
        from LiuXin_alpha.caches.cache_plugins.registry import register_cache_plugin
    except ModuleNotFoundError as exc:
        if exc.name and exc.name.startswith(("LiuXin_alpha", "LiuXin_alpha_plugins")):
            raise ImportError(
                "Install a compatible LiuXin-alpha and LiuXin-alpha-plugins before "
                "registering the cache plugin; see README.md for checkout setup."
            ) from exc
        raise

    register_cache_plugin(
        "rust_backed", cache_module=__name__, cache_attr="StorageCache", aliases=("rust",)
    )


def __getattr__(name: str):
    if name != "StorageCache":
        raise AttributeError(name)
    try:
        from ._adapter.storage_cache import RustStorageCache
    except ModuleNotFoundError as exc:
        if exc.name == "liuxin_alpha_rust._native":
            raise ImportError(
                "The Rust extension is missing. Install a matching wheel or run "
                "`maturin develop --release` with CPython 3.14."
            ) from exc
        if exc.name and exc.name.startswith(("LiuXin_alpha", "LiuXin_alpha_plugins")):
            raise ImportError(
                "The cache plugin requires a compatible LiuXin-alpha installation. "
                "See README.md for the tested host revision and local setup."
            ) from exc
        raise
    return RustStorageCache


__all__ = ["StorageCache", "register"]
