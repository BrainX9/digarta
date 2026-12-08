"""The document state machine of ADR-0003 as one pure function (no database, no I/O)."""

from enum import StrEnum
from types import MappingProxyType
from typing import Final

from digarta.ingestion.models import DocumentState

S = DocumentState


class Stage(StrEnum):
    """Processing stage a failure belongs to; a retry re-enters this stage."""

    OCR = "ocr"
    AI = "ai"
    EXPORT = "export"


class ErrorCode(StrEnum):
    """Why a document failed; shown to the user, never contains document content."""

    ORIGINAL_MODIFIED = "original_modified"
    PROCESSING_FAILED = "processing_failed"
    PROCESSING_TIMEOUT = "processing_timeout"
    PROCESSING_INTERRUPTED = "processing_interrupted"
    PROCESSING_RESOURCE_LIMIT = "processing_resource_limit"
    PDF_ENCRYPTED = "pdf_encrypted"
    PDF_INVALID = "pdf_invalid"
    TOO_MANY_PAGES = "too_many_pages"
    EMAIL_INVALID = "email_invalid"
    EMAIL_TOO_COMPLEX = "email_too_complex"
    # Export to Paperless-ngx (#29, ADR-0007)
    PAPERLESS_REJECTED = "paperless_rejected"  # refused the upload: definitely not stored
    PAPERLESS_UNAVAILABLE = "paperless_unavailable"  # not reached: nothing was sent
    PAPERLESS_CONSUMPTION_FAILED = "paperless_consumption_failed"
    EXPORT_STALLED = "export_stalled"  # no result from Paperless-ngx for too long
    NOT_CONNECTED = "not_connected"
    # Default tag of the instance (0.7.0, ADR-0020): nothing was uploaded
    DEFAULT_TAG_FORBIDDEN = "default_tag_forbidden"  # missing and may not be created
    DEFAULT_TAG_AMBIGUOUS = "default_tag_ambiguous"  # several tags of that name
    DEFAULT_TAG_INVALID = "default_tag_invalid"  # the configured name is empty
    # AI suggestions (#32, ADR-0008)
    AI_UNAVAILABLE = "ai_unavailable"  # provider unreachable, blocked or disabled
    AI_TIMEOUT = "ai_timeout"
    AI_REJECTED = "ai_rejected"  # key, model or request refused by the provider
    AI_INVALID_OUTPUT = "ai_invalid_output"  # no usable JSON
    AI_OUTPUT_TRUNCATED = "ai_output_truncated"  # output limit reached (0.5.1)
    AI_PRIVACY_BLOCKED = "ai_privacy_blocked"  # model not allowed for the privacy class (0.5.0)
    TOKEN_UNREADABLE = "token_unreadable"  # noqa: S105  # nosec B105 - an error code


class InvalidTransitionError(ValueError):
    def __init__(self, current: DocumentState, target: DocumentState) -> None:
        super().__init__(f"transition {current.value} -> {target.value} is not allowed")
        self.current = current
        self.target = target


# Allowed transitions, exactly as in ADR-0003. FAILED is handled by ``RETRY_TARGETS``.
TRANSITIONS: Final = MappingProxyType(
    {
        S.RECEIVED: frozenset({S.OCR_PENDING, S.FAILED, S.DISCARDED}),
        S.OCR_PENDING: frozenset({S.OCR_PROCESSING, S.DISCARDED}),
        S.OCR_PROCESSING: frozenset({S.READY_FOR_ANALYSIS, S.FAILED}),
        S.READY_FOR_ANALYSIS: frozenset({S.AI_PROCESSING, S.REVIEW_REQUIRED, S.DISCARDED}),
        S.AI_PROCESSING: frozenset({S.REVIEW_REQUIRED, S.FAILED}),
        S.REVIEW_REQUIRED: frozenset({S.AI_PROCESSING, S.APPROVED, S.DISCARDED}),
        S.APPROVED: frozenset({S.EXPORTING, S.REVIEW_REQUIRED}),
        S.EXPORTING: frozenset({S.EXPORT_VERIFYING, S.RECONCILING, S.FAILED}),
        S.EXPORT_VERIFYING: frozenset({S.COMPLETED, S.RECONCILING, S.FAILED}),
        S.RECONCILING: frozenset({S.EXPORT_VERIFYING, S.COMPLETED, S.APPROVED, S.FAILED}),
        S.FAILED: frozenset({S.DISCARDED}),  # plus the retry target of the failed stage
        S.COMPLETED: frozenset(),
        S.DISCARDED: frozenset(),
    }
)

