# API contracts

Django REST Framework owns `/api/v1/`, the published OpenAPI schema and authorization decisions. Stage 1 serves `GET /api/v1/health/live/`, `GET /api/v1/health/ready/` and `GET /api/v1/schema/`. The readiness response is `200` when PostgreSQL and Redis respond and `503` with a generic status when a dependency fails. The checked-in schema and generated TypeScript contract are verified in CI. Review breaking schema changes as a new version with a documented migration plan. The commercial operations below are proposals.

| Audience | Representative operations |
| --- | --- |
| Public | `GET /api/v1/markets`, `GET /api/v1/collections`, `GET /api/v1/products`, `GET /api/v1/products/{slug}`. Resolve market-scoped listings and prices on the server. |
| Customer or authorized guest | `POST /api/v1/carts`, `POST /api/v1/carts/{id}/items`, `PATCH /api/v1/carts/{id}/items/{item_id}`, `POST /api/v1/carts/{id}/quote`, `POST /api/v1/orders`, `GET /api/v1/orders/{id}`. Require ownership or a scoped guest token for cart and order access. |
| Checkout and provider | `POST /api/v1/orders/{id}/payment-attempts`, `POST /api/v1/webhooks/payments/{provider}`. Webhooks use provider authenticity verification and a durable event inbox. |
| Staff | Permissions on distinct `/api/v1/admin/` operations for catalog publishing, stock adjustments, lot quarantine and recall, refund approval, packing and dispatch. Model consequential changes as explicit actions. |
| Runtime | A minimal liveness response and a readiness response driven by required dependencies. Keep environment details out of public health responses. |

## Contract conventions

- JSON UTF-8, opaque identifiers, RFC 3339 timestamps in UTC and documented pagination, filters and stable ordering. Use ISO 4217 currency codes. Represent minor units as base-10 strings across the JSON boundary to preserve integer precision in JavaScript. Document all currency and range constraints in the schema.
- Accept an `Idempotency-Key` for checkout, payment initiation, refund requests and other retriable writes. Scope by principal, operation and target as appropriate. Persist a canonical payload hash and result. Replay the original response for the same payload, return `409` for a mismatch and document in-flight behavior and retention.
- Use a consistent error object with stable `code`, `message`, optional field errors and a correlation ID. Use `400` for invalid input, `401` for missing authentication, `403` for forbidden operations, `404` for unavailable resources, `409` for invalid current state or checkout changes and `429` for rate limits where applicable. Protect private object existence consistently.
- Keep versioned schemas for requests, responses, eligibility failures and independent commerce statuses. Mark public and staff operations in the schema. Restrict any internal schemas or diagnostics that expose operational details.
- Test client generation, schema compatibility, anonymous versus staff permissions, order ownership, stale quotes, repeated idempotency keys and real PostgreSQL concurrency. Validate provider events with official sandbox fixtures once a provider is selected.
