# Architecture

## Application and data boundaries

The business owns two independent repositories, `kukkuz-backend` and `kukkuz-frontend`. The frontend pnpm workspace contains independently buildable Next.js storefront and administration applications. Django owns commerce decisions and authorization. The backend generates the authoritative `openapi.yaml`. The frontend builds against a checksum-verified copy and generates its TypeScript contract from that copy. [Repository decision](decisions/0002-independent-repositories.md)

Use one PostgreSQL database for the modular monolith. Keep identities, catalog and food profiles, markets and pricing, stock, orders, payments/refunds and fulfilment in explicit Django domains. Own writes inside domain services and use transactions for coordinated writes. Keep payment and carrier integrations behind backend adapters. [Database design](DATABASE_DESIGN.md) · [Business rules](BUSINESS_RULES.md)

Run the API and Celery worker as distinct Linux processes from the same backend build. Publish background jobs through a transactional outbox. Use Redis as the broker and, when required, an independently configured cache. Operational decisions and async delivery checkpoints are durable in PostgreSQL. Stage 1 Compose uses private project networks and volumes. Production hosting, managed service selection, backup and recovery targets are open decisions.

## Repository layout

```text
apps/accounts/                 identity models, migrations, and domain tests
apps/staff/                    staff identity, MFA, sessions, roles, audit
apps/inventory/                location grants, SKU lots, stock posting, quality and reservations
common/api/                    business response helpers, error handling and schemas
kukkuz/                        Django project settings, health, URLs, and Celery
tests/                         system-wide and cross-application tests
infrastructure/                backend Dockerfile and local setup
openapi.yaml                   authoritative API contract
docs/                          product, architecture, operations, and decisions
.github/workflows/backend.yml  independent backend CI
```

Create domain apps under `apps/` in their approved stages. Keep views thin. Put business logic and transaction boundaries in domain `services/` packages when needed. Introduce selectors, tasks, permissions, or `common/` only for concrete responsibilities. Domain tests live in their apps. System tests live at the root. Use one-way dependencies and explicit service interfaces.

