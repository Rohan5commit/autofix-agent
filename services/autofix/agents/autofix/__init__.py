"""Sentry Autofix — ADK agent package that exposes root_agent for the FastAPI server."""

from .agent import root_agent

__all__ = ["root_agent"]
