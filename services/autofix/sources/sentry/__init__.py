"""Sentry source adapter package — registers SentryAdapter on import."""

from ..registry import register
from .adapter import SentryAdapter

register(SentryAdapter)

__all__ = ["SentryAdapter"]
