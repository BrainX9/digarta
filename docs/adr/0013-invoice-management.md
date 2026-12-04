# ADR-0013: Invoice management

- Status: accepted (Product Owner, 2026-12-04)
- Date: 2026-12-04
- Deciders: Product Owner

## Context

Version 0.2.0 adds an invoice area (epic #47): users see invoices, reminders and similar documents from Paperless-ngx, filter them and record payment details. This is the first way DIGARTA **writes to Paperless-ngx outside the export workflow** (ADR-0007), and it works on documents that were not uploaded through DIGARTA.

## Decision

Decided by the Product Owner on 2026-12-04:

1. **Configuration per Paperless-ngx instance, by admins** (IDs differ between instances):
   - the invoice document types (for example Rechnung, Mahnung);
   - whether only open or all invoices are fetched;
   - four custom fields: **Paid** (boolean), **Payment method** (select), **Amount** (monetary) and **Paid on** (date).
   - Each field is either an existing field chosen by ID, or created with a button through the Paperless-ngx API **with the admin's own connection** to that instance. Without a connection, or with 403, the UI shows an error code and does nothing else.
   - Created fields get defaults: Payment method has the options Überweisung, Lastschrift, Karte, PayPal and Bar, which are maintained in Paperless-ngx afterwards; Amount has the default currency EUR.
2. **Visibility:** every user sees and edits invoices only through **their own connection** (their token, ADR-0011). DIGARTA never extends Paperless-ngx permissions. Admins do not see other users' invoices.
3. **Local cache with sync:**
   - invoices are cached per connection, with a sync button and a periodic sync like the metadata cache (#27);
   - the lists are read page by page, built by DIGARTA itself (no `next` links), with limits, and replaced atomically;
   - sync runs as a worker job;
   - one list over all of a user's connections, with an instance column and filter.
4. **Editing:**
   - **at the top:** the four invoice fields and the correspondent;
   - **below:** all other custom fields of the document; everything is editable;
   - **Save** writes to Paperless-ngx; **Cancel** discards;
   - **Paid = yes does not fill in Paid on** automatically;
   - writing happens synchronously in the request, because the user waits for the result and needs the conflict answer at once;
   - no AI takes part: only the explicit Save writes.
5. **Not exported yet:** documents only in DIGARTA do not appear; their invoice fields are set during review with the normal custom-field editing (#28).

## Paperless-ngx API behaviour (verified against Paperless-ngx 3.5.1, API version 10)

- `POST /api/custom_fields/` creates fields:
  - `boolean` and `date` without `extra_data`;
  - `select` with `extra_data.select_options: [{"label": …}]`; Paperless-ngx assigns option IDs;
  - `monetary` with `extra_data.default_currency: "EUR"`.
- `GET /api/documents/?document_type__id__in=…` filters by type.
  - **Open** invoices: `custom_field_query=["OR",[[paid,"exact",false],[paid,"exists",false],[paid,"isnull",true]]]`, because a document without the field, or with an empty value, counts as open.
  - `fields=` limits the response.
- `PATCH /api/documents/{id}/` with `custom_fields` **replaces the whole list**: fields not sent are removed. DIGARTA therefore always sends every field of the document, changed or not.
- Monetary values must have two decimals with an optional currency code (`EUR12.50`); `12,50` is refused with 400. DIGARTA validates before sending.
- Paperless-ngx has **no conditional update** (`If-Unmodified-Since` is ignored). DIGARTA loads the document again right before saving and compares `modified` with the value the user's edit started from. If they differ, nothing is written; the UI reports the conflict and offers to reload. A change in the short moment between this check and the write cannot be detected; that risk is accepted.

## Security

- All calls go through `digarta.outbound` (SSRF protection, pinned address, no redirects, time and size limits).
- Paperless-ngx data is untrusted: names, values, select options and currency formats are validated, and lengths are limited.
- **Audit:** `invoice.update` (document ID, instance, which fields changed) and `invoice.settings.update` / `invoice.field.create`. Amounts and content are never logged.

## Consequences

- A new write path to Paperless-ngx with its own tests against a simulated server, plus one check against the real API (above).
- Admins need a connection of their own to an instance to create fields there.
- The conflict check narrows lost updates to a very short race window.

## Alternatives considered

- **Live queries instead of a cache:** slower, with limited filters.
- **`bulk_edit` with `modify_custom_fields`:** keeps other fields, but cannot change the correspondent in the same call, and has no per-document result. PATCH with the complete list is simpler to verify.
- **Writing through a worker job:** the user would not see a conflict right away.
