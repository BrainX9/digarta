# Rules and automation

DIGARTA can learn from your corrections and run configured automations (0.7.0).

## Learned rules

### How a rule is created

1. Correct a suggestion in the metadata editor (or let the chat apply a change) and save it.
2. DIGARTA shows **"Remember as rule?"** with a proposal, for example:

   > **If** correspondent is Musterfirma **then** document type Invoice; tags Business

3. Choose **Review and save** to change conditions, consequences or the privacy class, then **Save rule**. Choose **No, thanks** to drop the proposal. Nothing is stored unless you confirm.

Rules never come from the text of a document or from an AI answer.

### Conditions and consequences

| Conditions (all must hold) | Consequences |
|---|---|
| Correspondent is … | Set correspondent |
| Document type is … | Set document type |
| Title or file name contains a keyword | Add tags |
| Text contains a keyword | Set a custom field (select, yes/no, …) |
| E-mail sender is `name@example.org` or `@example.org` | Mark or unmark as task |

Keywords are plain text; upper and lower case do not matter.

### What happens with the next document

- When a suggestion is made (by an AI model or with **Suggestion from rules**), DIGARTA applies all matching rules itself. A rule value replaces the AI's value for the same field.
- If several rules apply, tags are combined. For other fields the rule with more conditions wins; if equally specific rules disagree, the field is left empty and marked as **rule conflict**: you decide.
- The editor shows next to each field where its value came from (AI, rule, chat, file name).
- **Check rules** in the document shows what would apply, without changing anything.
- Rules never approve or transfer a document.

### Examples

| Goal | Rule |
|---|---|
| Everything from the energy supplier is an invoice | If correspondent is *Stadtwerke* then document type *Invoice* |
| Reminders from the bank need an action | If correspondent is *Musterbank* and text contains *Mahnung* then document type *Reminder*; mark as task |
| Mails from a domain go to the business tag | If e-mail sender is *@example.org* then tags *Business* |

### Managing rules

The page **Rules** lists your rules with their use count. You can search and filter them (active, disabled, stale), edit, disable, delete and reclassify them. A rule whose tag, correspondent or field no longer exists in Paperless-ngx is marked **stale** and not applied until you fix it.

### Privacy

A rule gets the privacy class of the document it was learned from. AI models only see rules they are allowed to see for both the rule and the document (ADR-0014), and only as names and IDs, never your keywords. Lowering a rule's protection needs a confirmation.

## Automations

Automations are rules you set up on purpose under **Rules → Automations**. They act only on your own **new** uploads, never on existing documents.

### Conditions

| Condition | Example |
|---|---|
| Way in | uploaded through the API (Apple Shortcuts) or the web interface |
| API key | the key named "Scanner" (only your own keys; the secret is never stored in a rule) |
| File kind | PDF or e-mail |
| Keyword in title or text, e-mail sender | as for learned rules; decided after text recognition |

### Actions

- **Privacy class**: if several automations match, the strictest class wins.
- **Paperless-ngx instance** and **metadata** (correspondent, document type, tags, fields, task).
- **Suggestion**: none, from your learned rules (no AI), or with an AI model you choose. The privacy class still decides whether the model may see the document; if it may not, nothing is sent and no other model is used.
- **Approve automatically**: only if the suggestion is fully valid, has no rule conflicts and sets correspondent and document type; optionally only for some document types.
- **Transfer automatically** after every valid approval.

Approval and transfer are separate: an automatically approved revision is transferred only if the transfer switch is on too.

### Permission

Lowering the privacy class, automatic AI, automatic approval and automatic transfer need the permission **automation allowed**, which an administrator sets under **Administration → Users**. Without it, automations can still set metadata, raise the class and make suggestions from rules.

### Examples

| Goal | Conditions | Actions |
|---|---|---|
| Scans from the office scanner are less sensitive and get a local AI suggestion | API key "Scanner" | class 2, suggestion with the local model |
| Payslips always stay strictly protected | text contains "Lohnabrechnung" | class 1 |
| Utility bills go through without clicks | API key "Scanner", text contains "Stadtwerke" | instance "Home", suggestion with the local model, approve automatically for "Invoice", transfer automatically |

A rule that depends on the content can change a document's class based on its text: whoever writes the text could influence it. The editor warns about this.

### Testing

**Test** under the list shows for one of your documents which automations match, which class it would get, which model would be asked (and whether it may see the document), and whether it would be approved and transferred. Nothing is changed and nothing is sent.

### What happens, step by step

1. **Upload:** rules that depend only on the way in, API key or file kind may set the privacy class at once.
2. **After text recognition:** all rules are checked again, now with the text; the strictest class is set; the suggestion starts.
3. **Suggestion:** with the chosen AI model (only if the class allows it; otherwise the automation stops and nothing is sent) or from your learned rules. The automation's metadata is added on top.
4. **Approval:** automatically only if switched on and the suggestion is complete; otherwise the document waits for you in "Review required".
5. **Transfer:** automatically only if switched on, after a valid approval (automatic or yours).

The document page shows this log under **Automation**, with the reason whenever a step was skipped or stopped. A failed AI call stops the automation; retrying it by hand does not start the automation again.

## Default tag (administrators)

Under **Administration → Paperless-ngx instances → Default tag** an administrator can give every transfer to an instance an extra tag, for example "DIGARTA". If it does not exist, DIGARTA creates it at the first transfer, without owner (visible to everyone) and without automatic matching. If it cannot be created (missing permission) or the name exists several times, the transfer stops before anything is uploaded; after fixing it, retry the document.
