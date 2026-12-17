# Repository instructions

- Follow the approved roadmap stage. Stage 1A separates the repositories and relocates the existing identity domain. Stage 2 requires explicit approval.
- Put business-domain Django apps under `apps/`. `kukkuz/` owns project configuration and technical endpoints. Create a domain only in its approved implementation stage.
- Keep views focused on HTTP, serializers on validation, and permissions on authorization. Introduce a domain's `services/` package for business operations and transaction boundaries as they arise. Add selectors, tasks and permissions modules when their use is concrete.
- Put domain-specific tests in the app's `tests/` package. Reserve root `tests/` for system and cross-application tests. Use `common/` only for genuinely shared technical utilities.
- Use explicit service interfaces and one-way dependencies between domains. Avoid circular imports and keep transaction ownership in the coordinating service.
- The backend owns `openapi.yaml`. Regenerate and validate it before handing a schema and SHA-256 to the frontend. Backend build and test commands use this checkout alone.
- Read the architecture, database, business rules, API and security documents before changing commerce behavior. Update the corresponding contracts and tests with any approved behavioral change.
- Use currency-tagged minor units, PostgreSQL transactions and constraints for stock and financial invariants, and idempotency for externally retried operations. Exercise concurrency on PostgreSQL in tests.
- Preserve the `accounts` app label, `AUTH_USER_MODEL = "accounts.User"`, and migration history. For the existing installation use the verified external data volumes and original local database settings.
- Keep credentials and real customer data out of source, logs, fixtures and examples. Use verified commercial product information and approved brand assets.
- The storefront prototype is a private design reference. Publication, external repository creation, commits and pushes require separate approval.
