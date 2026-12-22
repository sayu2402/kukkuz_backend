# Stage 4C recall operations

The recalls domain owns incidents, versioned scopes, evidence references, review
and disposition decisions, and delivery records. Inventory owns balances,
reservations and the ledger. Staff use the private recall API under
`/api/v1/staff/recalls/`. MFA, CSRF, actor-scoped idempotency keys, and expected
incident revisions apply to mutations.

Owners create incidents, record investigation evidence, activate, assess, expand,
narrow and close incidents. An authorized owner explicitly confirms scope that
is broader than a specific batch or receipt. Selectors within a rule intersect.
Separate rules are alternatives. Broad scopes continue matching subsequent
receipts. Scope rules and events are append-only. A manager or auditor can read
incident summaries and inventory reports only for locations granted to them.
Evidence text is excluded from response serialization. Owner audit lists decisions
and linked posting identifiers.

Activation writes the restriction and impact records under the existing catalog
advisory transaction lock. Each affected receipt/location balance advances the
Stage 4B stop watermark. Availability and stock posting check both exact live
matches and durable containment. Stage 4B invalidation blocks extension and
consumption immediately. The existing bounded cleanup routine releases entire
reservations and writes compensating ledger legs. Closing or retiring a rule
keeps its containment until a qualified owner separately releases each recorded
balance for that rule. The gate still covers future matching receipts. An
independent overlapping restriction remains effective.

The incident moves through investigation, active, assessment, disposition, review
and closed. Review uses a synthetic qualified reviewer with independent incident
participation. A different authorized owner closes the reviewed revision. Changed
scope, investigation evidence or disposition invalidates prior review. Record
dispositions with private evidence, and link already posted write-offs, held
returns or holds to the incident. For qualified controlled transfers, the recall
command posts through the inventory transfer routine and contains the destination.
Idempotent replay returns the original decision and posting. Disposition notes
alone leave physical stock unchanged.

Impact reports retain the original receipt, lot, location and matching quantity.
Traceability reports join affected balances to visible immutable movements and
inventory consumption; reconciliation is read-only. A future fulfilment service
must attach its own shipment line to the exact immutable allocation or consumption
movement and quantity. The Stage 4C records establish inventory history only.

Provision `recall_grant_runtime <api-role>` with the existing inventory grants.
Provision `recall_grant_runtime <notice-role> --notices` separately. Configure
`RECALL_NOTICE_DATABASE_USER` and `RECALL_NOTICE_DATABASE_PASSWORD` for the notice
worker connection. The task `recalls.deliver_synthetic` records a simulated delivery
in PostgreSQL, processes at most 25 notices, and safely replays after interruption.
All outbox records originate in the incident transaction. The worker has no recall
command or stock-writing grant. Integration with a real delivery channel requires
its own authorization.

For rollback, set `RECALL_INTERFACE_ENABLED=0` or revoke recall-command execution and
retain the migrated inventory predicates, restrictions, and watermark history.
Stop outbox delivery independently. Existing blocks remain in effect. The
operational route to resolution is qualified closure and separate containment
release. Keep the synthetic-only reviewer and commercial stock gates in place
until real qualified review, manufacturer identity, approved disposition and
notification policy, role separation, and representative recall drills are approved.
