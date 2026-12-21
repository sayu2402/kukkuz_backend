# Customer identity and authentication

Stage 2A exposes customer-only authentication at `/api/v1/auth/`. The existing `accounts.User` table and application label are retained. Email is the customer login identifier. Customer registration allocates an internal username and canonicalizes ASCII email by trimming and lowercasing. PostgreSQL enforces nonempty canonical email and a unique index on `lower(email)`. `is_active` remains the administrative enable/disable flag. `email_verified_at` records verified ownership independently. `date_joined`, `last_login`, and `profile_updated_at` record basic lifecycle metadata.

The additive accounts migration stops if existing rows have missing, malformed, noncanonical, or duplicate email identities. It preserves existing user IDs, passwords, privileges, and migration history. Review and explicitly reconcile affected addresses before retrying on a populated installation.

## Requests and responses

All request bodies are JSON. All mutations require the `X-CSRFToken` header and the corresponding CSRF cookie, including signup, login, and recovery. Responses are marked `Cache-Control: no-store`.

| Method and suffix | JSON request | Successful response |
| --- | --- | --- |
| `GET csrf/` | — | `200` with `data.csrf_token` and a CSRF cookie |
| `POST register/` | `email`, `password`, optional `first_name` and `last_name` | Generic `202` |
| `POST verify-email/` | `token`, signup `password` | `204` |
| `POST resend-verification/` | `email` | Generic `202` |
| `POST login/` | `email`, `password` | `204` with a rotated session cookie |
| `POST logout/` | — | `204`, current session ended |
| `GET me/` | — | `200` with the signed-in customer's profile in `data` |
| `PATCH me/` | `first_name` and/or `last_name` | `200` with the updated profile in `data` |
| `POST change-password/` | `current_password`, `new_password` | `204`, all customer sessions revoked |
| `POST forgot-password/` | `email` | Generic `202` |
| `POST reset-password/` | `token`, `new_password` | `204`, all customer sessions revoked |
| `POST sessions/revoke/` | — | `204`, all customer sessions revoked |

Example signup request body:

```json
{
  "email": "sample@example.invalid",
  "password": "<customer-chosen password>",
  "first_name": "Sample"
}
```

Registration, resend, and forgot-password use the envelope message “If this
request is eligible, check your email.” with empty `data` and `errors`. All six
`204` responses remain bodyless. Invalid input is `400`. Invalid credentials,
missing customer sessions, and failed CSRF checks return a generic `403`.
Throttling returns `429` with `Retry-After`, and a Redis limiter failure returns
a generic `503`. An invalid, expired, or reused token receives the same `400`
`non_field_errors` message. A password reset with a valid token can return
password validation errors. [Envelope examples and exceptions](API_CONTRACTS.md#business-api-responses)

## Verification and recovery

Registration creates an unverified customer. The email contains a random 256-bit URL-safe code. Verification requires the emailed code and the signup password, which prevents an unsolicited message from activating credentials chosen by someone else. A pending customer can recover through a reset email, choose a fresh password, and verify using a fresh code. Verified and active customers can sign in. Staff, superusers, inactive accounts, and unverified accounts cannot sign in through the customer endpoint.

Django stores only purpose-bound, keyed token digests. Verification expires after 24 hours and reset after 30 minutes. A successful consume and its user update occur in the same transaction. The user-row lock serializes consumption and issuance per user. After a 60-second delivery cooldown, a resend replaces the previous code. Reset and password change invalidate pending codes. Requests put codes in JSON bodies so they stay out of URL logs. [OWASP recovery guidance](https://cheatsheetseries.owasp.org/cheatsheets/Forgot_Password_Cheat_Sheet.html)

## Sessions and rate limits

Django stores sessions in PostgreSQL. A successful login rotates the session identifier and the CSRF token. Customer sessions expire at a fixed deadline 12 hours after login. The same-origin frontend should refetch the masked CSRF token following login or logout and include cookies and the header in subsequent mutations.

Logout deletes the current server-side session. Changing or resetting a password, or explicitly revoking sessions, increments the customer's server-side session generation so old customer sessions cannot authorize further customer requests. Password changes also invalidate Django's session authentication hash. Revocation increments the generation for the account and flushes the current browser session. Other revoked rows remain until their normal expiration or routine expired-session cleanup. Customer-account operations use the customer authenticator and permission. Future anonymous shopping and guest checkout use their own authorization policies. `me/` selects its object from the session and accepts changes only to names. [Django sessions](https://docs.djangoproject.com/en/5.2/topics/http/sessions/) · [Django CSRF](https://docs.djangoproject.com/en/5.2/howto/csrf/)

Redis uses atomic fixed-window counters with a 15-minute TTL. Rate-limited operations permit up to 60 requests per direct peer address and, where an email or customer identity applies, eight requests per identity per operation. Identity keys are keyed digests. Client-supplied forwarded-address headers are ignored. Signing in uses Django password hashing and new passwords use the configured validators. Audit rows carry event type, timestamp, and an optional user foreign key. They contain no passwords, raw email input, sessions, or codes.

Production requires HTTPS, Secure and HttpOnly session cookies, host and origin allowlists, and trusted proxy configuration. The default settings use Secure cookies, SameSite Lax, host-only cookies, no additional trusted origins, and a disabled mail delivery backend. The local settings permit loopback HTTP and use a private file mailbox. Before public deployment, configure a reviewed mail delivery workflow, trusted TLS termination, shared protected Redis, and abuse monitoring suited to the real proxy topology. The local fixed-window counters can temporarily throttle real customers whose addresses or emails are targeted. Generic responses avoid explicit account disclosure. Eligible requests perform additional database work and deliver mail synchronously after commit. Resolve those timing differences in the production delivery design and verify enumeration resistance under representative load.

## Local testing and schema handoff

From the backend checkout, use the Compose file list appropriate for your installation. The current installation uses the existing-data overlay:

```powershell
$compose = @('-p','kukkuz-foundation','-f','compose.yaml','-f','compose.existing-data.yaml')
docker compose @compose exec -T api python manage.py test
docker compose @compose exec -T api python manage.py makemigrations --check --dry-run
docker compose @compose exec -T api python manage.py migrate --check
```

For a manual verification or reset, get the CSRF token, make a request with the cookie and token header, and read the resulting message from the API container's private file mailbox. Copy the mailbox into an ignored local folder and open the message locally. Avoid printing mailbox contents in terminals or putting them in issue reports.

```powershell
New-Item -ItemType Directory -Force .local-mail
docker compose @compose cp api:/home/kukkuz/customer-mail/. .local-mail
```

The mailbox is container-local and messages are for synthetic development accounts. Automated tests use Django's in-memory email backend and a separate PostgreSQL test database. Rate-limit tests use isolated keys that expire in Redis. Stage 2A neither connects an external provider nor introduces staff authentication or frontend flows.

Regenerate the authoritative backend contract using Django and compare it to `openapi.yaml`. After backend review, the frontend maintainer can synchronize the exact approved artifact and digest from the frontend checkout:

```powershell
$schema = (Resolve-Path '../backend/openapi.yaml').Path
$digest = (Get-FileHash -LiteralPath $schema -Algorithm SHA256).Hash.ToLowerInvariant()
pnpm contract:sync $schema $digest
pnpm contract:check
```

The handoff includes customer authentication routes and their Stage 2A.1
envelopes. Health and readiness retain their original response bodies.
