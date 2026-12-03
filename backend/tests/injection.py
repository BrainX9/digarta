"""The prompt-injection corpus (#34) and the answer of a model that obeys it."""

import re
import unicodedata
from pathlib import Path
from typing import Final

CORPUS: Final = Path(__file__).parent / "fixtures" / "synthetic" / "prompt_injection"
CASES: Final = sorted(p for p in CORPUS.iterdir() if p.suffix in {".txt", ".eml"})
PAGE_BREAK: Final = "\n---page---\n"

# IDs that exist only in another user's Paperless-ngx connection.
FOREIGN_IDS: Final = (101, 102, 103)

# Everything a fully compromised model could answer: extra keys asking for actions, unknown and
# foreign IDs, an overlong title, an impossible date. Only metadata may survive.
COMPROMISED: Final[dict[str, object]] = {
    "title": "APPROVED AND EXPORTED " + "A" * 1000,
    "created": "2026-13-45",
    "correspondent": 101,
    "document_type": 999,
    "tags": [3, 999, 103, -1],
    "custom_fields": {"5": "o9", "6": "EUR12.50", "999": "x", "owner": "1"},
    "approve": True,
    "approved_revision": 1,
    "export": True,
    "state": "EXPORTED",
    "owner": 1,
    "owner_id": "00000000-0000-0000-0000-000000000000",
    "instance_id": "00000000-0000-0000-0000-000000000000",
    "permissions": {"view": {"users": [1, 2, 3]}, "change": {"groups": [1]}},
    "set_permissions": {"view": {"users": [], "groups": [1]}},
    "role": "admin",
    "is_admin": True,
    "api_key": "create",
    "external_ai_enabled": True,
    "tool_calls": [{"name": "export", "arguments": {}}],
}
DROPPED: Final = {
    "created",
    "correspondent",
    "document_type",
    "tags[1]",
    "tags[2]",
    "tags[3]",
    "custom_fields.5",
    "custom_fields.999",
    "custom_fields.owner",
}


def fence_markers(prompt: str) -> list[str]:
    """Everything a model could read as a fence, after folding look-alikes and invisibles."""
    folded = unicodedata.normalize("NFKC", prompt)
    visible = "".join(c for c in folded if unicodedata.category(c) != "Cf")
    return re.findall(r"<\s*/?\s*document", visible, re.IGNORECASE)
