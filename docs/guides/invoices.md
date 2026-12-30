# Invoices

DIGARTA lists invoices from Paperless-ngx, sums the open ones and lets users record payments. Every user sees only what their own Paperless-ngx connection may see. This guide covers the configuration by admins and the invoice page. Decisions: ADR-0013, ADR-0025.

## Configuration (admins)

*Administration → Invoices and tasks*, per Paperless-ngx instance. The lists use the admin's own connection to that instance, so connect your own token first (*Paperless* page).

- **Document types that count as invoices**, for example "Rechnung" and "Mahnung". Optional since 0.10.0.
- **Invoice field (yes/no)**, optional (0.10.0): a boolean custom field in Paperless-ngx that marks invoices regardless of their type. Create it in Paperless-ngx with any name (for example "Zahlungsaufforderung") and choose it here. DIGARTA does not create this field.
- **Fetch open invoices only**: leaves out invoices whose Paid field is yes.
- **Paid, Payment method, Amount, Paid on, Due date**: the custom fields DIGARTA reads and writes. "Create in Paperless" creates them with default names.
- **Task**: the yes/no field that marks documents needing an action (see the task list).

### Which documents are invoices

| Document type chosen | Invoice field | Invoice? |
| --- | --- | --- |
| yes | any value or none | yes |
| no | yes | yes |
| no | no | no |
| no | empty, or not on the document | no |

A document that matches both rules is listed once. Without an invoice field, invoices are recognised by type only, as before 0.10.0.

### When something changes in Paperless-ngx

- **Field renamed:** nothing to do; DIGARTA stores the field ID.
- **Field deleted, or type changed:** the settings show a warning at the field. Until another field is chosen, invoices are recognised by type only, and the sync keeps working.
- **Field value changed:** the next sync (periodic, or *Sync with Paperless* on the invoice page) shows the new state. A document set to "no" leaves the list; its payment fields stay unchanged in Paperless-ngx.
- **New field:** a user's sync uses it once that user's metadata is refreshed (periodically, or *Save and check* on the Paperless page).

## The invoice page

Clicking an invoice title opens the invoice page:

- **Invoice details** (correspondent, Paid, Payment method, Amount, Paid on, Due date, all other custom fields), saved to Paperless-ngx with *Save*.
- **The document** from Paperless-ngx: every page, zoom, and full screen where the browser supports it. From 1280 px wide the two stand side by side; on smaller screens the document follows the details.

DIGARTA loads the document with the user's own connection and does not store it. If admins set the preview to *Link only* (*Administration → Invoices and tasks*, task preview), the page shows only *Open in Paperless-ngx*. Documents without a PDF in Paperless-ngx, and documents over 64 MB, are opened in Paperless-ngx.
