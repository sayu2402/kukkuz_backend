# Stage 5B pricing and promotions

Stage 5B extends the commerce domain with private synthetic INR pricing and
promotion configuration and a staff-only merchandise calculation preview.
Public catalog responses are unchanged. Public quotes and final sellability
belong to Stage 5C.

## Staff workflow

MFA-backed commerce owners create price books and promotions, author versions,
submit them, approve the exact version with synthetic evidence and publish.
Auditors can read configuration, schedule, version and audit history. Managers,
operators and customers have no commerce authority. Use the staff session cookie
and CSRF token. Mutation commands require an Idempotency-Key, expected_revision
and reason. Creation starts from revision zero. Matching retries replay the
original result. Changed retries and stale revisions return HTTP 409.

Use prices/ or promotions/ under /api/v1/staff/commerce/. Version actions are
versions/{id}/submit/, approve/ and publish/. Supply an approved version and a
future cutover to supersede/ to atomically shorten the previous effective
segment and begin its replacement. Use suspend/ with the schedule ID. An active
segment ends at suspension, while a future segment is cancelled. Archive only
after remaining schedules end or are suspended. Schedule and history reads
retain the original approved terms and elapsed segments. Evidence references
stay private. All examples are synthetic.

## Effective terms and preview

Price books bind one market listing and its currency. Approval captures both
the exact listing approval and market policy. Rechecks deny missing, expired or
replaced approval bindings. Published windows are half-open UTC intervals.
Adjacent windows are allowed. Immediate publication begins at the command
timestamp when the approved start has already passed. Ordinary commands
preserve elapsed intervals. PostgreSQL exclusion constraints reject intersecting
live intervals for a price book or multiple effective versions of one promotion.

POST promotions/preview/ with market_id and lines containing sku_id and quantity.
Omit evaluate_at for current evaluation, or supply an explicit future UTC
timestamp to evaluate current approved configuration at that time. The preview
uses a read-only repeatable-read snapshot and rechecks the current owner session
and market and catalog bindings. Historical reconstruction uses retained versions,
schedule and decision evidence. The preview does not provide an as-of history
query or create orders, stock holds or redemption records.

Category membership is dynamic for approved category selectors. Matching
categories must be active in the snapshot. Each result records the matched
selector ID and product ID per SKU. SKU, product and category selectors combine
as a union. A line participates once even if several selectors match. An
explicit whole-market rule is also available.

## Money and provisional limits

Money uses INR minor-unit integer strings at the API boundary. Percentages use
basis points. A fixed discount applies once to eligible merchandise subtotal.
If supplied, a minimum is applied to that subtotal before discounts. Choose the
largest realized discount after the eligible-subtotal cap and any stated cap.
Break ties by descending priority and ascending promotion UUID. Stacking is
disabled.

For nonnegative percentage discounts, compute
floor((eligible_subtotal × basis_points + 5000) / 10000). Round once per
promotion. Allocate the winning discount proportionally using integer quotient
and remainder. Assign leftover minor units by descending remainder and
ascending SKU UUID. This reconciles line and aggregate totals exactly.

| Synthetic input | Expected outcome in minor units |
| --- | --- |
| Fixed 300 across lines 800 and 1200 | 120 and 180 discounts, net 1700 |
| 10 percent of 105 | 11 discount, net 94 |
| Fixed 2 across three 100 lines | 1, 1 and 0 discounts in SKU order |
| Fixed 500 on a 300 subtotal with cap 250 | 250 discount, net 50 |

Requests are bounded at 64 KiB and 100 raw lines. Duplicate SKU quantities are
combined before the per-SKU and aggregate checks. Ceilings are 100 distinct SKUs,
1000 units per SKU, 10000 units in total, 10^9 minor units per unit, and 10^13
minor units for the calculation. These ceilings are technical verification
limits. The response includes the calculation-policy version, currency,
evaluation timestamp, price versions and winning promotion provenance.

## Database grants and release gates

The pinned PostgreSQL image supplies btree_gist. The migration custodian
provisions it for the exclusion constraints. A restricted synthetic command
role can execute the commerce functions through commerce_grant_synthetic.
Keep database/schema creation, table mutation and staff-digest read privileges
outside that role. The offer routine rechecks owner authority and expiry under
the staff and catalog locks, then updates the offer and audit in one transaction.
The role grants and synthetic configuration stay out of production.

Operational rollback closes synthetic publication and revokes the command grant.
Keep the additive schema and recorded price, promotion, schedule and audit
history. Retain the shared extension. Existing volume identities are preserved.

Genuine commercial release requires verified INR terms, independent approvals
and a separately provisioned production command boundary. Existing food,
inventory, recall and account enumeration release gates remain applicable.

Public merchandise quotes reuse Stage 5B rounding, scope matching and promotion selection. [Stage 5C merchandise quotes](MERCHANDISE_QUOTES.md)
