# Repository instructions

- Follow the approved roadmap stage. Stage 1A separates the repositories and relocates the existing identity domain. Stage 2 requires explicit approval.
- Put business-domain Django apps under `apps/`. `kukkuz/` owns project configuration and technical endpoints. Create a domain only in its approved implementation stage.
- Keep views focused on HTTP, serializers on validation, and permissions on authorization. Introduce a domain's `services/` package for business operations and transaction boundaries as they arise. Add selectors, tasks and permissions modules when their use is concrete.
- Put domain-specific tests in the app's `tests/` package. Reserve root `tests/` for system and cross-application tests. Use `common/` only for genuinely shared technical utilities.
- Use explicit service interfaces and one-way dependencies between domains. Avoid circular imports and keep transaction ownership in the coordinating service.
- Keep Swagger and OpenAPI accurate for every endpoint. Document its domain tag, summary, behavior, request and response shapes, status codes, authorization, CSRF, and pagination where applicable. Use safe synthetic examples. Verify strict regeneration and keep documentation routes local or access-controlled.
- The backend owns `openapi.yaml`. Regenerate and validate it before handing a schema and SHA-256 to the frontend. Backend build and test commands use this checkout alone.
- Read the architecture, database, business rules, API and security documents before changing commerce behavior. Update the corresponding contracts and tests with any approved behavioral change.
- Use currency-tagged minor units, PostgreSQL transactions and constraints for stock and financial invariants, and idempotency for externally retried operations. Exercise concurrency on PostgreSQL in tests.
- Preserve the `accounts` app label, `AUTH_USER_MODEL = "accounts.User"`, and migration history. For the existing installation use the verified external data volumes and original local database settings.
- Keep credentials and real customer data out of source, logs, fixtures and examples. Use verified commercial product information and approved brand assets.
- The storefront prototype is a private design reference. Publication, external repository creation, commits and pushes require separate approval.

## Mandatory backend Python checks

Run these steps in order before every commit that changes Python code.

1. Sort imports with `uv run --locked isort .`.
2. Format with `uv run --locked black .`.
3. Run `uv run --locked ruff check .` and resolve applicable findings.
4. Verify with `uv run --locked isort --check-only .` and `uv run --locked black --check .`.
5. Run Django's system check, `makemigrations --check --dry-run`, and `migrate --check`.
6. Run the complete backend test suite and validate OpenAPI against `openapi.yaml`.
7. Review the staged diff for credentials, unintended changes, and unwanted files.
8. Run pre-commit. Never bypass a hook or a failing mandatory check.

Use four-space indentation, an 88-character line limit for formatting, isort's
Black profile, and type hints for new service interfaces. Keep historical
migrations and generated contracts out of automatic rewrites. Follow the
[local verification commands](docs/LOCAL_DEVELOPMENT.md) for the active Compose stack.
