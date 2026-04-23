"""Pydantic models for Sentry webhook payloads."""

from pydantic import BaseModel, ConfigDict, Field


class SentryEventMetadata(BaseModel):
    """Metadata attached to a Sentry event (error type, message, originating file)."""

    type: str = ""
    value: str = ""
    filename: str = ""
    function: str = ""


class SentryEvent(BaseModel):
    """Core Sentry event fields present in a webhook payload."""

    model_config = ConfigDict(populate_by_name=True)

    event_id: str = ""
    issue_id: str | int = ""
    title: str = "Unknown error"
    culprit: str = ""
    level: str = "error"
    platform: str = ""
    datetime: str = ""
    location: str = ""
    url: str = ""
    web_url: str = ""
    issue_url: str = ""
    metadata: SentryEventMetadata = Field(default_factory=SentryEventMetadata)
    exception: dict = Field(default_factory=dict)


class SentryWebhookData(BaseModel):
    """Wrapper around the event object in a Sentry webhook payload."""

    event: SentryEvent | None = None
    triggered_rule: str = ""


class SentryWebhookPayload(BaseModel):
    """Top-level Sentry webhook payload structure."""

    action: str = ""
    data: SentryWebhookData = Field(default_factory=SentryWebhookData)
    installation: dict = Field(default_factory=dict)
    actor: dict = Field(default_factory=dict)
