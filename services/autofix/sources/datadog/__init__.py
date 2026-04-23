"""Datadog source adapter package — registers DatadogAdapter on import."""

from ..registry import register
from .adapter import DatadogAdapter

register(DatadogAdapter)

__all__ = ["DatadogAdapter"]
