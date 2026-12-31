"""Regression coverage for admin newsletter dry-run responses."""

from unittest.mock import MagicMock, patch


def test_dry_run_response_describes_preview_without_promising_delivery(auth_client):
    result = MagicMock()
    result.id = "dry-run-task-1"
    with patch(
        "tasks.newsletter.generate_daily_newsletters.apply_async",
        return_value=result,
    ) as mock_apply:
        response = auth_client.post(
            "/admin/newsletters/dry-run",
            data={"test_email": "operator@example.com"},
        )

    assert response.status_code == 202
    message = response.get_json()["message"]
    assert "operator@example.com" in message
    assert "preview" in message.lower()
    assert "will send" not in message.lower()
    mock_apply.assert_called_once()
