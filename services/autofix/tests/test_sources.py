"""Tests for the source adapter registry and normalized parsing."""

import json
from pathlib import Path

import pytest

import sources
from sources.base import NormalizedIssue
from sources.datadog.adapter import DatadogAdapter
from sources.sentry.adapter import SentryAdapter

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def sentry_payload() -> dict:
    return json.loads((FIXTURES / "sentry_webhook_payload.json").read_text())


@pytest.fixture
def datadog_payload() -> dict:
    return json.loads((FIXTURES / "datadog_webhook_payload.json").read_text())


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


class TestRegistry:
    def test_bundled_adapters_registered(self) -> None:
        names = sources.all_sources()
        assert "sentry" in names
        assert "datadog" in names

    def test_get_returns_instance(self) -> None:
        inst = sources.get("sentry")
        assert isinstance(inst, SentryAdapter)

    def test_get_unknown_returns_none(self) -> None:
        assert sources.get("rollbar") is None

    def test_detect_sentry(self, sentry_payload: dict) -> None:
        detected = sources.detect(sentry_payload)
        assert isinstance(detected, SentryAdapter)

    def test_detect_datadog(self, datadog_payload: dict) -> None:
        detected = sources.detect(datadog_payload)
        assert isinstance(detected, DatadogAdapter)

    def test_detect_unknown_shape(self) -> None:
        assert sources.detect({"foo": "bar"}) is None


# ---------------------------------------------------------------------------
# Sentry parse → NormalizedIssue
# ---------------------------------------------------------------------------


class TestSentryParse:
    def test_produces_normalized_issue(self, sentry_payload: dict) -> None:
        issue = SentryAdapter().parse(sentry_payload)
        assert isinstance(issue, NormalizedIssue)
        assert issue.source == "sentry"
        assert issue.external_id  # non-empty
        assert issue.title  # non-empty

    def test_to_state_dict_has_legacy_aliases(self, sentry_payload: dict) -> None:
        """Downstream tool code reads old field names; aliases must be preserved."""
        state = SentryAdapter().parse(sentry_payload).to_state_dict()
        # new names
        assert "external_id" in state
        assert "permalink" in state
        assert "severity" in state
        # legacy aliases (for unchanged tool code)
        assert state["issue_id"] == state["external_id"]
        assert state["url"] == state["permalink"]
        assert state["level"] == state["severity"]


# ---------------------------------------------------------------------------
# Datadog parse → NormalizedIssue
# ---------------------------------------------------------------------------


class TestDatadogParse:
    def test_produces_normalized_issue(self, datadog_payload: dict) -> None:
        issue = DatadogAdapter().parse(datadog_payload)
        assert isinstance(issue, NormalizedIssue)
        assert issue.source == "datadog"
        assert issue.external_id == "7421980123"
        assert issue.error_type == "TypeError"
        assert issue.filename == "src/services/checkout.ts"
        assert issue.line_number == 42
        assert issue.error_function == "charge"
        assert issue.severity == "fatal"  # P1 → fatal per mapping
        assert issue.platform == "node"   # from runtime:node tag

    def test_p3_maps_to_warning(self, datadog_payload: dict) -> None:
        datadog_payload["priority"] = "P3"
        issue = DatadogAdapter().parse(datadog_payload)
        assert issue.severity == "warning"

    def test_raw_context_carries_datadog_extras(self, datadog_payload: dict) -> None:
        issue = DatadogAdapter().parse(datadog_payload)
        assert issue.raw_context["priority"] == "P1"
        assert "env:prod" in issue.raw_context["tags"]


# ---------------------------------------------------------------------------
# DatadogAdapter.should_process
# ---------------------------------------------------------------------------


class TestDatadogShouldProcess:
    def _run(self, payload: dict) -> tuple[bool, str]:
        return DatadogAdapter().should_process(payload)

    def test_triggered_p1(self, datadog_payload: dict) -> None:
        ok, _ = self._run(datadog_payload)
        assert ok is True

    def test_re_triggered_p2(self, datadog_payload: dict) -> None:
        datadog_payload["alert_transition"] = "Re-Triggered"
        datadog_payload["priority"] = "P2"
        ok, _ = self._run(datadog_payload)
        assert ok is True

    def test_recovered_ignored(self, datadog_payload: dict) -> None:
        datadog_payload["alert_transition"] = "Recovered"
        ok, reason = self._run(datadog_payload)
        assert ok is False
        assert "alert_transition" in reason

    def test_low_priority_ignored(self, datadog_payload: dict) -> None:
        datadog_payload["priority"] = "P5"
        ok, reason = self._run(datadog_payload)
        assert ok is False
        assert "priority" in reason

    def test_no_identity_ignored(self) -> None:
        ok, reason = self._run({"priority": "P1", "alert_transition": "Triggered"})
        assert ok is False


# ---------------------------------------------------------------------------
# DatadogAdapter.verify
# ---------------------------------------------------------------------------


class TestDatadogVerify:
    def test_no_secret_passes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("DATADOG_WEBHOOK_SECRET", raising=False)
        assert DatadogAdapter().verify(b"body", {}) is True

    def test_matching_secret_passes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("DATADOG_WEBHOOK_SECRET", "s3cret")
        assert (
            DatadogAdapter().verify(b"body", {"x-autofix-secret": "s3cret"}) is True
        )

    def test_mismatched_secret_fails(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("DATADOG_WEBHOOK_SECRET", "s3cret")
        assert DatadogAdapter().verify(b"body", {"x-autofix-secret": "nope"}) is False

    def test_missing_secret_fails(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("DATADOG_WEBHOOK_SECRET", "s3cret")
        assert DatadogAdapter().verify(b"body", {}) is False