# Entry state of each stage: a retry from FAILED returns here. Export retries always go
# through RECONCILING, so a possibly uploaded document is never uploaded twice.
RETRY_TARGETS: Final = MappingProxyType(
    {Stage.OCR: S.OCR_PENDING, Stage.AI: S.READY_FOR_ANALYSIS, Stage.EXPORT: S.RECONCILING}
)

# The stage a state belongs to when it fails.
STAGE_OF: Final = MappingProxyType(
    {
        S.RECEIVED: Stage.OCR,
        S.OCR_PROCESSING: Stage.OCR,
        S.AI_PROCESSING: Stage.AI,
        S.EXPORTING: Stage.EXPORT,
        S.EXPORT_VERIFYING: Stage.EXPORT,
        S.RECONCILING: Stage.EXPORT,
    }
)

# Failures a new attempt can overcome (#24). The others are caused by the file itself and
# would fail again: original_modified, pdf_encrypted, pdf_invalid, email_invalid,
# email_too_complex. ``too_many_pages`` and ``processing_resource_limit`` can succeed after
# an admin raised the limits.
RETRYABLE_CODES: Final = frozenset(
    {
        ErrorCode.PROCESSING_FAILED,
        ErrorCode.PROCESSING_TIMEOUT,
        ErrorCode.PROCESSING_INTERRUPTED,
        ErrorCode.PROCESSING_RESOURCE_LIMIT,
        ErrorCode.TOO_MANY_PAGES,
        # Export failures: the retry goes through RECONCILING, so nothing is uploaded twice.
        ErrorCode.PAPERLESS_REJECTED,
        ErrorCode.PAPERLESS_UNAVAILABLE,
        ErrorCode.PAPERLESS_CONSUMPTION_FAILED,
        ErrorCode.EXPORT_STALLED,
        ErrorCode.NOT_CONNECTED,
        ErrorCode.TOKEN_UNREADABLE,
        ErrorCode.DEFAULT_TAG_FORBIDDEN,
        ErrorCode.DEFAULT_TAG_AMBIGUOUS,
        ErrorCode.DEFAULT_TAG_INVALID,
        # AI failures: a retry returns to READY_FOR_ANALYSIS; nothing was changed.
        ErrorCode.AI_UNAVAILABLE,
        ErrorCode.AI_TIMEOUT,
        ErrorCode.AI_REJECTED,
        ErrorCode.AI_INVALID_OUTPUT,
        ErrorCode.AI_OUTPUT_TRUNCATED,
    }
)

TERMINAL: Final = frozenset({S.COMPLETED, S.DISCARDED})
# States in which background work is pending or running (the UI polls while any exist).
IN_PROGRESS: Final = frozenset(
    {
        S.OCR_PENDING,
        S.OCR_PROCESSING,
        S.AI_PROCESSING,
        S.EXPORTING,
        S.EXPORT_VERIFYING,
        S.RECONCILING,
    }
)


def allowed_targets(current: DocumentState, failed_stage: Stage | None = None) -> frozenset[S]:
    targets = TRANSITIONS[current]
    if current is S.FAILED and failed_stage is not None:
        return targets | {RETRY_TARGETS[failed_stage]}
    return targets


def transition(
    current: DocumentState, target: DocumentState, *, failed_stage: Stage | None = None
) -> DocumentState:
    """Validate one state change and return the new state.

    ``failed_stage`` is the stage stored on a FAILED document; it decides where a retry may go.
    """
    if target not in allowed_targets(current, failed_stage):
        raise InvalidTransitionError(current, target)
    return target
