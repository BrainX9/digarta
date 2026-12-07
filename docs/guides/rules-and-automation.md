# Rules and automation

DIGARTA can learn from your corrections (0.7.0). Automation rules follow in the same version and will be described here as well.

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
