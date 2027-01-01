# Webhooks Guide

## Overview

Webhooks notify external systems when events occur in the pipeline.

## Event Types

| Event | Trigger | Data |
|-------|---------|------|
| article.published | Article finalized | article_id, headline, category, impact_score |
| article.selected | Article selected | article_id, score, topics |
| article.failed | Article failed permanently | article_id, error |
| newsletter.sent | Newsletter delivered | newsletter_id, recipients |
| newsletter.failed | Newsletter send failed | newsletter_id, error |
| alert.critical | Critical alert detected | alert_count, critical_count, alerts |

## API Endpoints

### List Webhooks

**GET** `/admin/api/webhooks`

### Get Webhook

**GET** `/admin/api/webhooks/<id>`

### Create Webhook

**POST** `/admin/api/webhooks`

```json
{
  "name": "My Webhook",
  "url": "https://example.com/webhook",
  "events": ["article.published"]
}
```

The server generates the signing secret. Its plaintext value is returned once
in the create response (`data.webhook.secret`); subsequent list and get
responses expose only `secret_masked`.

### Update Webhook

**PUT** `/admin/api/webhooks/<id>`

```json
{
  "name": "Updated Name",
  "url": "https://example.com/new-webhook",
  "events": ["article.published", "article.selected"],
  "active": true,
  "regenerate_secret": false
}
```

Setting `regenerate_secret` to `true` replaces the signing secret and returns
the new plaintext once in `data.webhook.secret`.

### Delete Webhook

**DELETE** `/admin/api/webhooks/<id>`

### Test Webhook

**POST** `/admin/api/webhooks/<id>/test`

Sends a test payload to verify connectivity.

### Webhook Events

**GET** `/admin/api/webhooks/<id>/events`

Returns delivery history with status codes and responses.

## Encryption at Rest

Webhook secrets are encrypted using Fernet (AES-128-CBC) when stored.

- New secrets: prefixed with `v2:enc:`
- Legacy `enc:` (including double-prefixed `enc:v2:enc:`) and `v1:enc:` values: supported for decryption
- Legacy plaintext: supported for decryption
- Key: `WEBHOOK_SECRET_KEY` environment variable

## Payload Format

```json
{
  "event": "article.published",
  "timestamp": "2024-01-01T00:00:00Z",
  "data": {
    "article_id": 123,
    "headline": "Article Title",
    "category": "ai",
    "impact_score": 85
  }
}
```

## Idempotency

Each webhook delivery has an idempotency key to prevent duplicate processing.

## Trigger Integration

Webhooks are triggered from `services/webhooks.py:trigger_event()`:

```python
from services.webhooks import trigger_event

trigger_event("article.published", {
    "article_id": article.id,
    "headline": headline,
    "category": article.category,
    "impact_score": article.impact_score,
})
```

Trigger failures are caught and logged — they never crash the pipeline.