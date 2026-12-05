"""Fail-closed Jack relentless-execution evaluator bound to APEX Genesis.

The historical ``canonical_owner`` receipt field is retained only as an
existing-work topology locator. Project-direction authority is always explicit
Operator intent.

Operator-owned project assets remain under Operator disposition authority.
Observation, inspection, mapping, overlap, similarity, tool access, and path
selection do not authorize unsolicited value ranking, subordination, merger,
retirement, or other disposition.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields
from enum import Enum

CONTRACT_ID = "JTR-RELENTLESS-EXECUTION-v1"
CONTRACT_VERSION = "1.3.0"
REQUIRED_AUTHORITY = "OPERATOR_INTENT"
APEX_STATES = {
    "OBSERVED",
    "INFERRED",
    "HYPOTHESIZED",
    "PROPOSED",
    "ATTEMPTED",
    "EXECUTED",
    "VERIFIED",
    "COMMITTED",
    "DEPLOYED",
    "OBSERVED_IN_OPERATION",
}
_EXECUTED_OR_STRONGER = {
    "EXECUTED",
    "VERIFIED",
    "COMMITTED",
    "DEPLOYED",
    "OBSERVED_IN_OPERATION",
}
_VERIFIED_OR_STRONGER = {
    "VERIFIED",
    "COMMITTED",
    "DEPLOYED",
    "OBSERVED_IN_OPERATION",
}
ExecutionEvidenceValidator = Callable[[Mapping[str, object]], None]


class Status(str, Enum):
    RECOVERING = "RECOVERING"
    EXECUTING = "EXECUTING"
    BLOCKED = "BLOCKED"
    COMPLETE = "COMPLETE"


@dataclass(frozen=True)
class GateState:
    authority_valid: bool = False
    safety_boundary_clear: bool = False
    continuity_loaded: bool = False
    resources_invoked: bool = False
    existing_work_checked: bool = False
    canonical_owner_resolved: bool = False
    objective_preserved: bool = False
    required_sources_opened: bool = False
    operator_asset_sovereignty_preserved: bool = False
    contradictions_preserved: bool = False
    operator_aligned_delta_selected: bool = False
    material_action_executed: bool = False
    verification_passed: bool = False
    defects_repaired_or_exactly_blocked: bool = False
    persistence_written: bool = False
    readback_verified: bool = False
    next_state_resumable: bool = False


PRE_FLIGHT = [
    "authority_valid",
    "safety_boundary_clear",
    "continuity_loaded",
    "resources_invoked",
    "existing_work_checked",
    "canonical_owner_resolved",
    "objective_preserved",
    "required_sources_opened",
    "operator_asset_sovereignty_preserved",
]
COMPLETION = list(GateState.__dataclass_fields__)
RESUME = [
    "continuity_loaded",
    "canonical_owner_resolved",
    "persistence_written",
    "readback_verified",
    "next_state_resumable",
]


def _all(g: GateState, names: list[str]) -> bool:
    return all(bool(getattr(g, name)) for name in names)


def execution_ready(g: GateState) -> bool:
    return _all(g, PRE_FLIGHT)


def independent_execution_ready(
    g: GateState, *, independent_work_available: bool = False
) -> bool:
    """Allow an independent authorized lane without treating optional recovery as a stop.

    This only authorizes continuation, not an evidence/completion promotion.
    Authority, safety and the Operator's actual objective remain mandatory.
    """
    return bool(
        independent_work_available
        and g.authority_valid
        and g.safety_boundary_clear
        and g.objective_preserved
    )


def progress_ready(
    g: GateState, *, independent_work_available: bool = False
) -> bool:
    return execution_ready(g) or independent_execution_ready(
        g, independent_work_available=independent_work_available
    )


def completion_ready(g: GateState) -> bool:
    return _all(g, COMPLETION)


def resume_ready(g: GateState) -> bool:
    return _all(g, RESUME)


def missing(g: GateState, names: list[str] = COMPLETION) -> list[str]:
    return [name for name in names if not bool(getattr(g, name))]


def evaluate(
    g: GateState,
    *,
    exact_blockers: list[str] | None = None,
    independent_work_available: bool = False,
) -> Status:
    blockers = [str(value).strip() for value in (exact_blockers or []) if str(value).strip()]
    independent = independent_execution_ready(
        g, independent_work_available=independent_work_available
    )
    if blockers and not independent:
        return Status.BLOCKED
    if completion_ready(g) and not blockers:
        return Status.COMPLETE
    if progress_ready(g, independent_work_available=independent_work_available):
        return Status.EXECUTING
    return Status.RECOVERING


def from_mapping(data: Mapping[str, object]) -> GateState:
    allowed = {f.name for f in fields(GateState)}
    unknown = set(data) - allowed
    if unknown:
        raise ValueError(f"unknown Jack gate(s): {sorted(unknown)}")
    values: dict[str, bool] = {}
    for name in allowed:
        value = data.get(name, False)
        if type(value) is not bool:
            raise ValueError(f"Jack gate {name!r} must be a bool")
        values[name] = value
    return GateState(**values)


def _receipt_list(receipt: Mapping[str, object], name: str) -> list[object]:
    value = receipt.get(name)
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list")
    return value


def _nonempty_string(receipt: Mapping[str, object], name: str) -> str:
    value = receipt.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()


def _validate_action_state(row: Mapping[str, object], index: int) -> None:
    state = str(row.get("state", "")).strip().upper()
    if state not in APEX_STATES:
        raise ValueError(
            f"actions_executed[{index}].state must be an APEX execution state"
        )
    executed = row.get("executed") is True
    verified = row.get("verified") is True
    if executed and state not in _EXECUTED_OR_STRONGER:
        raise ValueError(
            f"actions_executed[{index}] claims executed=true but state={state} is weaker than EXECUTED"
        )
    if verified and state not in _VERIFIED_OR_STRONGER:
        raise ValueError(
            f"actions_executed[{index}] claims verified=true but state={state} is weaker than VERIFIED"
        )
    if verified and not executed:
        raise ValueError(
            f"actions_executed[{index}] verified action requires executed=true"
        )
    provider_receipt = row.get("provider_receipt")
    if (executed or verified) and (
        not isinstance(provider_receipt, str) or not provider_receipt.strip()
    ):
        raise ValueError(
            f"actions_executed[{index}] executed or verified action requires string provider_receipt"
        )


def _validate_complete_execution_authority(
    actions: list[object],
    *,
    execution_evidence_validator: ExecutionEvidenceValidator | None,
) -> None:
    """Require independent provider evidence before Jack may admit COMPLETE.

    ``provider_receipt`` and ``readback_receipts`` remain routing hints.  They do
    not prove execution.  The validator is injected from a provider-evidence
    boundary so this gate never accepts its own receipt as execution authority.
    """
    if execution_evidence_validator is None:
        raise ValueError(
            "COMPLETE requires independent execution evidence validator; "
            "provider_receipt/readback_receipts are routing-only"
        )

    verified_claims = 0
    for index, row in enumerate(actions):
        if not isinstance(row, Mapping):
            continue
        state = str(row.get("state", "")).strip().upper()
        if row.get("executed") is not True or state not in _EXECUTED_OR_STRONGER:
            continue
        evidence = row.get("execution_evidence")
        if not isinstance(evidence, Mapping):
            raise ValueError(
                f"actions_executed[{index}] COMPLETE claim requires execution_evidence; "
                "provider_receipt is routing-only"
            )
        execution_evidence_validator(evidence)
        verified_claims += 1

    if verified_claims == 0:
        raise ValueError("COMPLETE requires independently verified execution evidence")


def _validate_receipt_header(receipt: Mapping[str, object]) -> None:
    if receipt.get("contract_id") != CONTRACT_ID:
        raise ValueError("wrong or missing contract_id")
    if receipt.get("contract_version") != CONTRACT_VERSION:
        raise ValueError("wrong or missing contract_version")
    authority = _nonempty_string(receipt, "authority").upper()
    if authority != REQUIRED_AUTHORITY:
        raise ValueError(f"authority must be {REQUIRED_AUTHORITY}")
    for name in ("task", "objective", "canonical_owner", "next_material_action"):
        _nonempty_string(receipt, name)


def _parse_receipt_gates(receipt: Mapping[str, object]) -> GateState:
    raw_gates = receipt.get("gates")
    if not isinstance(raw_gates, Mapping):
        raise ValueError("receipt.gates must be a fixed gate mapping")
    allowed = set(GateState.__dataclass_fields__)
    if set(raw_gates) != allowed:
        missing_names = sorted(allowed - set(raw_gates))
        unknown_names = sorted(set(raw_gates) - allowed)
        raise ValueError(
            f"receipt.gates must contain exactly {len(allowed)} gates; "
            f"missing={missing_names}, unknown={unknown_names}"
        )
    return from_mapping(raw_gates)


def _parse_independent_work(receipt: Mapping[str, object]) -> bool:
    independent_work = receipt.get("independent_work", [])
    if not isinstance(independent_work, list):
        raise ValueError("independent_work must be a list when present")
    for index, route in enumerate(independent_work):
        invalid_str = not isinstance(route, Mapping) or any(
            not isinstance(route.get(key), str) or not str(route[key]).strip()
            for key in ("action", "target", "owner")
        )
        if invalid_str or route.get("authorized") is not True:
            raise ValueError(
                f"independent_work[{index}] requires authorized=true and action/target/owner"
            )
    return bool(independent_work)


def _has_nonempty_str(items: list[object]) -> bool:
    return any(isinstance(v, str) and v.strip() for v in items)


def _has_opened_source(sources: list[object]) -> bool:
    return any(isinstance(row, Mapping) and row.get("opened") is True for row in sources)


def _has_executed_action(actions: list[object]) -> bool:
    return any(
        isinstance(row, Mapping)
        and row.get("executed") is True
        and str(row.get("state", "")).strip().upper() in _EXECUTED_OR_STRONGER
        for row in actions
    )


def _has_passed_verification(verification: list[object]) -> bool:
    return any(
        isinstance(row, Mapping)
        and row.get("passed") is True
        and isinstance(row.get("receipt_ref"), str)
        and bool(row.get("receipt_ref", "").strip())
        for row in verification
    )


def _validate_gate_evidence(
    gates: GateState,
    sources: list[object],
    actions: list[object],
    verification: list[object],
    persistence: list[object],
    readback: list[object],
) -> None:
    for index, row in enumerate(actions):
        if not isinstance(row, Mapping):
            raise ValueError(f"actions_executed[{index}] must be an object")
        _validate_action_state(row, index)

    if (gates.resources_invoked or gates.required_sources_opened) and not _has_opened_source(sources):
        raise ValueError("resource/source gates require at least one opened source receipt")
    if gates.material_action_executed and not _has_executed_action(actions):
        raise ValueError("material_action_executed requires an EXECUTED-or-stronger action receipt")
    if gates.verification_passed and not _has_passed_verification(verification):
        raise ValueError("verification_passed requires a passed verification receipt")
    if gates.persistence_written and not _has_nonempty_str(persistence):
        raise ValueError("persistence_written requires persistence_receipts")
    if gates.readback_verified and not _has_nonempty_str(readback):
        raise ValueError("readback_verified requires readback_receipts")


def _validate_receipt_status(
    status: Status,
    gates: GateState,
    normalized_blockers: list[str],
    independent_work_available: bool,
) -> None:
    expected = evaluate(
        gates,
        exact_blockers=normalized_blockers,
        independent_work_available=independent_work_available,
    )
    if status is not expected:
        raise ValueError(
            f"receipt status {status.value} contradicts gate state; expected {expected.value}"
        )
    if status is Status.COMPLETE and not completion_ready(gates):
        raise ValueError("COMPLETE requires every completion gate")
    if status is Status.EXECUTING and not progress_ready(
        gates, independent_work_available=independent_work_available
    ):
        raise ValueError("EXECUTING requires full preflight or an authorized independent lane")
    if status is Status.BLOCKED and not normalized_blockers:
        raise ValueError("BLOCKED requires at least one exact blocker")


def validate_receipt(
    receipt: Mapping[str, object],
    *,
    execution_evidence_validator: ExecutionEvidenceValidator | None = None,
) -> None:
    """Reject structurally incomplete, self-certified, or logically false receipts."""
    _validate_receipt_header(receipt)
    gates = _parse_receipt_gates(receipt)
    try:
        status = Status(str(receipt.get("status", "")))
    except ValueError as exc:
        raise ValueError("invalid receipt status") from exc

    blockers = _receipt_list(receipt, "exact_blockers")
    normalized_blockers = [str(v).strip() for v in blockers if str(v).strip()]
    resolved_blockers = receipt.get("resolved_blockers", [])
    if not isinstance(resolved_blockers, list):
        raise ValueError("resolved_blockers must be a list when present")

    independent_work_available = _parse_independent_work(receipt)
    sources = _receipt_list(receipt, "sources_opened")
    actions = _receipt_list(receipt, "actions_executed")
    verification = _receipt_list(receipt, "verification")
    persistence = _receipt_list(receipt, "persistence_receipts")
    readback = _receipt_list(receipt, "readback_receipts")

    _validate_gate_evidence(gates, sources, actions, verification, persistence, readback)
    _validate_receipt_status(status, gates, normalized_blockers, independent_work_available)

    if status is Status.COMPLETE:
        _validate_complete_execution_authority(
            actions,
            execution_evidence_validator=execution_evidence_validator,
        )


def assert_completion(g: GateState) -> None:
    gaps = missing(g)
    if gaps:
        raise RuntimeError(
            "Jack completion claim blocked; missing gates: " + ", ".join(gaps)
        )
