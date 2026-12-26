# Database design

This is a logical design for one PostgreSQL database. Each Django domain owns its tables and writes. Cross-domain operations use domain services and explicit database transactions.

| Domain | Records and boundaries |
| --- | --- |
| Identity | Stage 2A keeps `accounts_user` and adds required canonical email, a case-insensitive unique index, email verification and profile timestamps, and a customer session generation counter. Purpose-scoped token rows store keyed digests and expiry, and authentication events store minimal audit metadata. Stage 2B adds separate staff identity, enrollment, recovery code, session and audit tables. Customer addresses are later work. Preserve historical addresses as order snapshots. |
| Catalog | Product, SKU/weight variant, collection, media and publication binding. The binding identifies a food-profile version of the same product. Unique SKU code. |
| Food profiles | Versioned declarations, variant labels, private evidence references and append-only review decisions. Seal submitted content and require a new version for corrections. Batch dates belong to inventory. [Food profile workflow](FOOD_PROFILES.md) |
| Markets and pricing | Market, listing eligibility, currency, amount, price validity and promotion rules. Unique market/SKU listing and nonoverlapping active price periods per market/SKU/currency. Product eligibility binds to a specific market and destination policy. |
| Inventory | Locations, SKU lots, receipts, receipt/location balances, reservation lines and immutable lot allocations. Stage 4B enforces `held + reserved <= physical` and records all three quantity deltas in the append-only ledger. [Inventory](INVENTORY.md) · [Reservation posting](STOCK_RESERVATIONS.md) |
| Orders | Cart, checkout attempt, order, lines and price/address/tax/discount snapshots. Keep SKU, weight, price, currency and rule inputs needed to explain historical totals. |
| Payments and refunds | Payment attempt, provider event inbox, refund request and reconciliation entry. Provider event IDs and transaction references are unique within provider/account scope. Constrain cumulative refunds through a locked payment balance. |
| Fulfilment | Shipment, packages, carrier events, shipment items and actual lot allocations. Preserve traceability through `shipment item → order line → lot` and support several shipments per order. |
| Operations | Append-only audit records and transactional outbox. Include actor, action, subject, timestamp and correlation ID. Keep sensitive payloads out of audit details and store delivery checkpoints separately. |

## Integrity and concurrency

- Use integer minor units with a currency identifier and a documented exponent and rounding rule. Persist resolved line and order totals. Enforce nonnegative amounts and `held ≤ on_hand` in PostgreSQL. Treat catalog weight as an exact quantity with a declared unit. Keep independently changing payment, refund and shipment statuses on their own records.
- Inside one transaction, lock the relevant SKU/location inventory row and affected lot balances in a stable order. Recheck eligibility and available stock under lock, allocate FEFO, and write reservations and ledger entries together. Serialize reservations, releases, stock adjustments and expiry sweeps against the same balances. Give externally retried operations a unique reference.
- Fulfilment converts a valid reservation into a stock issue and records shipped lots in the same transaction. A cancellation or reservation timeout releases only active holds. Quarantine or recall blocks allocation and dispatch, flags affected holds and identifies previously shipped units. Reallocation must preserve the movement history.
- Store expiry and timestamps using explicit semantics. Store event timestamps in UTC and define date-only expiry cutoffs using the stock location’s business time zone and approved policy. Index by SKU/location, disposition and expiry for allocation, and index lot links for recalls.
- Commit domain changes and their outbox records together. Dispatch after commit. Consumers deduplicate replays and reconcile cases where external delivery succeeded before its acknowledgement was recorded.
- Test unique, check and foreign-key constraints, race conditions, release versus dispatch, refund caps, outbox recovery and restore on PostgreSQL. Size retention and deletion policies with the business and legal owners.

[Stage 4C recall containment and traceability](RECALLS.md)

Stage 5A adds market and SKU listing roots, synthetic approval versions, normalized destination rules and append-only command history. [Stage 5A markets and serviceability](MARKETS.md)

Commerce stores versioned terms and approvals and protects live half-open schedule ranges with a PostgreSQL exclusion constraint. [Stage 5B pricing and promotions](PRICING_AND_PROMOTIONS.md)

Stage 5C adds single-slot fulfilment coverage and immutable quote headers and lines. [Stage 5C merchandise quotes](MERCHANDISE_QUOTES.md)
