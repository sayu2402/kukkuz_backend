# Security and operational controls

## Identity and authorization

- Stage 2A keeps `accounts.User` and enables customer-only email authentication. Server-side sessions, CSRF on login and other writes, Redis limits, single-use digested codes, and explicit session revocation apply to the customer endpoints. [Customer authentication controls](CUSTOMER_AUTH.md)
- Stage 2B uses separate staff identities, sessions and roles with mandatory TOTP. Owners control privileged roles and staff managers can delegate operator access only. Preserve the last enrolled, enabled owner under concurrent changes. [Staff access controls](STAFF_AUTH.md)
- **Production release gate.** Address timing-based account enumeration, including eligible-only database and mail work in customer registration and recovery. Verify comparable responses under representative load before public release. [Customer recovery controls](CUSTOMER_AUTH.md#sessions-and-rate-limits)
- Keep Swagger UI, the schema and Swagger assets disabled by default in production. Require an authorized internal ingress before enabling them. Keep live secrets and customer data out of documentation examples. [Documentation access policy](SWAGGER.md#access-policy)
- Authorize every request and object in Django. Use least-privilege roles for catalog, warehouse, support, finance and security administration. Separate permission to approve refunds, dispatch shipments, manage roles and access customer exports. Test direct API access, object ownership and expired credentials.
- Prefer same-origin API routing for each frontend and explicit allowed origins for any cross-origin integration. Use TLS, secure cookie settings, CSRF protection for browser sessions and deny-by-default production settings. Keep private cart and order responses out of shared caches. [Django deployment checklist](https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/)

## Payment, data and infrastructure

- Provision a restricted inventory runtime role separately from the database
  migration custodian. Use the posting routine for balances and movements and
  restrict evidence and inventory reads by staff role and location.
  [Inventory runtime privileges](INVENTORY.md#database-privileges-and-commercial-gates)
- Stage 4B limits reservation mutations to MFA-backed scoped staff commands.
  The cleanup login can only finalize eligible expiry and invalidation in
  PostgreSQL. Customer and guest bindings and quality evidence stay private.
  [Reservation permissions](STOCK_RESERVATIONS.md)

- Use a provider-hosted payment flow where possible. Keep card details outside Kukkuz systems. Verify provider signatures over the required payload, enforce replay protections and reconcile provider and COD settlements. Treat browser redirects as untrusted status signals.
- Keep secrets in an approved secret manager and use scoped credentials per environment and process. Track placeholder names only. Apply least-privilege CI permissions and prefer short-lived deployment credentials. Redact secrets and customer data from output and rotate credentials through a documented procedure. [GitHub Actions secure use](https://docs.github.com/en/actions/reference/security/secure-use)
- Put PostgreSQL and Redis on private networks. Use distinct development volumes and service identities, scoped production access, and separate broker and cache resources where eviction or resource contention can affect delivery. Store durable commerce state in PostgreSQL. Define backup and restore objectives and rehearse restoration.
- Record privileged changes to roles, lot disposition, recall, stock adjustments, refunds, pricing approvals and exports. Include actor, action, resource, timestamp, reason and correlation ID. Restrict and monitor access to audit records. Set retention and access rules with the privacy owner.
- Rate-limit sensitive endpoints, scope upload privileges, validate approved media types and redact structured logs. CI checks dependency locks, image provenance, secrets, test coverage for permissions and concurrent business rules. Production readiness includes incident drills for account compromise, payment disputes and batch recall.

[Stage 4C recall containment and traceability](RECALLS.md)

Commerce writes require a separate owner-only approval policy and synthetic publication settings. Genuine commercial approvals remain gated. [Stage 5A markets and serviceability](MARKETS.md)

Synthetic pricing mutations use a dedicated restricted database command and preserve the existing commercial release gates. [Stage 5B pricing and promotions](PRICING_AND_PROMOTIONS.md)

Quote creation uses CSRF, server-side buyer binding, restricted privileges and bounded retention. [Stage 5C merchandise quotes](MERCHANDISE_QUOTES.md)
