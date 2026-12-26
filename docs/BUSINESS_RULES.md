# Business rules

## Listing, pricing and checkout

Catalog visibility requires an explicit current food-profile approval for the
reviewed catalog content and every active SKU label. This includes public food
details and protected delivery of catalog images. [Stage 3B workflow](FOOD_PROFILES.md)

1. A SKU can sell when its product and food profile are approved and published, its market and price are active, the destination is serviceable, and eligible stock can meet the requested quantity. Any missing international approval denies the listing and checkout. Recheck destination eligibility before dispatch.
2. The backend resolves prices, discounts, tax and shipping using the market and address. Store money in integer minor units and require one currency per order. Use deterministic rounding and remainder allocation so line totals sum to the displayed total. Snapshot the applied rules and amounts when creating the order. Tax and promotion precedence require business approval.
3. Requote before placement. A change in price, fees or eligibility requires explicit confirmation of the new quote. A successful placement atomically creates the order and reserves stock. Reusing the same checkout key and payload returns the original order. A changed payload with the same key returns a conflict.
4. Evaluate COD using the address, carrier, market, amount and applicable product policy. If eligibility disappears, request another payment choice. A COD order may be confirmed with payment collection pending under an approved COD policy.

## Inventory and food restrictions

- Stage 4A records physical receipts even when unavailable for sale. Batch quarantine
  and receipt holds both require authorized release. Expired or unverified lots
  have zero availability. [Inventory workflow](INVENTORY.md)

- Allocate first-expiry, first-out (FEFO) among released lots at eligible locations. Require enough remaining shelf life for the delivery estimate under the applicable policy. Break expiry ties by receipt time, then stable lot identifier. Exclude expired, quarantined, recalled and otherwise unsellable lots.
- Stage 4B selects one location per reservation and allocates every requested SKU
  or rolls back. Effective expiry and invalidation block consumption immediately.
  Development uses an initial 15-minute TTL and at most one bounded extension.
  Production values and authorization require separate approval. [Stock reservations](STOCK_RESERVATIONS.md)
- Recheck lot disposition and expiry before dispatch. Affected reservations go to a controlled reallocation or cancellation workflow. Block dispatch and retain evidence of earlier shipments. Recall handling must support a lot lookup, affected-order export under permission, and an auditable response.
- Define reservation TTL and payment timeout together. A verified payment arriving after release triggers controlled reconciliation. Confirm only after stock is reserved again with the original promised terms or route the payment for refund resolution. Never silently oversell.
- Returned food goes through quarantine and an authorized disposition. Restoration to sellable stock requires an approved food safety policy and an audited decision.

## Independent lifecycles

| Record | Example transitions and controls |
| --- | --- |
| Order | `pending_confirmation → confirmed → completed`, or `cancelled` when allowed. Completion derives from the business completion policy across fulfilment and collection. A paid order cancellation initiates a separate refund workflow. |
| Payment attempt | `pending → authorized → captured` for an applicable online flow, with `failed` or `voided` at permitted steps. COD tracks `collection_pending → collected` or `collection_failed`. Only verified provider or authorized reconciliation evidence can confirm collection. |
| Refund | `requested → approved → submitted → succeeded` or `failed`. Track partial refunds separately. Pending and successful refunds together stay within the captured or reconciled amount. Approval and execution are permissioned and audited. |
| Shipment | `pending → packed → dispatched → delivered` with controlled `failed`, `returned` and `cancelled` paths. Orders may contain several shipments. Stock issues and lot assignment reflect actual dispatch. |

Gateway attempts and webhooks can be duplicated, delayed or out of order. Validate authenticity, deduplicate by provider account and event ID, and check amount, currency and provider transaction against local data. Apply monotonic, allowed transitions and reconcile contradictory or late outcomes. Logs and order histories record actions without storing payment credentials.

[Stage 4C recall containment and traceability](RECALLS.md)

Market and listing eligibility require current approval and a matching destination rule. Final sale also requires the later pricing and stock checks. [Stage 5A markets and serviceability](MARKETS.md)

Synthetic merchandise preview selects a single eligible promotion and reconciles integer minor-unit allocations. [Stage 5B pricing and promotions](PRICING_AND_PROMOTIONS.md)

A merchandise quote requires all SKUs at the approved warehouse and must be revalidated for checkout. [Stage 5C merchandise quotes](MERCHANDISE_QUOTES.md)
