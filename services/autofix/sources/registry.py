"""In-process registry of source adapters.

Adapters self-register at import time. The bundled Sentry + Datadog adapters
are imported from ``sources/__init__.py`` so they are always available.

Third-party adapters: import your package before serving requests — either in
``sources/__init__.py`` or via a ``SOURCES`` env var loaded at startup (future).
"""

from __future__ import annotations

from .base import SourceAdapter

_REGISTRY: dict[str, type[SourceAdapter]] = {}


def register(cls: type[SourceAdapter]) -> type[SourceAdapter]:
    """Register an adapter class under its ``name`` attribute.

    Usable as a decorator::

        @register
        class SentryAdapter: ...
    """
    name = getattr(cls, "name", None)
    if not name or not isinstance(name, str):
        raise ValueError(f"{cls.__name__} must declare a class-level `name: str`")
    if name in _REGISTRY and _REGISTRY[name] is not cls:
        raise ValueError(
            f"Source '{name}' already registered to {_REGISTRY[name].__name__}"
        )
    _REGISTRY[name] = cls
    return cls


def get(name: str) -> SourceAdapter | None:
    """Return an instance of the adapter registered under ``name``, or None."""
    cls = _REGISTRY.get(name)
    return cls() if cls else None


def all_sources() -> list[str]:
    """Sorted list of registered source names — useful for health checks."""
    return sorted(_REGISTRY)


def detect(payload: dict) -> SourceAdapter | None:
    """Best-effort detection for the ADK-web "paste-json" flow.

    Tries each registered adapter's ``detect`` method; returns the first match.
    """
    for cls in _REGISTRY.values():
        inst = cls()
        try:
            if inst.detect(payload):
                return inst
        except Exception:  # noqa: BLE001 — detection must never crash routing
            continue
    return None
