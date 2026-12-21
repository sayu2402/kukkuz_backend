# Staff identity and access

Staff use the `/api/v1/staff/` API. The `staff` Django domain owns its identity,
MFA, sessions and audit records. A staff identity can share an email address with a
customer. Neither identity can sign in as the other, and Django's user groups,
`is_staff` and `is_superuser` do not grant staff API access. Customer sign-in remains
optional for future shopping and checkout. Anonymous browsing, guest carts,
guest checkout and eligible guest payments are delivered in their respective stages.

## Role matrix

| Capability | Owner | Staff manager | Operator | Security auditor |
| --- | --- | --- | --- | --- |
| View own profile, sign out and revoke own sessions | Yes | Yes | Yes | Yes |
| View staff directory | All staff | Operators | — | — |
| Invite, reissue, disable or re-enable identities, and revoke their sessions | All roles | Operators | — | — |
| Assign roles | All roles | Operator only | — | — |
| Read the security audit feed | Yes | — | — | Yes |

Role and enabled-state changes revoke all target sessions and invalidate any
pending enrollment challenge. The service rechecks the actor's live session and
role inside the transaction. Owner-sensitive operations share a PostgreSQL
transaction lock so concurrent requests cannot remove the last enabled,
enrolled owner. Pending invitations do not count toward quorum. These roles
define identity administration only. Later commerce permissions need a
separate business decision.

## Provisioning and authentication

1. Configure `STAFF_MFA_KEY` as a separate 32-byte randomly generated value
   encoded as 64 hexadecimal digits. Keep it in the environment's secret store
   and out of the repository. Staff enrollment and login fail closed if it is
   absent or invalid. Provisioning requires a configured staff mail channel.
2. An authorized operator with backend shell access can run
   `python manage.py invite_first_staff_owner owner@example.invalid` after the
   approved migration. The command issues an invitation through Django mail.
   It can reissue the same initial invitation before enrollment and closes once
   an owner is enrolled. Subsequent provisioning requires an authenticated
   owner or staff manager with the applicable role permission.
3. POST the delivered token to `enrollment/` to obtain an authenticator setup
   secret for manual entry. Confirm through `enrollment/confirm/` with the
   invitation, chosen password and first six-digit TOTP. Invitations expire
   after 24 hours and can be used once. Confirmation returns eight one-time
   recovery codes. Store them offline. The response and the mail token must
   never be copied into logs, URLs or support tickets.
4. Login requires both password and TOTP. The window is 30 seconds with one
   step of clock drift in either direction. PostgreSQL serializes consumption
   per identity and rejects any previously accepted step. Sessions last up to
   eight hours, use a distinct HttpOnly and SameSite Strict cookie scoped to
   the staff API, and use Secure in the production settings. Fetch a fresh CSRF
   token after login. Every staff write, including pre-authentication writes,
   requires CSRF. Use same-origin HTTPS for the staff client.

The database stores a public random nonce per MFA enrollment. The service
derives separate TOTP seeds using HMAC-SHA-256 and the separately managed key.
PostgreSQL stores only keyed digests of invitation tokens, recovery codes and
staff session tokens. Protect both the MFA key and Django's signing secret.
A key replacement requires a managed reenrollment procedure. The TOTP
implementation follows RFC 6238, and verification is rate-limited independently
of customer authentication. Redis failure prevents protected credential
verification and throttled writes. [RFC 6238](https://www.rfc-editor.org/rfc/rfc6238)
· [NIST authenticator guidance](https://pages.nist.gov/800-63-4/sp800-63b/authenticators/)

## Recovery and audit

POST the staff email, current password and an unused recovery code to
`mfa/recover/`. The code is consumed and existing staff sessions are revoked.
Use the returned challenge and new setup secret to confirm through
`enrollment/confirm/` within ten minutes. The current password and a valid
new TOTP are required. Confirmation replaces the old factor and recovery codes
and revokes any sessions issued in the interim. The old factor can still
authenticate until replacement if recovery expires or is abandoned. Recovery
does not create a session. Operators need a separately approved, verified
emergency procedure for loss of both the authenticator and recovery codes
or for loss of the service key. There is no email-only MFA bypass.

The audit feed records login and recovery outcomes, invitations, enrollments,
role and access changes, and session revocation. Records contain time, event
type and, where verified, actor and subject IDs. Role and access changes include
previous and new values. Passwords, codes, seeds, cookie values and request
bodies are excluded. Define audit retention and production mail delivery before
public deployment. The local development mailbox is private and for synthetic
addresses only.

## API contract

Staff routes use the common JSON envelope and business error handler.
`identities/` and `audit/` return `data.results`, `count`, `next` and
`previous`. Login, logout, revocation and invitation reissue return bodyless
`204`. The authoritative schema declares the staff cookie, CSRF header,
retry and cookie headers, and operation-specific response shapes.
[API conventions](API_CONTRACTS.md#business-api-responses)