`common/api/` owns HTTP response formatting and imports no business domains.
Domain views opt in through the business API base class or mixin. DRF still
owns exception handling and rollback flags. The outer Django middleware
normalizes eligible errors that never reach a business view or fail during
rendering. Test new endpoints for their success and error shapes, actual HTTP
codes, headers, and schema declarations. [API conventions](API_CONTRACTS.md#business-api-responses)

`apps.accounts.apps.AccountsConfig` uses Python package name `apps.accounts` and Django label `accounts`. `AUTH_USER_MODEL` stays `accounts.User`. The initial migration and physical PostgreSQL tables keep their existing identities. The existing local stack keeps project `kukkuz-foundation` and requires the original physical data volumes via the existing-data overlay.

## Recommended version pins

Stage 1A retains the Stage 1 pins. `uv.lock` here and `pnpm-lock.yaml` in `kukkuz-frontend` record the full dependency trees. The Dockerfiles and Compose files pin upstream images by digest.

| Component | Exact pin | Compatibility evidence |
| --- | --- | --- |
| Node.js and bundled npm | **24.24.0 LTS**, **11.21.3** | The Node archive lists the bundled npm version. Next.js requires Node 20.9 or newer. [Node archive](https://nodejs.org/en/download/archive/v24.24.0) · [Next.js requirements](https://nextjs.org/docs/app/getting-started/installation#system-requirements) |
| pnpm | **12.29.0** | Package metadata requires Node 18 or newer for npm installation and lists Linux x64 and Windows x64 binaries. [Release metadata](https://registry.npmjs.org/pnpm/12.29.0) · [pnpm installation](https://pnpm.io/installation) |
| Next.js and React | **16.5.2**, `react` and `react-dom` **19.3.1** | Next.js declares React and React DOM `^19.0.0` as peers. Use the same version pair in both apps. [Next.js release metadata](https://registry.npmjs.org/next/16.5.2) · [React release](https://github.com/facebook/react/releases/tag/v19.3.1) |
| TypeScript | **6.0.3** | Official stable release above the Next.js documented TypeScript floor of 5.1. Build and lint both applications during Stage 1. [TypeScript release](https://github.com/microsoft/TypeScript/releases/tag/v6.0.3) · [Next.js TypeScript requirements](https://nextjs.org/docs/app/getting-started/installation#typescript) |
| Tailwind CSS | `tailwindcss` and `@tailwindcss/postcss` **4.3.5** | Keep core and plugin aligned. Use the documented Next.js PostCSS integration and confirm the supported browser matrix. [Tailwind release](https://github.com/tailwindlabs/tailwindcss/releases/tag/v4.3.5) · [Next.js integration](https://tailwindcss.com/docs/installation/framework-guides/nextjs) |
| Python and Django | **3.14.11**, **5.2.20 LTS** | Django 5.2 supports Python 3.14 starting at 5.2.8. Django 5.2 extended support runs through April 2028. [Python releases](https://www.python.org/doc/versions/) · [Django releases](https://www.djangoproject.com/download/) · [Python compatibility](https://docs.djangoproject.com/en/5.2/releases/5.2/#python-compatibility) |
| Django REST Framework | **3.18.3** | The supported matrix includes Django 5.2 and Python 3.14. [Requirements](https://www.django-rest-framework.org/#requirements) · [Release notes](https://www.django-rest-framework.org/community/release-notes/#3183) |
| PostgreSQL and Psycopg | **18.7**, **3.3.10** | Django 5.2 supports PostgreSQL 14 or newer and Psycopg 3.1.8 or newer. Psycopg supports this Python and PostgreSQL combination. [Django database notes](https://docs.djangoproject.com/en/5.2/ref/databases/#postgresql-notes) · [PostgreSQL version policy](https://www.postgresql.org/support/versioning/) · [Psycopg compatibility](https://www.psycopg.org/) · [Psycopg release](https://pypi.org/project/psycopg/3.3.10/) |
| Celery and Redis Server | `celery[redis]` **5.7.0**, Redis **8.2.13** | Celery 5.7 supports Python 3.14, requires Redis Server 6.2 or newer and runs in Linux. Resolve the Redis Python client and Kombu in the Python lockfile. Redis 8.2 is an extended-support line. [Celery requirements](https://docs.celeryq.dev/en/stable/history/whatsnew-5.7.html#minimum-dependencies) · [Celery release](https://pypi.org/project/celery/5.7.0/) · [Redis release](https://github.com/redis/redis/releases/tag/8.2.13) · [Redis lifecycle](https://redis.io/docs/latest/operate/oss_and_stack/install/version-mgmt/) |
| Docker and Compose | Desktop **4.103.0**, Client and Engine **29.10.2**, Compose **5.8.1** | Use the Linux engine and `docker compose`. [Docker Desktop release notes](https://docs.docker.com/desktop/release-notes/#41030) · [Compose release](https://github.com/docker/compose/releases/tag/v5.8.1) |

| Foundation tooling | Exact pin and purpose |
| --- | --- |
| uv | **0.13.16** locks and installs the Python dependency graph. [Release metadata](https://pypi.org/project/uv/0.13.16/) |
| drf-spectacular | **0.30.0** generates and validates OpenAPI from Django REST Framework views. [Release metadata](https://pypi.org/project/drf-spectacular/0.30.0/) |
| Backend development | Black **26.12.0**, isort **9.0.2**, Ruff **0.17.7**, pre-commit **4.7.0**. The uv development group pins these independently of the runtime image. |
| openapi-typescript | **7.13.0** generates `packages/types/src/generated.ts` from the frontend's verified schema copy. Its workspace pins **TypeScript 5.9.3** for the generator peer dependency. Both apps use **6.0.3**. [Package metadata](https://registry.npmjs.org/openapi-typescript/7.13.0) |
| Frontend lint and compile tooling | ESLint **9.39.4**, `eslint-config-next` **16.5.2**, PostCSS **8.5.35**, and declaration packages `@types/node` **24.19.5**, `@types/react` **19.3.4**, `@types/react-dom` **19.3.0**. These provide lint rules, the Tailwind build pipeline and ambient types. |

The Python lock resolves Kombu **5.7.0** and the Redis Python client **8.2.1** for Celery. Several plugins in the official Next.js lint preset still declare ESLint 9 as their highest supported peer. The registry marks ESLint 9 unsupported, so track the lint-only upgrade when that preset's peer ranges include a supported release. [ESLint version support](https://eslint.org/version-support)

The API client package exposes shared response types from the generated contract. Stage 2A retains the Stage 1 health and schema routes and extends the project-owned `accounts.User` with canonical email and verification status. The customer API uses database-backed Django sessions with CSRF and customer-only authorization. Stage 2B uses an independent identity model, cookie and permissions for staff and requires TOTP. Guest checkout and eligible guest payments remain in their planned implementation stages. [Customer identity architecture](CUSTOMER_AUTH.md) · [Staff identity architecture](STAFF_AUTH.md)

## Decisions to close

| By | Pending decision |
| --- | --- |
| Repository and CI | Business GitHub owner and branch protection. Hosted CI remains pending until a business-owned remote is connected. |
| Later stages | Guest access and approved frontend integration. Define commerce permissions as their domains are implemented. |
| Stages 3–5 | Verified catalog and media sources, product classification and shelf-life, expiry cutoffs, tax rounding, promotion stacking, launch destination rules. |
| Stages 8–10 | Reservation duration, gateway, carrier, fraud and COD limits, settlement reconciliation, refund and returns operations. |
| Stages 13–14 | Hosting and data region, operational SLOs, privacy and retention, restore objectives, regulatory signoffs and launch cutover. Each international market requires separate approval. |

[Stage 4C recall containment and traceability](RECALLS.md)

Commerce configuration is owned by apps/commerce; its eligibility reader uses the catalog publication predicate. [Stage 5A markets and serviceability](MARKETS.md)

Pricing and promotion calculation live in apps/commerce, with PostgreSQL owning the restricted command and schedule invariants. [Stage 5B pricing and promotions](PRICING_AND_PROMOTIONS.md)

Stage 5C orchestrates public merchandise quotes in commerce and uses inventory-owned read-only feasibility. [Stage 5C merchandise quotes](MERCHANDISE_QUOTES.md)
