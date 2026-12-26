# Stage 5A markets and serviceability

Commerce configuration is private under /api/v1/staff/commerce/. Stage 5A
evaluates market and destination eligibility, with pricing and stock checks
reserved for later checkpoints. Existing public catalog routes are unchanged.

## Staff workflow

An MFA-enrolled owner can create a draft market and listing, approve synthetic
policy and listing versions, activate, suspend, revoke and archive. An auditor
can read commerce configuration and audit events. Managers and operators do not
inherit a commerce permission from staff administration. Obtain the staff CSRF
token before writes, and send it with the staff session cookie.

Each command requires a reason, Idempotency-Key and expected_revision. Creation
uses revision zero. A matching retry returns the original result and a changed
payload returns 409. The initial state is draft. Approving a replacement
suspends an active record until explicitly activated again. Revocation clears the
current approval binding. Market suspension denies all associated eligibility
immediately. Audit events and prior versions are retained.

Use GET or POST on markets/ and listings/. Read a record at {id}/. Use POST
at {id}/approve/, activate/, suspend/, revoke/ and archive/. Audit is paginated
at audit/. Staff APIs use the standard business response envelope.

## Effective eligibility

An India configuration uses IN and INR. No market, product, label or serviceable
destination is seeded. A policy can define exact six-digit Indian PIN entries.
Whitespace at the ends of the PIN is stripped. One normalized rule is allowed
per PIN and a duplicate is rejected. Explicit denial and unknown PINs both deny
eligibility. Serviceability describes destination eligibility.

The evaluator checks the current market, policy, listing, approval, catalog
publication, active SKU and exact current label and food-profile binding in one
database statement. An expiry, replacement, suspension, revocation or catalog
withdrawal takes effect without a background job. A market listing is neither a
stock hold nor a commitment to sell or deliver. The public catalog contract is
unchanged.

## Synthetic database command boundary

The API passes a revalidated staff session to public.commerce_synthetic_command.
The routine independently verifies the current MFA-enrolled owner session,
uses a fixed search path, takes the catalog writer lock and records the command
and audit event in one transaction. PostgreSQL computes the retry fingerprint
from the actual command input. Public execution is revoked. The helper that
reads current label eligibility is private.

In a synthetic development environment the migration custodian can run
python manage.py commerce_grant_synthetic <role> to grant only command execution
to a dedicated restricted role. The provisioner rejects elevated roles, role
memberships, direct table writes and read access to stored staff session
digests. This grant does not provision the ordinary Django authentication
connection or a genuine commercial command channel. Keep the synthetic grant
out of production.

## Commercial release

Writes and evaluation are gated by existing synthetic catalog settings. Approval
records are marked synthetic. India commercial activation and all international
activation remain closed. Before any commercial flow, approve qualified
market-specific review, independent author and approver identities, verified
evidence and its validity and revocation policy, real serviceability and catalog
data, commerce-specific restricted database command execution and operational
monitoring. Commercial release also requires the existing food, inventory,
recall and identity security gates. Use synthetic inputs in local Swagger.

Production runtime identities should receive only the necessary read privileges
on commerce tables at this checkpoint. Keep migration ownership separate.
Migrations add commerce tables and database guards without backfilling existing
rows. Operational rollback closes synthetic commerce, rolls back to a compatible
application image and retains commerce and existing domain history.

Stage 5B consumes current market and listing approval bindings for synthetic prices and preview. [Stage 5B pricing and promotions](PRICING_AND_PROMOTIONS.md)

The configured launch warehouse uses the current approved market policy for exact PIN coverage. [Stage 5C merchandise quotes](MERCHANDISE_QUOTES.md)
