"""Source adapter system.

Importing this package also triggers registration of the bundled adapters
(Sentry, Datadog) so they are immediately available via ``sources.get(name)``.
"""

from .base import NormalizedIssue, SourceAdapter
from .registry import all_sources, detect, get, register

# Trigger registration of bundled adapters. Order does not matter — each
# package registers its own adapter on import.
from . import sentry  # noqa: F401
from . import datadog  # noqa: F401

__all__ = [
    "NormalizedIssue",
    "SourceAdapter",
    "all_sources",
    "detect",
    "get",
    "register",
]
