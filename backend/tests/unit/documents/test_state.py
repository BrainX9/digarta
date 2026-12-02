"""The ADR-0003 transition table: explicit cases plus property-based checks."""

import itertools

import pytest
from hypothesis import given
from hypothesis import strategies as st

from digarta.documents.state import (
    IN_PROGRESS,
    RETRY_TARGETS,
    STAGE_OF,
    TERMINAL,
    TRANSITIONS,
    InvalidTransitionError,
    Stage,
    allowed_targets,
    transition,
)
from digarta.ingestion.models import DocumentState as S

# Copied by hand from docs/adr/0003-document-state-machine.md; FAILED retries listed separately.
ADR_0003 = {
    (S.RECEIVED, S.OCR_PENDING),
    (S.RECEIVED, S.FAILED),
    (S.RECEIVED, S.DISCARDED),
    (S.OCR_PENDING, S.OCR_PROCESSING),
    (S.OCR_PENDING, S.DISCARDED),
    (S.OCR_PROCESSING, S.READY_FOR_ANALYSIS),
    (S.OCR_PROCESSING, S.FAILED),
    (S.READY_FOR_ANALYSIS, S.AI_PROCESSING),
    (S.READY_FOR_ANALYSIS, S.REVIEW_REQUIRED),
    (S.READY_FOR_ANALYSIS, S.DISCARDED),
    (S.AI_PROCESSING, S.REVIEW_REQUIRED),
    (S.AI_PROCESSING, S.FAILED),
    (S.REVIEW_REQUIRED, S.AI_PROCESSING),
    (S.REVIEW_REQUIRED, S.APPROVED),
    (S.REVIEW_REQUIRED, S.DISCARDED),
    (S.APPROVED, S.EXPORTING),
    (S.APPROVED, S.REVIEW_REQUIRED),
    (S.EXPORTING, S.EXPORT_VERIFYING),
    (S.EXPORTING, S.RECONCILING),
    (S.EXPORTING, S.FAILED),
    (S.EXPORT_VERIFYING, S.COMPLETED),
    (S.EXPORT_VERIFYING, S.RECONCILING),
    (S.EXPORT_VERIFYING, S.FAILED),
    (S.RECONCILING, S.EXPORT_VERIFYING),
    (S.RECONCILING, S.COMPLETED),
    (S.RECONCILING, S.APPROVED),
    (S.RECONCILING, S.FAILED),
    (S.FAILED, S.DISCARDED),
}
ADR_0003_RETRIES = {
    Stage.OCR: S.OCR_PENDING,
    Stage.AI: S.READY_FOR_ANALYSIS,
    Stage.EXPORT: S.RECONCILING,
}

states = st.sampled_from(list(S))
stages = st.sampled_from(list(Stage))


def test_table_matches_adr_0003_exactly() -> None:
    implemented = {(src, dst) for src, targets in TRANSITIONS.items() for dst in targets}
    assert implemented == ADR_0003
    assert dict(RETRY_TARGETS) == ADR_0003_RETRIES
    assert set(TRANSITIONS) == set(S)  # every state is covered


@pytest.mark.parametrize(("current", "target"), sorted(itertools.product(S, S)))
def test_every_pair_without_failed_stage(current: S, target: S) -> None:
    if (current, target) in ADR_0003:
        assert transition(current, target) is target
    else:
        with pytest.raises(InvalidTransitionError) as raised:
            transition(current, target)
        assert raised.value.current is current
        assert raised.value.target is target
        assert current.value in str(raised.value)


@given(current=states, target=states, stage=st.none() | stages)
def test_allowed_iff_in_table_or_retry(current: S, target: S, stage: Stage | None) -> None:
    allowed = (current, target) in ADR_0003 or (
        current is S.FAILED and stage is not None and target is ADR_0003_RETRIES[stage]
    )
    if allowed:
        assert transition(current, target, failed_stage=stage) is target
    else:
        with pytest.raises(InvalidTransitionError):
            transition(current, target, failed_stage=stage)


@given(stage=stages)
def test_retry_only_into_the_entry_state_of_the_failed_stage(stage: Stage) -> None:
    targets = allowed_targets(S.FAILED, stage)
    assert targets == {S.DISCARDED, RETRY_TARGETS[stage]}
    assert S.EXPORTING not in targets  # export retries always reconcile first
    assert allowed_targets(S.FAILED) == {S.DISCARDED}


@given(start=states, targets=st.lists(states, max_size=40))
def test_random_walks_respect_the_invariants(start: S, targets: list[S]) -> None:
    """Walk through random requested changes; invalid ones are rejected and change nothing."""
    current, failed_stage = start, None
    for target in targets:
        before = current
        try:
            current = transition(current, target, failed_stage=failed_stage)
        except InvalidTransitionError:
            assert current is before
            continue
        assert before not in TERMINAL  # nothing leaves COMPLETED or DISCARDED
        if current is S.FAILED:
            failed_stage = STAGE_OF[before]  # every failing state belongs to a stage
        elif before is S.FAILED:
            if start is not S.FAILED or failed_stage is not None:
                assert failed_stage is not None
                assert current in {S.DISCARDED, RETRY_TARGETS[failed_stage]}
            failed_stage = None


def test_terminal_and_in_progress_sets() -> None:
    assert all(not TRANSITIONS[state] for state in TERMINAL)
    assert not IN_PROGRESS & TERMINAL
    assert S.FAILED not in IN_PROGRESS
    # Every state that can fail has a stage, and only those.
    failing = {src for src, dst in ADR_0003 if dst is S.FAILED}
    assert set(STAGE_OF) == failing
