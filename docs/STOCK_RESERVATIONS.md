# Stage 4B stock reservations and FEFO

Inventory owns short-lived reservations and their immutable receipt/location
allocations. A staff request selects one location and one or more SKUs. The
posting routine allocates every requested unit or rolls back the whole request,
including inline reclamation and its audit records. Consumption is a whole
reservation stock issue. The inventory service retains no shopping, payment,
order, or dispatch state.

## Data and posting

- The reservation header records the location, initiating staff identity,
  persisted state, revision, deadlines, extension count, and eligibility
  watermark. Optional protected customer and opaque guest binding fields are
  reserved for a future server-authorized caller. They are excluded from
  reservation API responses. A reservation UUID does not confer authority.
- Each unique SKU line has a positive integer quantity. An immutable allocation
  links each covered portion to its receipt/location balance and reviewed
  food-profile version. It records the FEFO rank, expiry cutoff, and synthetic
  remaining shelf-life policy used at allocation.
- Physical, held, and reserved are nonnegative. Held and reserved together
  cannot exceed physical. Free units are physical minus held minus reserved.
  Every stock operation advances its affected balance revision in the posting
  transaction. The movement ledger records physical, held, and reserved deltas
  and resulting quantities. Historical Stage 4A movements have zero reserved
  delta and resulting reserved quantity.
- The PostgreSQL posting routine verifies line coverage and the sum of stored
  active allocation units against affected balances. Read-only reconciliation
  independently replays all three movement sequences and compares the stored
  reservation projection with outstanding allocations. It reports discrepancies
  for review.

## FEFO and concurrency

Requests use the approved batch UTC cutoff, the batch's first committed receipt
timestamp and stable batch ID. Within that batch, receipt timestamp, receipt ID
and balance ID break remaining ties. A transferred receipt retains its age.
Candidates must pass active-location and matching storage-policy checks, batch
and receipt availability, current catalog scope and SKU label coverage, and the
exact synthetic food-profile approval. The cutoff must leave more time than the
custodian-configured synthetic remaining-life requirement. Missing policy,
provenance or approval closes allocation. Production stock is excluded by SQL.

The API locks the live staff identity first, then PostgreSQL takes the existing
catalog advisory write lock. Catalog and food-profile withdrawal and inventory
configuration triggers use the same lock. Under it, reservation commands discover
all active reservations at the selected location, including other SKUs that use
the location's active-reservation capacity. The common row-lock routine takes
products by ID, locations by ID, SKU/location scopes by location and SKU, batch
IDs, reservation IDs, then balance IDs by location. Approval and catalog
eligibility changes are serialized by the shared advisory lock. Their predicates
are read after locking. The cleanup worker enters through the same ordering
without a staff lock. Stage 4A quality posts retain their initial local stock
locks while holding the advisory lock. When a safety stop affects other balances,
they use the same ordered lock routine for the complete affected reservation set
before finalizing it. Reservation writes hold the advisory lock through commit.

The posting command uses a bounded PostgreSQL lock wait. Contention returns a
retryable conflict. The allocator never skips earlier eligible lots. It reads the
database clock after acquiring the locks, commits inline expiry/invalidation
releases before new reservation legs in the same transaction, and rechecks
remaining stock from the committed projection. Command retries require the same
principal, operation, target and canonical payload. While the caller remains
authorized and the command surface is enabled, an identical retry returns the
original operation. An inconsistent payload returns 409.

## States and safety stops

Persisted state is active, cancelled, expired, invalidated or consumed. The last
four are terminal. Effective state can report expired or invalidated while an
active row awaits cleanup. Only an effectively active reservation can be
extended or consumed. Cancellation and finalization release the entire
reservation. A consume posting decreases physical and reserved by the same
quantity. Existing stock transfers, free adjustments and write-offs are
bounded by free stock. Held write-offs affect the held and physical buckets
together.

Batch quarantine, catalog withdrawal or reviewed scope change, approval
revocation/supersession, category withdrawal, location and policy changes, and
receipt quality holds record append-only eligibility stops. The stop sequence
exceeds the stored reservation watermark. Subsequent restoration permits new
allocation and leaves earlier reservations invalidated. An urgent quarantine or
hold posts the safety restriction and releases affected multi-SKU
reservations atomically. Cross-location safety effects are internal and remain
subject to location filtering in API history. Other withdrawals block consumption
immediately and allow retry-safe finalization later. Batch availability and
approval deadlines are checked independently of worker execution.

## Configuration and restricted cleanup

Use synthetic records and isolated development or test databases. A custodian
must populate an inventory reservation policy for the selected location, with
an exact storage-policy reference, expiry, and positive synthetic minimum
remaining time. The schema defaults to a 900-second TTL, a 1,800-second hard
lifetime, and one extension. It also defaults to 20 lines, 1,000 total units,
100 allocations, and 100 stored active reservations per location. Custodians
can lower limits and configure the bounded values. A deadline is capped by the
policy, food approval and batch cutoff minus required remaining shelf life.

Development switches `INVENTORY_RESERVATIONS_ENABLED` and
`INVENTORY_CONSUMPTION_ENABLED` default to closed and depend on synthetic catalog
mode. Consumption also requires owner authority and the custodian policy's
explicit consumption switch. `INVENTORY_LOCK_WAIT_MS` defaults to 1,500 and is
bounded to 1–5,000 ms. `INVENTORY_CLEANUP_BATCH_SIZE` defaults to 25 and is bounded
to 1–100. No real food-safety duration, reviewer approval, commercial allocation
or consumption policy is seeded.

Run migrations as the database custodian. Provision the staff API role through
`inventory_grant_runtime <api-role>`. Use a role that cannot assume another
role with `SET ROLE`. Provision a separate worker login through
`inventory_grant_runtime <worker-role> --cleanup` and provide its credentials
only to the worker and its scheduler using
`INVENTORY_CLEANUP_DATABASE_USER` and `INVENTORY_CLEANUP_DATABASE_PASSWORD`.
The worker receives only execution rights on the cleanup entry point and cannot
post a reservation, consume stock, access application tables, or override
quality. Internal SQL helpers use qualified objects and have PUBLIC execution
revoked. The worker rejects a missing cleanup connection instead of using the
default API role.

Run Celery beat separately for the configured 30-second schedule. The task
claims a bounded batch of expired or invalid active reservations under the same
PostgreSQL lock as foreground reclamation. Late acknowledgements, whole
transactions, and state checks make duplicate delivery and worker loss safe.
Redis provides transport only. Allocation reclaims expired or invalid site
reservations synchronously before considering capacity or stock.

## Disable and drain

Close the development reservation and consumption switches and set the location
policy to stop accepting reservations. The policy update records a durable
eligibility stop. Run the restricted cleanup entry point in bounded batches until
no invalid or expired active rows remain. Confirm zero outstanding reserved
units and a clean reconciliation for each site. Keep reservation, allocation,
operation and movement history and retain the compatible schema. Once the
posting migration is applied, normal rollback is disable-and-drain. Reversing
the schema would discard the history needed to reconcile reservations.

Production approval still requires Stage 3B publication and Stage 4A commercial
release, facility and storage qualification, SKU-specific remaining-life
requirements, consumption authority and evidence, expiry and escalation policy,
runtime credentials, capacity limits and monitoring. Guest checkout,
cross-location fulfillment, orders, payments and shipping remain separately
approved stages. Stage 4C recalls use the existing reservation stop watermark
and whole-reservation release path.

[Stage 4C recall containment and traceability](RECALLS.md)
