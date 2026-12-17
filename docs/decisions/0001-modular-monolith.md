# ADR 0001 · API-first modular monolith

**Status** Accepted for Stage 1  
**Date** 2026-12-17

## Context

Checkout, stock reservation, expiry and money require coordinated writes and consistent data. Staff and customers need separate user experiences and permission boundaries. A business-owned repository must support coordinated changes across the API and its generated client.

## Decision

Use a Django modular monolith with PostgreSQL, versioned DRF APIs and an OpenAPI contract. Enforce domain ownership at service and transaction boundaries. Use separate Next.js storefront and admin applications, sharing UI primitives and generated API contracts. Run Celery as a separate Linux process using the same backend package. Keep Redis and PostgreSQL isolated per project in development. Publish asynchronous work from a transactional outbox with replay-safe consumers.

## Alternatives considered

- Separately deployed commerce services would allow independent release cycles. They would require coordination across stock, orders and payments before service boundaries and workload are established.
- A storefront and admin within one frontend build would simplify early tooling. Independently buildable applications are a business requirement and provide separate routing and deployment controls.

## Consequences and review

Domain boundaries need tests and review because modules share a database and deployment unit. The applications can deploy independently within API compatibility rules. Credentials, observability, background task retry and restore procedures are explicit operational responsibilities. Review this decision if independent backend deployment, sustained resource isolation or separate data ownership becomes necessary.
