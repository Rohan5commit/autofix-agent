"""End-to-end tests for the generic /webhooks/{source} endpoint."""

import hashlib
import hmac
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from server.main import app
from sources.sentry.adapter import SentryAdapter

FIXTURES = Path(__file__).parent / "fixtures"

client = TestClient(app)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def error_event_payload() -> dict:
    """Load the Sentry event alert webhook fixture."""
    return json.loads((FIXTURES / "sentry_webhook_payload.json").read_text())


@pytest.fixture
def warning_event_payload(error_event_payload: dict) -> dict:
    """Return a copy of the fixture with level set to 'warning'."""
    payload = json.loads(json.dumps(error_event_payload))
    payload["data"]["event"]["level"] = "warning"
    return payload


@pytest.fixture
def non_event_payload() -> dict:
    """Webhook payload for a created action but with no event data."""
    return {"action": "created", "data": {"event": None}, "installation": {}}


@pytest.fixture
def datadog_payload() -> dict:
    """Load the Datadog webhook fixture."""
    return json.loads((FIXTURES / "datadog_webhook_payload.json").read_text())


# ---------------------------------------------------------------------------
# SentryAdapter.should_process
# ---------------------------------------------------------------------------


class TestSentryShouldProcess:
    def _run(self, payload: dict) -> tuple[bool, str]:
        return SentryAdapter().should_process(payload)

    def test_error_level_created(self, error_event_payload: dict) -> None:
        ok, _ = self._run(error_event_payload)
        assert ok is True

    def test_fatal_level_created(self, error_event_payload: dict) -> None:
        error_event_payload["data"]["event"]["level"] = "fatal"
        ok, _ = self._run(error_event_payload)
        assert ok is True

    def test_warning_level_ignored(self, warning_event_payload: dict) -> None:
        ok, reason = self._run(warning_event_payload)
        assert ok is False
        assert "level" in reason

    def test_non_created_action_ignored(self, error_event_payload: dict) -> None:
        error_event_payload["action"] = "resolved"
        ok, reason = self._run(error_event_payload)
        assert ok is False
        assert "action" in reason

    def test_no_event_data_ignored(self, non_event_payload: dict) -> None:
        ok, reason = self._run(non_event_payload)
        assert ok is False
        assert "event" in reason


# ---------------------------------------------------------------------------
# SentryAdapter.verify
# ---------------------------------------------------------------------------


class TestSentryVerify:
    def test_no_secret_configured_passes(self) -> None:
        os.environ.pop("SENTRY_CLIENT_SECRET", None)
        assert SentryAdapter().verify(b"body", {}) is True

    def test_valid_signature(self) -> None:
        secret = "test-secret"
        body = b'{"test": "data"}'
        sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        with patch.dict("os.environ", {"SENTRY_CLIENT_SECRET": secret}):
            assert SentryAdapter().verify(body, {"sentry-hook-signature": sig}) is True

    def test_invalid_signature(self) -> None:
        with patch.dict("os.environ", {"SENTRY_CLIENT_SECRET": "test-secret"}):
            assert (
                SentryAdapter().verify(b"body", {"sentry-hook-signature": "badsig"})
                is False
            )

    def test_missing_signature_with_secret(self) -> None:
        with patch.dict("os.environ", {"SENTRY_CLIENT_SECRET": "test-secret"}):
            assert SentryAdapter().verify(b"body", {}) is False

    def test_case_insensitive_header(self) -> None:
        secret = "test-secret"
        body = b"body"
        sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        with patch.dict("os.environ", {"SENTRY_CLIENT_SECRET": secret}):
            assert (
                SentryAdapter().verify(body, {"Sentry-Hook-Signature": sig}) is True
            )


# ---------------------------------------------------------------------------
# Endpoint integration — Sentry
# ---------------------------------------------------------------------------


class TestSentryEndpoint:
    def test_error_event_returns_202(self, error_event_payload: dict) -> None:
        with patch("server.main.run_pipeline", new_callable=AsyncMock):
            resp = client.post("/webhooks/sentry", json=error_event_payload)
        assert resp.status_code == 202

    def test_invalid_json_returns_400(self) -> None:
        resp = client.post(
            "/webhooks/sentry",
            content=b"not valid json",
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 400

    def test_warning_event_returns_200_ignored(
        self, warning_event_payload: dict
    ) -> None:
        resp = client.post("/webhooks/sentry", json=warning_event_payload)
        assert resp.status_code == 200
        assert resp.json()["status"] == "ignored"

    def test_unknown_source_returns_404(self, error_event_payload: dict) -> None:
        resp = client.post("/webhooks/rollbar", json=error_event_payload)
        assert resp.status_code == 404
        body = resp.json()
        assert body["status"] == "unknown_source"
        assert "sentry" in body["registered"]
        assert "datadog" in body["registered"]


# ---------------------------------------------------------------------------
# Endpoint integration — Datadog
# ---------------------------------------------------------------------------


class TestDatadogEndpoint:
    def test_triggered_p1_returns_202(self, datadog_payload: dict) -> None:
        os.environ.pop("DATADOG_WEBHOOK_SECRET", None)
        with patch("server.main.run_pipeline", new_callable=AsyncMock):
            resp = client.post("/webhooks/datadog", json=datadog_payload)
        assert resp.status_code == 202

    def test_low_priority_ignored(self, datadog_payload: dict) -> None:
        datadog_payload["priority"] = "P4"
        resp = client.post("/webhooks/datadog", json=datadog_payload)
        assert resp.status_code == 200
        assert resp.json()["status"] == "ignored"

    def test_recovered_ignored(self, datadog_payload: dict) -> None:
        datadog_payload["alert_transition"] = "Recovered"
        resp = client.post("/webhooks/datadog", json=datadog_payload)
        assert resp.status_code == 200
        assert resp.json()["status"] == "ignored"

    def test_secret_mismatch_returns_401(self, datadog_payload: dict) -> None:
        with patch.dict("os.environ", {"DATADOG_WEBHOOK_SECRET": "right"}):
            resp = client.post(
                "/webhooks/datadog",
                json=datadog_payload,
                headers={"X-Autofix-Secret": "wrong"},
            )
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------


class TestHealth:
    def test_health_endpoint(self) -> None:
        resp = client.get("/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert "sentry" in body["sources"]
        assert "datadog" in body["sources"]
