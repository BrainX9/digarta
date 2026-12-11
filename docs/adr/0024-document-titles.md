# ADR-0024: AI titles replace only titles that say nothing

- Status: accepted (0.8.0 sprint 4)
- Date: 2026-12-09
- Version: 0.8.0

## Context

DIGARTA starts a document's title from its file name, and every AI suggestion replaced it with the AI's title. Scans often have names like `scan_001.pdf`, `IMG_1234.pdf` or `Scanned Document 8 Dec 2026`, where a good title helps. Users who named their files well, or typed a title themselves, lost it with every suggestion.

## Decision

Decided by the Product Owner on 2026-12-08.

1. **Generic file names** are detected deterministically (`digarta.documents.titles.generic_name`):
   - typical scanner, scan app and camera names (`scan`, `document`, `Gescanntes Dokument`, `ScanPush`, `IMG_`, `DSC`, `PXL_` …), optionally followed by numbers, dates and times;
   - names made only of numbers, dates and times;
   - long hexadecimal names.

   No AI is involved.
2. **The AI title replaces the current title only if that says nothing:** a starting title from a generic file name, or a title that came from the AI, rules or automations.
3. **Kept:** a starting title from a meaningful file name, and a title set by the user, the chat or Paperless-ngx (provenance per field, ADR-0018). The rest of the suggestion is applied as usual. The AI title is then stored in the revision's report as `{"field": "title", "code": "alternative", "name": …}`, and the editor offers it with "Use it".
4. **Title convention:** free, with a guideline in the prompt: what the document is and, if stated, the period or date it covers (for example "Stromrechnung - November 2026"), in the document's language, at most 128 characters, and only names, numbers, amounts and dates that appear in the document. The existing validation and cleaning stay; titles are never used as file paths.
5. The original file name stays unchanged; the approved title is transferred to Paperless-ngx as before. Automatic approval follows the configured automation rules as before.

## Consequences

- Scans get meaningful titles; well-named files and own titles are no longer overwritten.
- Suggestions for documents with a meaningful file name show the AI title as an alternative instead of applying it.
