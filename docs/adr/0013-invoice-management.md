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

### Additions in 0.3.0 (decided by the Product Owner on 2026-12-05)

6. **Due date:** a fifth field role **Due date** (date; created as "Zahlungsziel"), mapped or created like the others. The list shows it in a column "Due on" with a status text (Overdue, Due today), not by colour alone. Due states: none, upcoming, today, overdue, paid. A paid invoice is never overdue; an unpaid one is overdue from the day after the due date. "Today" is the user's calendar day, sent by the browser (default: UTC). Filter: All, Overdue, Due today, Not yet due, No due date. Sorting by due date (earliest first, without one last).
7. **Paging:** server-side, 25, 50 or 100 per page (default 25, remembered in the browser). Filters and sorting apply to all of the user's invoices before paging, with a stable order (date, instance, Paperless ID). A page beyond the end returns the last page.
8. **Sum of open invoices:** computed on the server with `Decimal` over all filtered invoices (not only the page), one line per currency, never converted. Credits (negative amounts) are subtracted. An amount without a currency counts in the default currency of the Amount field (else EUR). An empty Paid field counts as open. Open invoices without an amount are counted and shown, never taken as zero. Reminders and duplicate claims are not recognised: a reminder with its own amount counts as a separate invoice (choose the invoice document types accordingly).
9. **Instance shown only when needed:** the instance column and filter appear only when the user has more than one connection with invoices configured; the edit page then also hides the instance name.

### Additions in 0.4.0 (decided by the Product Owner on 2026-12-05)

10. **Bulk paid status:** "Mark as paid" / "Mark as open" for several invoices. Only the field **Paid** changes. **Paid on** and all other fields stay as they are, as in single editing.
    - **Selection:**
      - checkboxes per row; they are kept across pages, and a filter change clears them;
      - "Select this page" is the header checkbox, which can show a partial selection;
      - "Select all N filtered invoices" (N from the server) lets single invoices be deselected again.
    - **Confirmation:** a dialog states the action, the count, the scope and that Paperless-ngx is written.
    - **Frozen list:** the server resolves the selection against the user's own invoice cache only (typed-in or foreign IDs never count). The confirmed count must match the resolved list (`selection_changed` otherwise), so nothing that appeared meanwhile is changed. The confirmed list is stored as items of an operation. At most 1,000 invoices per operation, and one running operation per user.
    - **Processing:** a worker job (no new infrastructure) works through the items one at a time.
      - For each invoice it checks access again (own connection, invoice still in the own cache), reads the document and writes all custom fields back with only Paid changed.
      - An invoice already in the target state counts as "unchanged". That makes a repeated run, or a retry after a timeout whose write succeeded, harmless.
      - Each result is stored at once, so a restarted worker continues with the pending ones.
    - **Result:** shows updated / unchanged / failed counts and a reason per failed invoice. Failures are never reported as success. "Retry the failed ones" starts a new operation with those that are still accessible. One audit event per operation records the counts.
    - **Limits:** sequential processing (about two Paperless-ngx requests per invoice) is easy on Paperless-ngx but takes a while for hundreds of invoices; the UI shows the progress. Paperless-ngx `bulk_edit` was not used because it reports no result per document.

11. **Personal list columns:** "Adjust view" shows, hides and reorders the columns.
    - **Choice:** only the fixed invoice columns (title, correspondent, document type, date, amount, due date, status, payment method, paid on, instance). They mean the same on every instance, so no instance-specific custom field ID or name is stored. Other custom fields are not offered (decided by the PO).
    - **Mandatory:** the title must stay (it opens the invoice). The selection checkbox is not a column and is always shown.
    - **Storage:** per user on the server, in `users.preferences` (migration 0024), so the choice survives a reload and a new sign-in. Users change only their own (`/api/v1/invoices/view`). Values are validated against the fixed list, and unknown stored entries are dropped when read. "Restore default" removes the entry.
    - **Instance column:** offered and shown only with more than one instance (rule from 0.3.0).
    - **Interaction with sorting:** hiding "Due on" also switches the sorting back to date. Filters and the open sum work for hidden columns too.

DIGARTA reads the user's cached invoices in one query and filters, sums and pages them in the application, because the configured field IDs differ per instance. The cache is bounded (10,000 per connection), and only one page goes to the browser.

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

## Addendum 0.9.0: remembered status filter

- The last chosen status filter of the invoice list (`all`, `open`, `paid`) is stored per user in `users.preferences` under `invoice_status`, next to the column choice (0.4.0). No migration is needed.
- `GET /api/v1/invoices/view` returns it as `status`; `PUT /api/v1/invoices/view/status` stores it for the signed-in user only (no user ID is accepted, CSRF as for every write). Choosing "all" is the reset and is stored too.
- The write is one atomic JSONB merge, so a parallel column change of the same user is not lost.
- New users, and unknown or invalid stored values (for example from a later version), get `all`, the list's previous default. The frontend checks the value again before using it.
- The list waits for the stored value before it loads, so it is not requested twice.
- The invoice list has no filter URL parameters. Should they be added later, an explicit URL filter wins over the stored value and is not stored.
