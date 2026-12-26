# Stage 5C eligibility and merchandise quotes

India launch uses one explicitly configured operational warehouse. The
location-based inventory model, transfers, quality controls and recall
containment remain available to authorized staff. Commerce resolves the
warehouse on the server and uses only that location.

## Synthetic warehouse configuration

Enable COMMERCE_QUOTES_ENABLED and CATALOG_SYNTHETIC_PUBLICATION in development.
A migration custodian configures FulfilmentCoverage in its single slot, ID 1,
with an active inventory location, its current synthetic market policy, a
future approval deadline and the enabled flag. The linked market policy's
explicitly allowed PINs define destination coverage for that warehouse.
Activate a replacement policy only with separately reviewed coverage. Missing
or stale configuration makes the market unavailable. No real warehouse,
PINs, price data or evidence are seeded.

Availability uses the existing reservable-stock predicate with recall
containment, the location's reservation policy, shelf-life limits and FEFO
ordering. It counts persisted active reservations against capacity and keeps
subtracting reserved quantities until release commits. Expired or invalidated
reservations waiting for cleanup do not add capacity. All requested SKUs must
fit the one location, including allocation-count limits. The read interface
returns only an internal limiting deadline. Quote operations make no stock
postings or reservation changes.

## Ownership and commands

Use GET /api/v1/auth/csrf/ to obtain the current CSRF token, then POST
/api/v1/commerce/session/ with the token. Guest binding is stored in the
server-side Django session behind the existing HttpOnly, SameSite and
production Secure cookie settings. A new guest binding gets a fresh session
key and server-generated marker. Customer requests use the current verified
customer session. Guest quotes do not transfer to a customer on login. A
quote UUID and a caller-supplied Idempotency-Key carry no ownership authority.
Unknown and unauthorized quotes have the same 404 response.

Use the public markets and listings reads for current unit prices. POST an
Indian PIN and SKU quantities to the market eligibility or quotes endpoint.
Eligibility returns a safe reason code when the destination or requested
merchandise is unavailable. Quote creation requires an Idempotency-Key.
Retries with the same canonical input replay the original snapshot and expiry.
A changed request under the same key returns 409 and requires a new key.
Replays remain subject to the current environment and market gates.

## Timing, monetary terms and revalidation

One PostgreSQL repeatable-read snapshot evaluates current food and market
approvals, stock and INR prices. Stage 5B discount selection and integer
allocation apply. Quote headers and lines carry immutable approval and price
references. PostgreSQL checks line totals and defers aggregate validation
until commit. Quotes display merchandise subtotal, discount and net amount.
Additional charges remain unresolved. A quote does not reserve inventory.

The provisional lifetime is five minutes. Validity is capped by the coverage,
market, listing and food deadlines, effective price boundary, applicable
promotion start or end, and stock policy or shelf-life deadline. Exact expiry
is invalid. Revalidation uses current coverage, stock, prices, promotion scope
and totals. A changed binding or unavailable stock requires a new quote.
The internal revalidation interface expects its caller to own the transaction.
Future checkout must acquire the established inventory locks and atomically
reserve stock when placing an order.

## Limits, privacy and rollback

The body limit is 64 KiB. Up to 100 raw lines combine into at most 100 distinct
SKUs, 1000 units per SKU and 10000 units total. Lower inventory policy limits
apply. Eligibility and revalidation share 30 requests per minute per buyer
scope. Quote creation permits 10 per minute per buyer scope. POST traffic
also shares configurable source-IP budgets. Defaults are 90 per minute and
20 per 10 seconds. The server uses REMOTE_ADDR and does not trust a
client-supplied forwarded-IP header. Configure any approved proxy boundary
before deployment. Redis failure closes the quote path. HTTP 429 preserves
Retry-After. Quote and eligibility responses are private and no-store.

The provisional retention is 24 hours. Configure the commerce_cleanup database
alias and grant its dedicated login only commerce_purge_quotes execution.
Use commerce_grant_quotes with the --cleanup flag for that login. Bounded
cleanup locks at most 100 expired-retention rows per call. Duplicate deliveries
can safely process another batch. A future order must retain independent terms.
Quote history is independent of stock and recall data.

Disable COMMERCE_QUOTES_ENABLED to close the interface and retain the schema and
history. Keep quote and inventory credentials separate from the migration
custodian. Genuine commercial and international availability remain closed.
Release requires verified destination coverage, pricing, food-safety and
inventory approval, recall readiness and the existing account-enumeration
timing gate.
