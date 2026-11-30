"""Optional PyO3 native Rust acceleration module loader with clean fallback."""

from __future__ import annotations

import os
import threading
from types import ModuleType
from typing import Any

_LOAD_LOCK = threading.Lock()
_LOADED = False
_NATIVE_MOD: ModuleType | None = None


def is_native_disabled() -> bool:
    """Return True when the user/test suite explicitly forces pure-Python fallback."""
    return os.environ.get("XAKUMEDIA_DISABLE_NATIVE", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def get_native_module() -> ModuleType | None:
    """Return the compiled ``xakumedia._xaku_native`` extension or ``None`` if unavailable."""
    if is_native_disabled():
        return None
    global _LOADED, _NATIVE_MOD
    if _LOADED:
        return _NATIVE_MOD
    with _LOAD_LOCK:
        if _LOADED:
            return _NATIVE_MOD
        try:
            from . import _xaku_native  # type: ignore[attr-defined]

            _NATIVE_MOD = _xaku_native
        except ImportError:
            _NATIVE_MOD = None
        _LOADED = True
        return _NATIVE_MOD


def is_native_available() -> bool:
    """Return True if the compiled Rust PyO3 extension is active."""
    return get_native_module() is not None


def reset_native_cache() -> None:
    """Clear the cached module lookup (intended for tests)."""
    global _LOADED, _NATIVE_MOD
    with _LOAD_LOCK:
        _LOADED = False
        _NATIVE_MOD = None


def native_version() -> str | None:
    """Return the native extension version string, or ``None`` when unavailable."""
    mod: Any = get_native_module()
    if mod is None:
        return None
    try:
        return str(mod.version())
    except Exception:
        return None
