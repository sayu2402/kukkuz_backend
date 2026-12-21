# Kukkuz Food Product · Backend

Kukkuz is a single-vendor food-commerce platform for vegetarian, meat and seafood pickles. The backend repository owns Django, Celery, migrations, PostgreSQL and Redis infrastructure, and the authoritative OpenAPI schema. The separate `kukkuz-frontend` repository contains the storefront and staff administration apps.

## Local startup

For a fresh development host, run from this checkout in PowerShell 7 with Docker using the Linux engine.

```powershell
./infrastructure/New-DevelopmentEnv.ps1
docker compose config --quiet
docker compose build api
docker compose up --no-build --wait --wait-timeout 120
```

For an existing Stage 1 installation, preserve the original `.env` and use the [existing-data startup procedure](docs/LOCAL_DEVELOPMENT.md#existing-stage-1-data). The [adjacent-checkout integration procedure](docs/LOCAL_DEVELOPMENT.md#adjacent-frontend-integration) combines this API with the two frontend services.

- [Liveness](http://127.0.0.1:8000/api/v1/health/live/)
- [Readiness](http://127.0.0.1:8000/api/v1/health/ready/)
- [Swagger UI and customer authentication walkthrough](docs/SWAGGER.md)
- [OpenAPI schema](http://127.0.0.1:8000/api/v1/schema/)

## Documentation

| Document | Purpose |
| --- | --- |
| [Working instructions](AGENTS.md) | Backend boundaries and conventions |
| [Product requirements](docs/PRODUCT_REQUIREMENTS.md) | Launch scope, design direction and approval gates |
| [Architecture](docs/ARCHITECTURE.md) | Domain boundaries, repository ownership and version pins |
| [Database design](docs/DATABASE_DESIGN.md) | Domain data ownership, constraints and concurrency |
| [Business rules](docs/BUSINESS_RULES.md) | Eligibility, stock, checkout and status transitions |
| [API contracts](docs/API_CONTRACTS.md) | REST conventions and proposed operations |
| [Customer authentication](docs/CUSTOMER_AUTH.md) | Stage 2A endpoints, sessions, recovery and local email |
| [Security](docs/SECURITY.md) | Trust boundaries, permissions and operating controls |
| [Development roadmap](docs/DEVELOPMENT_ROADMAP.md) | Stage scope and acceptance criteria |
| [Local development](docs/LOCAL_DEVELOPMENT.md) | Startup, data protection, verification and schema handoff |
| [ADR 0001](docs/decisions/0001-modular-monolith.md) | API-first modular monolith |
| [ADR 0002](docs/decisions/0002-independent-repositories.md) | Independent repositories and schema ownership |
