"""Regression tests for non-object JSON request bodies."""

import pytest


def test_request_json_object_accepts_only_objects(app):
    from routes import request_json_object

    with app.test_request_context("/", method="POST", json=[1, 2]):
        assert request_json_object() is None
    with app.test_request_context("/", method="POST", json={"name": "ok"}):
        assert request_json_object() == {"name": "ok"}


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/api/v1/webhooks"),
        ("post", "/api/v1/sources"),
        ("post", "/api/v1/articles/bulk"),
    ],
)
def test_json_admin_endpoints_reject_array_bodies(auth_client, method, path):
    response = getattr(auth_client, method)(path, json=[1, 2])

    assert response.status_code == 400


def test_article_update_rejects_array_body(auth_client, app, create_article):
    with app.app_context():
        from extensions import db

        article_id = create_article().id
        db.session.commit()

    response = auth_client.put(f"/api/v1/articles/{article_id}", json=[])

    assert response.status_code == 400


def test_replay_rejects_array_body(auth_client, app, create_article):
    with app.app_context():
        from extensions import db

        article_id = create_article().id
        db.session.commit()

    response = auth_client.post(
        f"/api/v1/articles/{article_id}/pipeline/replay", json=[]
    )

    assert response.status_code == 400


def test_agent_access_array_body_is_handled_without_server_error(auth_client):
    response = auth_client.put("/api/v1/agent-access", json=[])

    assert response.status_code == 200


def test_newsletter_delivery_array_body_returns_validation_error(auth_client):
    response = auth_client.put("/api/v1/newsletter-delivery", json=[])

    assert response.status_code == 400


def test_api_token_array_body_is_handled_without_server_error(auth_client):
    response = auth_client.post("/api-tokens", json=[])

    assert response.status_code == 201
