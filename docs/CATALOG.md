# Stage 3A catalog

The backend owns flat categories, products, independently identifiable SKU
variants, images, publication, and audit. Public reads are under
`/api/v1/catalog/`; MFA-protected staff operations are under
`/api/v1/staff/catalog/`. See [Swagger](http://127.0.0.1:8000/api/v1/docs/)
for operations and request/response schemas.

## Catalog rules

Slugs and SKUs are canonical, immutable, and reserved after archival. Send
weights as decimal strings with at most three fractional digits and a `g`
or `kg` unit, within 1 g to 5 kg. PostgreSQL stores the exact normalized
milligram value. Jar and pouch are supported. A variant's weight and packaging
freeze after first publication. Public product search uses PostgreSQL text
search plus category, exact SKU and normalized weight filters on active
records. Pagination has stable ID tie-breaks and 25 rows per page.

Owners and operators edit drafts and submit them for review. Staff managers
have internal read access. Owners can publish, return, withdraw and archive.
The audit feed is restricted to owners and security auditors. Writes use
`X-CSRFToken` from the staff CSRF route and the current `expected_revision`
for existing records. Product, variant and image edits advance the product
revision. Review freezes edits and checks category, variant, primary image,
copy and provenance. The audit identifies owner self-approval.

Publication binds to the exact approved Stage 3B food-profile version. Commercial
publication stays closed pending explicit release approval. Enable `CATALOG_SYNTHETIC_PUBLICATION=1` only in an
isolated development environment with synthetic records. Public reads remain
anonymous. Catalog visibility makes no checkout, price or stock commitment.
The timing-based account enumeration production release gate remains in effect.
Follow the [food profile workflow](FOOD_PROFILES.md) before submitting a product.

## Images

Upload multipart `file`, `expected_revision`, `alt_text`, optional
`display_order`, and optional `variant_id` to the staff product media
collection. The variant must be active and belong to that product. A product
can have 12 active images across both scopes. Each file is limited to 5 MiB,
16 megapixels, one frame, and decoded JPEG, PNG or WebP. Images are re-encoded
without metadata and assigned opaque storage keys. Remote URLs are unsupported.

Primary images are selected independently for the general gallery and each
variant. A public variant displays its own ordered gallery first and then
the general images. The general primary is the fallback. Archiving a variant
archives its associated images. Withdrawn or archived products and archived
images are unavailable through public delivery. Public bytes and protected
staff previews use `Cache-Control: no-store`.

Local Compose mounts a private `catalog-media` volume at
`/home/kukkuz/catalog-media`. Back it up alongside the catalog database if
it contains data you need to retain. `python manage.py catalog_media_orphans`
reports unreferenced opaque files older than 24 hours. The separate
`--apply` option removes only those files. Files referenced by archived
records remain. Production object storage is deferred.

## Swagger smoke test

In an isolated project, issue a synthetic staff invitation, enroll with a
test authenticator and sign in. Refresh the staff CSRF token. Create a category,
draft product, and variant. Upload a general and a variant image, mark both
as primary, approve a synthetic food profile, then submit and publish with the
approved version ID. Verify the public product and variant galleries,
then withdraw and check that public image delivery returns 404. Keep all
verification credentials and mailbox contents private.
