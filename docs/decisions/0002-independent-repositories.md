# ADR 0002 · Independent repositories and an authoritative API contract

**Status** Accepted for Stage 1A

The storefront and staff administration remain separate applications in the `kukkuz-frontend` pnpm workspace. `kukkuz-backend` owns the API-first modular monolith, Celery worker, persistence and generated OpenAPI schema. Each checkout builds and tests separately. The frontend verifies the checksum of its checked-in schema copy and generates TypeScript from that copy with its locked generator. The backend reviews schema changes alongside API changes.

Keep Django configuration under `kukkuz/` and business apps under `apps/`. Moving the accounts Python path preserves the app label, user model reference, historical migrations and database tables. Domain tests live in the app. Cross-domain and system tests live at the root.

The existing installation retains `kukkuz-foundation` and its physical data volumes. The backend runs independently, and a Compose override combines adjacent checkouts for local integration. This decision revises repository ownership while retaining the architecture in [ADR 0001](0001-modular-monolith.md).
