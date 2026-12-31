"""Regression coverage for the admin alerts API."""

from datetime import datetime, timezone
from unittest.mock import patch


def test_alerts_api_serializes_created_at_as_iso(auth_client):
    from services.alerts import Alert

    alert = Alert(
        code="TEST_ALERT",
        severity="warning",
        title="Test alert",
        message="Test message",
        source="test",
        created_at=datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc),
    )

    with (
        patch("routes.admin.api.alerts.get_active_alerts", return_value=[alert]),
        patch("routes.admin.api.alerts.dispatch_alerts"),
    ):
        response = auth_client.get("/api/v1/alerts")

    assert response.status_code == 200
    payload = response.get_json()["data"]
    assert payload["alerts"] == [alert.to_dict()]
    assert payload["alerts"][0]["created_at"] == "2026-12-31T12:00:00+00:00"
    assert payload["by_severity"]["warning"][0]["created_at"] == payload["alerts"][0]["created_at"]
