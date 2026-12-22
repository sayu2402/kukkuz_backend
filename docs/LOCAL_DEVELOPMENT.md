# Backend local development

Use Docker's Linux engine with Compose. The repository pins the backend image dependencies with uv and supplies a Python lockfile. See [Architecture](ARCHITECTURE.md#recommended-version-pins) for tool versions. The backend can install, build and test without a frontend checkout.

## Fresh development host

Generate `.env` with `./infrastructure/New-DevelopmentEnv.ps1`, then run `docker compose config --quiet`, `docker compose build api` and `docker compose up --no-build --wait`. Use this path for a fresh installation. The default backend project is `kukkuz-foundation`.

## Existing Stage 1 data

Keep the original backend `.env`. The setup script preserves an existing file. PostgreSQL authenticates with the credentials established by the existing database volume. Updating the environment alone does not rotate the password in that volume.

The existing-data overlay marks both volumes external. If either is missing, startup fails rather than creating a substitute. From the backend checkout run:

```powershell
$backendCompose = @('-p','kukkuz-foundation','-f','compose.yaml','-f','compose.existing-data.yaml')
docker volume inspect kukkuz-foundation_postgres-data kukkuz-foundation_redis-data --format '{{.Name}}'
docker compose @backendCompose config --quiet
docker compose @backendCompose build api
docker compose @backendCompose up --no-build --wait
```

PostgreSQL uses `kukkuz-foundation_postgres-data` at `/var/lib/postgresql`. Redis uses `kukkuz-foundation_redis-data` at `/data`. Data services have no host ports. Preserve the project name, volumes, and credentials when moving a checkout. Stop only the services you intend to stop using `docker compose stop` with the corresponding file list. Never delete project volumes to resolve a startup or migration issue.

## Adjacent frontend integration

Place the two checkouts in sibling directories named `backend` and `frontend`. From the backend checkout, compose the backend file first so relative paths resolve from this checkout. For the existing Stage 1 stack run:

```powershell
$integrated = @('-p','kukkuz-foundation','-f','compose.yaml','-f','compose.existing-data.yaml','-f','../frontend/compose.yaml','-f','compose.integration.yaml')
docker compose @integrated config --quiet
docker compose @integrated build api
docker compose @integrated build storefront
docker compose @integrated build admin
docker compose @integrated up --no-build --wait --wait-timeout 120
```

For a fresh integrated installation, leave out `compose.existing-data.yaml`. The storefront, administration, and API are on loopback at ports `3000`, `3001`, and `8000`. Stop the standalone frontend stack first or assign alternate standalone ports. Build contexts remain separate. The frontend services receive only their own configuration.

## Configuration

| Variable | Purpose |
| --- | --- |
| `DJANGO_SECRET_KEY`, `POSTGRES_PASSWORD` | Required backend-only secrets. Use the existing values for the migrated stack. |
| `POSTGRES_DB`, `POSTGRES_USER` | Default to `kukkuz`. The development database role creates the disposable Django test database. |
| `API_PORT` | Defaults to loopback port `8000`. |
| `STOREFRONT_PORT`, `ADMIN_PORT` | Optional loopback port overrides for an adjacent integrated run. |

The backend defaults use the internal service names `postgres` and `redis`. The API applies migrations at startup. Readiness runs a PostgreSQL query and a Redis ping with bounded timeouts and returns a generic 503 if a dependency fails.

## Local verification

Use your backend Compose arguments, including the existing-data overlay for this installation.

See [customer authentication](CUSTOMER_AUTH.md) for the Stage 2A isolated test suite, manual CSRF and email flow, and production configuration requirements.

```powershell
docker compose @backendCompose ps
docker compose @backendCompose exec -T postgres psql -U kukkuz -d kukkuz -Atc 'SELECT 1'
docker compose @backendCompose exec -T redis redis-cli PING
docker compose @backendCompose exec -T api python manage.py check
docker compose @backendCompose exec -T api python manage.py showmigrations accounts
docker compose @backendCompose exec -T api python manage.py makemigrations --dry-run --check
docker compose @backendCompose exec -T api python manage.py migrate --check
docker compose @backendCompose exec -T api python manage.py test --parallel 1
docker compose @backendCompose exec -T api python manage.py foundation_smoke
docker compose @backendCompose exec -T api python manage.py spectacular --validate --fail-on-warn --file /tmp/kukkuz-openapi.yaml
docker compose @backendCompose exec -T api cmp /app/openapi.yaml /tmp/kukkuz-openapi.yaml
```

Use the configured database name and role if they differ. Confirm HTTP 200 on the liveness, readiness, and schema endpoints. Django tests create their own test database. Tests for `accounts` sit under `apps/accounts/tests/` and verify the original label, table and initial migration on that disposable database.

Python 3.14 defaults to `forkserver` on Linux. In the pinned backend image,
Django's multiprocess runner can unpickle test classes before the app registry
is initialized, raising `AppRegistryNotReady` in its workers. Hosted CI and the
local verification command explicitly use a single test runner process.
PostgreSQL concurrency tests still run simultaneous transactions on separate
connections. Django added forkserver runner support in 6.0 and declined a 5.2
backport. See the [Python multiprocessing start methods](https://docs.python.org/3.14/library/multiprocessing.html#contexts-and-start-methods)
and [Django ticket 36531](https://code.djangoproject.com/ticket/36531).

## Python quality gates

Install uv 0.13.16 and make it available on your shell's PATH. From the
backend root, `uv sync --locked` uses Python 3.14.11 from `.python-version`
and installs the pinned development group. The runtime image uses
`uv sync --locked --no-dev`.

```powershell
uv sync --locked
uv run --locked pre-commit install
uv run --locked isort .
uv run --locked black .
uv run --locked ruff check .
uv run --locked isort --check-only .
uv run --locked black --check .
uv run --locked pre-commit run --all-files
```

The hooks run import sorting, formatting, linting, whitespace and EOF checks,
merge marker detection, and guards for local secret files and private keys.
Review all hook edits and rerun the checks. Include intended new files when
testing the hook set before they are staged by passing them to
`pre-commit run --files`. Keep generated OpenAPI and applied migrations out of
automatic formatting. CI uses check-only commands. The Django checks, tests,
OpenAPI byte comparison, and dependency probes remain required.

## Interactive API documentation

Open [Swagger UI](http://127.0.0.1:8000/api/v1/docs/) in local development. Follow the [customer session and CSRF walkthrough](SWAGGER.md). Keep Swagger and OpenAPI accurate when adding or changing an endpoint, and regenerate the authoritative schema before handoff.

For synthetic Stage 3A verification and private image storage, follow the [catalog development guide](CATALOG.md).

## Schema handoff

Regenerate a candidate using the `spectacular` command above. When an approved API change alters the schema, review and copy the candidate into `openapi.yaml`, regenerate in CI to verify no drift, and record its SHA-256 with `Get-FileHash -Algorithm SHA256 openapi.yaml`. Hand the exact file and digest to the frontend maintainer. The frontend verifies that input and generates types with its pinned toolchain.

The backend workflow runs checks independently on Linux. Local workflow-equivalent checks and hosted workflow results are recorded separately. Hosted CI depends on repository setup.
