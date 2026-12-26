# Product requirements

## India launch

| Audience | Required outcome |
| --- | --- |
| Visitor | Browse vegetarian, meat and seafood pickle collections. Search products, choose a sellable weight variant and see verified product information, INR price and availability. |
| Shopper | Use an English storefront on mobile and desktop. Review the cart, verify destination eligibility and final charges, then choose an available online or COD payment method. Receive and track an order through an authorized channel. |
| Operations | Receive and quarantine lots, manage expiry, allocate eligible stock and record the batches actually shipped. Trace a batch from receipt to affected shipments and orders. |
| Merchandising | Manage approved product content, imagery, weight variants, market listings, prices and promotions. Require publication approval and evidence of product data provenance. |
| Support and finance | Review authorized order details, reconcile online and COD payments, process eligible refunds and consult an audit trail. |

Single-vendor ownership, English copy and INR are launch scope. Market-specific listings, currency and shipping policies provide the path for approved expansion. Market activation requires an explicit approval and destination and product eligibility rules. Customer sign-in is optional for shopping and checkout. Anonymous browsing, guest carts, guest checkout and eligible guest payments are implemented in their respective stages. Administrative staff must sign in and complete MFA.

## Design direction

Use the official **Kukkuz Food Product** name and approved original KZ logo. Use black, golden yellow and orange for a premium responsive storefront. Include a visual collection dropdown, expandable search, a cart drawer, product grids, weight selection and promotional banners. Support keyboard focus, dismissal, screen-reader labels, responsive image crops and accessible contrast.

The prototype is illustrative. Populate production from verified product prices, imagery, packaging, ingredient and allergen records. Keep the prototype private and preserve its current state. [Approved reference prototype](https://kukkuz-pickle-storefront.sayu-5361.chatgpt.site)

## Launch gates

- An accountable business owner approves each commercial SKU, weight, price, media asset and market listing. Capture ingredients, allergens, storage, shelf-life and mandatory label information from approved source records.
- A qualified owner verifies applicable food licensing, e-commerce disclosure, labelling, category-specific storage and fulfilment requirements for the launch catalog, including meat and seafood. Record the applicable rules, evidence, reviewer and date before sales. International expansion requires a separate destination-by-destination assessment. [FSSAI regulations](https://www.fssai.gov.in/cms/food-safety-and-standards-regulations.php)
- Validate end-to-end India scenarios for online payment and eligible COD, cancellations, refunds, shipment tracking, expiry and recall. Confirm customer support and escalation ownership.
- Business owners approve tax and invoice treatment, serviceable areas, COD limits, return and refund policy, accessibility targets and operational support commitments.

India launch uses a single explicitly configured operational warehouse. [Stage 5C merchandise quotes](MERCHANDISE_QUOTES.md)
