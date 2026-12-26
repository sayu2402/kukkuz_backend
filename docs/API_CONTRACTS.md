# API contracts

Django REST Framework owns `/api/v1/`, the published OpenAPI schema and authorization decisions. Stage 1 serves `GET /api/v1/health/live/`, `GET /api/v1/health/ready/` and `GET /api/v1/schema/`. The readiness response is `200` when PostgreSQL and Redis respond and `503` with a generic status when a dependency fails. The checked-in schema and generated TypeScript contract are verified in CI. Review breaking schema changes as a new version with a documented migration plan. Swagger UI and the live schema are enabled for local development. The commercial operations below are proposals. [Interactive API documentation](SWAGGER.md)

| Audience | Representative operations |
| --- | --- |
| Public | `GET /api/v1/markets`, `GET /api/v1/collections`, `GET /api/v1/products`, `GET /api/v1/products/{slug}`. Resolve market-scoped listings and prices on the server. |
| Customer or authorized guest | `POST /api/v1/carts`, `POST /api/v1/carts/{id}/items`, `PATCH /api/v1/carts/{id}/items/{item_id}`, `POST /api/v1/carts/{id}/quote`, `POST /api/v1/orders`, `GET /api/v1/orders/{id}`. Require ownership or a scoped guest token for cart and order access. |
| Checkout and provider | `POST /api/v1/orders/{id}/payment-attempts`, `POST /api/v1/webhooks/payments/{provider}`. Webhooks use provider authenticity verification and a durable event inbox. |
| Staff | Permissions on distinct `/api/v1/admin/` operations for catalog publishing, stock adjustments, lot quarantine and recall, refund approval, packing and dispatch. Model consequential changes as explicit actions. |
| Runtime | A minimal liveness response and a readiness response driven by required dependencies. Keep environment details out of public health responses. |

## Contract conventions

Stage 4A staff inventory uses `/api/v1/staff/inventory/`. Commands require
CSRF, scoped MFA-backed authority, idempotency and applicable revisions.
[Inventory API](INVENTORY.md)

Stage 4B serves staff reservations under `/api/v1/staff/inventory/reservations/`.
List and detail return persisted `state` and time-sensitive `effective_state`.
Fresh reservations return 201. A matching retry and successful transitions
return 200 with the original or new operation identifier. Conflicting keys,
revisions, quantities and eligibility return 409. [Reservation contract](STOCK_RESERVATIONS.md)

Stage 2A adds customer-only registration, verification, login, profile, password, and session APIs under `/api/v1/auth/`. Stage 2A.1 standardizes their JSON responses. The schema includes the session cookie scheme, the CSRF header on writes, and the generic verification and recovery responses. [Endpoint details and frontend contract synchronization](CUSTOMER_AUTH.md)

Stage 2B adds separate staff authentication and authorization under
`/api/v1/staff/`. The contract declares the separate staff session cookie,
MFA enrollment and recovery, role-scoped staff management and paginated audit
access. Compose staff access through the staff permission classes. Future
guest shopping and checkout use their own authorization policies. [Staff API](STAFF_AUTH.md)

- JSON UTF-8, opaque identifiers, RFC 3339 timestamps in UTC and documented pagination, filters and stable ordering. Use ISO 4217 currency codes. Represent minor units as base-10 strings across the JSON boundary to preserve integer precision in JavaScript. Document all currency and range constraints in the schema.
- Accept an `Idempotency-Key` for checkout, payment initiation, refund requests and other retriable writes. Scope by principal, operation and target as appropriate. Persist a canonical payload hash and result. Replay the original response for the same payload, return `409` for a mismatch and document in-flight behavior and retention.
- Use `400` for invalid input, the authenticator's `401` or `403` when authentication fails, `403` for forbidden operations, `404` for unavailable resources, `409` for invalid current state or checkout changes and `429` for rate limits where applicable. Protect private object existence consistently.
- Keep versioned schemas for requests, responses, eligibility failures and independent commerce statuses. Mark public and staff operations in the schema. Restrict any internal schemas or diagnostics that expose operational details.
- Test client generation, schema compatibility, anonymous versus staff permissions, order ownership, stale quotes, repeated idempotency keys and real PostgreSQL concurrency. Validate provider events with official sandbox fixtures once a provider is selected.

Stage 3A serves public catalog reads under `/api/v1/catalog/` and MFA-protected catalog management under `/api/v1/staff/catalog/`. Catalog entries can include general and variant-specific images. [Catalog operations and workflow](CATALOG.md)

Stage 3B adds product and variant food-information reads and MFA-protected food-profile authoring and approvals. Successful catalog submission and publication require the same explicit approved `food_profile_version_id`. [Food profile operations and release gates](FOOD_PROFILES.md)

## Business API responses

`status` is true for a 2xx response. `status_code` always echoes the HTTP
status. Clients should use the HTTP status and use `message` as human-readable
text. Absent `data` and `errors` are empty objects.

```json
{"status":true,"status_code":202,"message":"If this request is eligible, check your email.","data":{},"errors":{}}
```

```json
{"status":false,"status_code":400,"message":"Validation error.","data":{},"errors":{"email":["Enter a valid email address."],"non_field_errors":["Review your input."]}}
```

Every validation error key maps to an array of strings. Root-level errors use
`non_field_errors`. Join nested names with dots and use zero-based list
positions, as in `items[1].name` and `items[1].non_field_errors`. Backslash
escapes literal backslashes, dots and brackets in field names. Page-number
pagination uses `data.results`, `data.count`, `data.next` and `data.previous`.
The navigation URLs are nullable. No current auth operation is paginated.

Use `BusinessAPIView` or `BusinessResponseMixin` for new business endpoints.
Use `success_response` for a successful payload. Use `error_response` for an
explicit failure with reviewed public messages and normalized field arrays.
Serializer `ValidationError` details are public. Keep credentials, raw exception
messages and request data out of validator messages. Generic errors use safe
messages for the HTTP status. The Django fallback handles routing, middleware and
server errors under `/api/v1/`. Required protocol headers such as `Allow`,
`WWW-Authenticate`, and `Retry-After` and response cookies survive wrapping.

Health and OpenAPI endpoints retain their native formats. HEAD, 1xx, 204, 205,
304, redirects, successful OPTIONS metadata, and successful streaming and
download responses use native HTTP behavior. A failing OPTIONS request can
still produce an error envelope. Reverse proxy and other upstream errors remain
the responsibility of those components.

OpenAPI maps each operation's HTTP codes to a specific success payload or to
`ErrorEnvelope`. The latter has an empty `data` object and a string-to-string
array map for `errors`. A 204 has no response content. TypeScript generated from
the approved schema can select the response by HTTP code and read `data` or
`errors` from its concrete type. Check the HTTP status before parsing a body.
Synchronize the frontend contract after the backend handoff is approved.

[Stage 4C recall containment and traceability](RECALLS.md)

Stage 5A exposes private staff commerce configuration under /api/v1/staff/commerce/. [Stage 5A markets and serviceability](MARKETS.md)

Stage 5B adds private price and promotion configuration and a synthetic calculation preview under the staff commerce prefix. [Stage 5B pricing and promotions](PRICING_AND_PROMOTIONS.md)

Public Stage 5C routes serve market prices, eligibility and owner-scoped merchandise quotes. [Stage 5C merchandise quotes](MERCHANDISE_QUOTES.md)
