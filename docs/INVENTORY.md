# Stage 4A batch inventory

Inventory owns locations, staff location grants, SKU lots, receipts, receipt/location
balances, and immutable operations and movements. Catalog owns SKU identity and
packs. Food profiles own the reviewed declaration and shelf-life policy. Inventory
records the original date and lot facts. It retains the exact reviewed variant label
and its protected food-profile version. Unknown provenance may be recorded in
quarantine and filled once using evidence. A different confirmed identity requires
a separately recorded batch and traceable corrections.

## Intake and quality

- Create a location and record its time zone and approved storage policy. A single
  active location is sufficient. Owners administer locations and assign staff grants.
- Register a quarantined batch from the actual source documents. The provisional lot
  key trims surrounding whitespace only. The original code preserves leading zeros,
  case, and punctuation. Uniqueness is scoped to SKU, supplied stable manufacturing
  source key, and lot key. Verify that source keys and code scope fit the actual
  manufacturers before commercial use.
- Post a receipt with its source document and line. All receipt units start held
  independently at the receiving location. Balances are stored by receipt and
  location. Staff can aggregate by batch and location. This preserves release
  provenance when the same manufacturing lot arrives more than once.
- A qualified owner may lift batch quarantine. The posting checks every stocked
  location's approved storage policy. A separate receipt/location release clears
  the specified held quantity only. A later receipt always needs its own review.
  Scoped staff can apply safety holds or quarantine from a location with stock.
- Transfers debit free physical units and credit held physical units at the
  destination in one transaction. Destination release requires its own review.
  Adjustments use positive held receipts or explicit negative postings. Write-offs
  identify the receipt and the held or free bucket. Link compensating operations to
  the original posting where applicable. No historical movement is edited.
- Enter the original printed date mark and its precision. Supply the actual
  manufacture and packing dates when verified. Enter an explicit UTC cutoff only
  from an approved interpretation and record the supporting reference. The
  application supplies no shelf-life duration or expiry defaults. Missing provenance,
  missing or elapsed cutoff, quarantine, invalid approval, or inactive location
  gives zero availability on reads, independent of background workers.

## Stock and locking

Physical counts include held and reserved stock. Stage 4B adds FEFO reservations
and requires held plus reserved to stay within physical stock. Availability uses
eligible physical stock minus held and reserved quantities. Receipt/location
postings and transfer legs update the projection and ledger together.
[Stock reservations and FEFO](STOCK_RESERVATIONS.md)

Writes lock the live MFA staff identity, check the actor-scoped idempotency key,
take the existing catalog advisory lock, then lock the catalog product where needed,
locations in UUID order, SKU/location scope rows in location order, the batch and
receipt/location balances. PostgreSQL also locks the posting operation and batch and
applies its balance legs in location order. The database posting routine takes the
shared catalog lock and advances the batch revision in the posting transaction.
Staff retries use the same key and
request body. A matching retry returns the existing operation with HTTP 200.
A changed payload under the same actor/key returns 409. Fresh commands return 201.

The reconciliation endpoint compares committed movements and their balance
projection in a single database snapshot. It reports discrepancies for review.
Use a new authorized compensating operation for real inventory corrections.

## Staff API

The staff routes are under `/api/v1/staff/inventory/`. Swagger documents the
location, grant, batch, receipt, balance, history, audit and reconciliation reads.
Explicit POST commands handle location configuration, batch intake and verification,
receipts, adjustments, transfers, holds, release and write-offs. Writes require a
valid staff MFA session, CSRF, a reason and an `Idempotency-Key`. Batch and balance
commands require current revisions. Inventory evidence is stored as private text
references and is never resolved by the backend.

Owners have global location authority. Manager and operator access is location-scoped.
Transfers require authority at both locations. Audit access is limited to owners
and location-scoped security auditors. A transfer history entry is visible only to
staff authorized for both locations. A safety stop can affect the whole batch
without revealing stock or evidence at other locations.

## Database privileges and commercial gates

Run migrations with the database custodian role. Use a separate existing restricted
runtime role with no schema ownership, superuser, role administration, public
schema CREATE or inventory TRUNCATE privileges. After migrations, run
`python manage.py inventory_grant_runtime <runtime-role>` as the custodian. It
grants operational inventory reads and specific command writes. It rejects
inherited trigger, truncation, reviewer data and protected-table write privileges.
Provision the existing catalog and staff app grants separately. Projection and
ledger writes are owned by the SECURITY DEFINER posting function. Its application
relations are schema-qualified and its fixed search path excludes writable
application schemas. Execution is granted to the backend role and revoked from
`PUBLIC`. Staff authentication and caller identity binding are enforced by the
backend API. Keep the runtime credentials and function ownership restricted.
Provision reviewer qualifications with the custodian from
verified records, set an expiry, and bind them to an approved storage policy.

Commercial release stays closed at the application and database boundaries. Only
explicitly enabled isolated synthetic fixtures can exercise release. Neither
owner status nor a document reference alone establishes qualification. Production
activation requires approval of lot numbering, manufacturing and storage evidence,
expiry interpretation, reviewer qualification and authority, and training on
quarantine, disposal and reconciliation. Stage 3C contract synchronization remains
a separate checkpoint. Stage 4B adds synthetic reservations and FEFO under
separate fail-closed controls. Stage 4C recall restrictions gate stock availability,
ordinary transfers and quality release. Shipment tracing remains a later integration.

[Stage 4C recall containment and traceability](RECALLS.md)

Stage 5C evaluates only the configured launch warehouse and leaves inventory posting and cleanup unchanged. [Stage 5C merchandise quotes](MERCHANDISE_QUOTES.md)
