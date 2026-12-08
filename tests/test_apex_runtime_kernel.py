from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import apex_runtime_kernel as runtime
from apex_runtime_kernel import (
    ApexRuntimeKernel,
    RuntimePhase,
    RuntimeViolation,
    TaskMode,
    create_verified_runtime_kernel,
    load_runtime_policy,
)


# 2026-10-23 eradication: only the notion-continuity observer survives; the
# boot/fidelity/startup getters came from the removed apparatus.
_GATE_GETTERS = (
    "get_in_process_notion_validation",
)


def test_kernel_contract_is_task_local_and_non_sovereign() -> None:
    contract = ApexRuntimeKernel.__doc__ or ""
    assert "locally bound active task" in contract
    assert "never an estate-wide ownership or authority boundary" in contract
    assert "Single-owner" not in contract


def _arm(monkeypatch) -> ApexRuntimeKernel:
    valid = SimpleNamespace(ok=True, status="complete")
    for getter in _GATE_GETTERS:
        monkeypatch.setattr(runtime, getter, lambda valid=valid: valid)
    return create_verified_runtime_kernel()


def _bind_mutation(kernel: ApexRuntimeKernel) -> None:
    kernel.bind_task(
        literal_instruction="build the strongest runtime",
        target_state="verified runtime kernel is committed and read back",
        operation_class="create_and_integrate_runtime",
        mode=TaskMode.MUTATION,
        action_scope="internal",
        prior_state_ref="github:existing-apex-control-plane",
        source_refs=("github:control-plane.py", "github:apex-enforced-startup.py"),
        verification_plan=(
            "run deterministic tests",
            "run adversarial transition tests",
            "read back committed files",
        ),
    )
    kernel.record_context_recovery(
        "context-recovery:mutation-helper",
        recovered_refs=(
            "github:existing-apex-control-plane",
            "github:control-plane.py",
        ),
        details={
            "prior_corrections_checked": True,
            "material_context_found": False,
            "material_context_applied": False,
            "applied_context_refs": (),
        },
    )


def test_direct_constructor_is_rejected() -> None:
    with pytest.raises(TypeError, match="verified factory"):
        ApexRuntimeKernel(
            policy=load_runtime_policy(),
            startup_gates=(),
            _seal=object(),
        )


def test_factory_converts_missing_startup_observer_to_uplift(monkeypatch) -> None:
    valid = SimpleNamespace(ok=True, status="complete")
    for getter in _GATE_GETTERS:
        monkeypatch.setattr(runtime, getter, lambda valid=valid: valid)
    monkeypatch.setattr(runtime, "get_in_process_notion_validation", lambda: None)

    kernel = create_verified_runtime_kernel()

    assert kernel.phase is RuntimePhase.BOOTSTRAPPED
    assert kernel.startup_gates == runtime.EXPECTED_STARTUP_OBSERVERS
    assert any("notion_continuity: validation missing" in item for item in kernel.startup_findings)


def test_factory_records_raised_startup_observer_as_uplift(monkeypatch) -> None:
    def broken_observer():
        raise RuntimeError("diagnostic provider details must not escape")

    monkeypatch.setattr(runtime, "get_in_process_notion_validation", broken_observer)

    kernel = create_verified_runtime_kernel()

    assert kernel.phase is RuntimePhase.BOOTSTRAPPED
    assert kernel.startup_gates == runtime.EXPECTED_STARTUP_OBSERVERS
    assert kernel.startup_findings == (
        "notion_continuity: validation raised RuntimeError",
    )


def test_context_recovery_is_mandatory_before_begin(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    kernel.bind_task(
        literal_instruction="use context first",
        target_state="context is recovered before work",
        operation_class="context_first",
        mode=TaskMode.OBSERVATION,
        action_scope="none",
        source_refs=("memory:operator-context",),
        verification_plan=("verify context receipt precedes observation",),
    )

    assert kernel.phase is RuntimePhase.CONTEXT_RECOVERING
    with pytest.raises(RuntimeViolation, match="expected one of: ready"):
        kernel.begin()

    with pytest.raises(RuntimeViolation, match="at least one recovered source reference"):
        kernel.record_context_recovery(
            "context-recovery:empty",
            recovered_refs=(),
            details={
                "prior_corrections_checked": True,
                "material_context_found": False,
                "material_context_applied": False,
                "applied_context_refs": (),
            },
        )

    result = kernel.record_context_recovery(
        "context-recovery:operator-context",
        recovered_refs=("memory:operator-context",),
        details={
            "prior_corrections_checked": True,
            "material_context_found": False,
            "material_context_applied": False,
            "applied_context_refs": (),
        },
    )
    assert result.phase == "ready"
    kernel.begin()
    assert kernel.phase is RuntimePhase.OBSERVING


def test_invalid_context_receipt_does_not_mutate_recovered_refs(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    kernel.bind_task(
        literal_instruction="recover context atomically",
        target_state="invalid receipt cannot partially apply context",
        operation_class="context_first",
        mode=TaskMode.OBSERVATION,
        action_scope="none",
        source_refs=("memory:existing",),
    )
    original_refs = kernel.task.source_refs
    original_receipts = kernel.snapshot().receipt_kinds
    details = {
        "prior_corrections_checked": True,
        "material_context_found": False,
        "material_context_applied": False,
        "applied_context_refs": (),
    }

    with pytest.raises(RuntimeViolation, match="provider-or-kind:locator form"):
        kernel.record_context_recovery(
            "invalid-context-receipt",
            recovered_refs=("memory:new-context",),
            details=details,
        )

    assert kernel.phase is RuntimePhase.CONTEXT_RECOVERING
    assert kernel.task.source_refs == original_refs
    assert kernel.snapshot().receipt_kinds == original_receipts

    recovered = kernel.record_context_recovery(
        "context-recovery:valid-retry",
        recovered_refs=("memory:new-context",),
        details=details,
    )
    assert recovered.phase == "ready"
    assert kernel.task.source_refs == ("memory:existing", "memory:new-context")


def test_unhashable_context_details_do_not_mutate_recovered_refs(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    kernel.bind_task(
        literal_instruction="recover context atomically when receipt hashing fails",
        target_state="failed receipt hashing cannot partially apply context",
        operation_class="context_first",
        mode=TaskMode.OBSERVATION,
        action_scope="none",
        source_refs=("memory:existing",),
    )
    original_refs = kernel.task.source_refs
    original_receipts = kernel.snapshot().receipt_kinds
    cyclic_details = {
        "prior_corrections_checked": True,
        "material_context_found": False,
        "material_context_applied": False,
        "applied_context_refs": (),
    }
    cycle = []
    cycle.append(cycle)
    cyclic_details["untrusted_extension"] = cycle

    with pytest.raises(ValueError, match="Circular reference detected"):
        kernel.record_context_recovery(
            "context-recovery:hash-failure",
            recovered_refs=("memory:new-context",),
            details=cyclic_details,
        )

    assert kernel.phase is RuntimePhase.CONTEXT_RECOVERING
    assert kernel.task.source_refs == original_refs
    assert kernel.snapshot().receipt_kinds == original_receipts

    recovered = kernel.record_context_recovery(
        "context-recovery:valid-after-hash-failure",
        recovered_refs=("memory:new-context",),
        details={
            "prior_corrections_checked": True,
            "material_context_found": False,
            "material_context_applied": False,
            "applied_context_refs": (),
        },
    )
    assert recovered.phase == "ready"
    assert kernel.task.source_refs == ("memory:existing", "memory:new-context")


def test_routine_mutation_needs_no_separate_authorization_reference(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    _bind_mutation(kernel)
    assert kernel.phase is RuntimePhase.READY
    assert kernel.task.operator_authorization_ref is None


def test_destructive_mutation_retains_scoped_authority(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    with pytest.raises(RuntimeViolation, match="scoped operator authority"):
        kernel.bind_task(
            literal_instruction="delete the obsolete provider object",
            target_state="obsolete provider object removed",
            operation_class="delete_remote_object",
            mode=TaskMode.MUTATION,
            action_scope="external",
            verification_plan=("verify exact target deletion",),
        )


def test_mutation_completes_with_full_evidence_chain(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    _bind_mutation(kernel)

    kernel.begin()
    kernel.record_execution("github-commit:abc123")
    kernel.record_test("pytest:run-1", passed=True)
    kernel.record_adversarial_test("pytest:adversarial-1", passed=True)
    kernel.record_verification(
        "verification:run-1",
        passed=True,
        verified_gain_refs=("github-blob:runtime-kernel",),
    )
    kernel.begin_persistence()
    kernel.record_persistence("github-commit:def456")
    result = kernel.record_readback(
        "github-readback:def456",
        matches_expected_state=True,
        target_reached=True,
    )

    assert result.phase == "complete"
    assert kernel.phase is RuntimePhase.COMPLETE
    assert result.receipt_kinds == (
        "context_recovery",
        "execution",
        "test",
        "adversarial_test",
        "verification",
        "persistence",
        "readback",
    )


def test_failed_test_forces_repair_and_retest(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    _bind_mutation(kernel)
    kernel.begin()
    kernel.record_execution("execution:first")

    failed = kernel.record_test("pytest:first", passed=False)
    assert failed.phase == "repairing"
    assert "test_failed" in failed.repair_reasons

    with pytest.raises(RuntimeViolation, match="expected one of: adversarial_testing"):
        kernel.record_adversarial_test("pytest:illegal", passed=True)

    repaired = kernel.record_repair("patch:repair-1")
    assert repaired.phase == "testing"
    kernel.record_test("pytest:second", passed=True)
    assert kernel.phase is RuntimePhase.ADVERSARIAL_TESTING


def test_failed_adversarial_test_forces_repair(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    _bind_mutation(kernel)
    kernel.begin()
    kernel.record_execution("execution:first")
    kernel.record_test("pytest:first", passed=True)

    result = kernel.record_adversarial_test("pytest:adversarial", passed=False)
    assert result.phase == "repairing"
    assert "adversarial_test_failed" in result.repair_reasons


def test_outcome_evidence_rejects_truthy_non_boolean_values(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    _bind_mutation(kernel)
    kernel.begin()
    kernel.record_execution("execution:strict-bool")

    with pytest.raises(RuntimeViolation, match="passed must be a boolean"):
        kernel.record_test("pytest:forged-truthy", passed="false")
    assert kernel.phase is RuntimePhase.TESTING
    assert "test" not in kernel.snapshot().receipt_kinds

    kernel.record_test("pytest:valid", passed=True)
    with pytest.raises(RuntimeViolation, match="passed must be a boolean"):
        kernel.record_adversarial_test("pytest:forged-integer", passed=1)
    assert kernel.phase is RuntimePhase.ADVERSARIAL_TESTING
    assert "adversarial_test" not in kernel.snapshot().receipt_kinds

    kernel.record_adversarial_test("pytest:valid-adversarial", passed=True)
    with pytest.raises(RuntimeViolation, match="passed must be a boolean"):
        kernel.record_verification("verification:forged-truthy", passed="false")
    assert kernel.phase is RuntimePhase.VERIFYING
    assert "verification" not in kernel.snapshot().receipt_kinds

    kernel.record_verification(
        "verification:valid",
        passed=True,
        verified_gain_refs=("gain:strict-bool",),
    )
    kernel.begin_persistence()
    kernel.record_persistence("persistence:strict-bool")

    with pytest.raises(RuntimeViolation, match="matches_expected_state must be a boolean"):
        kernel.record_readback(
            "readback:forged-string",
            matches_expected_state="false",
            target_reached=True,
        )
    with pytest.raises(RuntimeViolation, match="target_reached must be a boolean"):
        kernel.record_readback(
            "readback:forged-integer",
            matches_expected_state=True,
            target_reached=1,
        )
    assert kernel.phase is RuntimePhase.READBACK
    assert "readback" not in kernel.snapshot().receipt_kinds

    completed = kernel.record_readback(
        "readback:valid",
        matches_expected_state=True,
        target_reached=True,
    )
    assert completed.phase == "complete"


def test_invalid_verified_gain_ref_does_not_append_partial_success_receipt(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    _bind_mutation(kernel)
    kernel.begin()
    kernel.record_execution("execution:invalid-gain")
    kernel.record_test("pytest:valid", passed=True)
    kernel.record_adversarial_test("pytest:valid-adversarial", passed=True)

    with pytest.raises(RuntimeViolation, match="provider-or-kind:locator form"):
        kernel.record_verification(
            "verification:invalid-gain",
            passed=True,
            verified_gain_refs=("not-a-valid-reference",),
        )

    snapshot = kernel.snapshot()
    assert snapshot.phase is RuntimePhase.VERIFYING
    assert "verification" not in snapshot.receipt_kinds
    assert snapshot.verified_gain_refs == ()

    completed_verification = kernel.record_verification(
        "verification:valid-gain",
        passed=True,
        verified_gain_refs=("gain:validated",),
    )
    assert completed_verification.phase is RuntimePhase.VERIFIED
    assert completed_verification.receipt_kinds.count("verification") == 1
    assert completed_verification.verified_gain_refs == ("gain:validated",)


def test_instruction_drift_is_detected_without_becoming_startup_authority(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    _bind_mutation(kernel)

    kernel.assert_instruction_fidelity("build the strongest runtime")
    with pytest.raises(RuntimeViolation, match="instruction drift"):
        kernel.assert_instruction_fidelity("build a weaker runtime")


def test_context_recovery_rejects_unchecked_prior_corrections(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    kernel.bind_task(
        literal_instruction="apply prior corrections",
        target_state="corrections govern action selection",
        operation_class="context_first",
        mode=TaskMode.OBSERVATION,
        action_scope="none",
    )

    with pytest.raises(RuntimeViolation, match="prior corrections"):
        kernel.record_context_recovery(
            "context-recovery:unchecked-corrections",
            recovered_refs=("memory:operator-corrections",),
            details={
                "prior_corrections_checked": False,
                "material_context_found": True,
                "material_context_applied": True,
                "applied_context_refs": ("memory:operator-corrections",),
            },
        )



def test_context_recovery_rejects_retrieved_but_ignored_material_context(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    kernel.bind_task(
        literal_instruction="use the recovered operator model",
        target_state="material context changes action selection",
        operation_class="context_first",
        mode=TaskMode.OBSERVATION,
        action_scope="none",
    )

    with pytest.raises(RuntimeViolation, match="did not causally affect action selection"):
        kernel.record_context_recovery(
            "context-recovery:ignored-material-context",
            recovered_refs=("memory:operator-model",),
            details={
                "prior_corrections_checked": True,
                "material_context_found": True,
                "material_context_applied": False,
                "applied_context_refs": (),
            },
        )



def test_context_recovery_requires_applied_refs_to_come_from_recovered_sources(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    kernel.bind_task(
        literal_instruction="bind action to retrieved evidence",
        target_state="applied context has source provenance",
        operation_class="context_first",
        mode=TaskMode.OBSERVATION,
        action_scope="none",
    )

    with pytest.raises(RuntimeViolation, match="drawn from recovered context refs"):
        kernel.record_context_recovery(
            "context-recovery:foreign-applied-ref",
            recovered_refs=("memory:operator-model",),
            details={
                "prior_corrections_checked": True,
                "material_context_found": True,
                "material_context_applied": True,
                "applied_context_refs": ("memory:unrecovered-source",),
            },
        )



def test_material_context_application_allows_execution(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    kernel.bind_task(
        literal_instruction="apply recovered context",
        target_state="runtime is ready only after context application",
        operation_class="context_first",
        mode=TaskMode.OBSERVATION,
        action_scope="none",
    )

    result = kernel.record_context_recovery(
        "context-recovery:applied-material-context",
        recovered_refs=("memory:operator-model",),
        details={
            "prior_corrections_checked": True,
            "material_context_found": True,
            "material_context_applied": True,
            "applied_context_refs": ("memory:operator-model",),
        },
    )
    assert result.phase == "ready"



def test_observation_has_separate_non_mutating_lifecycle(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    kernel.bind_task(
        literal_instruction="inspect the runtime",
        target_state="runtime state accurately described",
        operation_class="inspect",
        mode=TaskMode.OBSERVATION,
        action_scope="none",
        source_refs=("github:runtime-kernel",),
        verification_plan=("cross-check observed source",),
    )
    kernel.record_context_recovery(
        "context-recovery:runtime-kernel",
        recovered_refs=("github:runtime-kernel",),
        details={
            "prior_corrections_checked": True,
            "material_context_found": False,
            "material_context_applied": False,
            "applied_context_refs": (),
        },
    )
    kernel.begin()
    kernel.record_observation("github-read:runtime-kernel")
    kernel.record_verification("verification:observation", passed=True)
    result = kernel.record_readback(
        "readback:observation",
        matches_expected_state=True,
        target_reached=True,
    )

    assert result.phase == "complete"
    assert result.receipt_kinds == (
        "context_recovery",
        "observation",
        "verification",
        "readback",
    )


def test_observation_verification_miss_routes_to_repair(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    kernel.bind_task(
        literal_instruction="inspect",
        target_state="truthful state",
        operation_class="inspect",
        mode=TaskMode.OBSERVATION,
        action_scope="none",
    )
    kernel.record_context_recovery(
        "context-recovery:inspect-state",
        recovered_refs=("runtime-state:current",),
        details={
            "prior_corrections_checked": True,
            "material_context_found": False,
            "material_context_applied": False,
            "applied_context_refs": (),
        },
    )
    kernel.begin()
    kernel.record_observation("read:state")
    result = kernel.record_verification("verification:state", passed=False)
    assert result.phase == "repairing"
    assert "verification_failed" in result.repair_reasons


def test_missing_verified_gain_routes_to_repair_instead_of_permission_failure(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    _bind_mutation(kernel)
    kernel.begin()
    kernel.record_execution("execution:first")
    kernel.record_test("pytest:first", passed=True)
    kernel.record_adversarial_test("pytest:adversarial", passed=True)

    result = kernel.record_verification("verification:first", passed=True)

    assert result.phase == "repairing"
    assert "verified_gain_reference_missing" in result.repair_reasons
    assert "verification" not in result.receipt_kinds
    assert result.verified_gain_refs == ()


def test_missing_gain_rejects_invalid_receipt_metadata_without_state_change(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    _bind_mutation(kernel)
    kernel.begin()
    kernel.record_execution("execution:metadata-validation")
    kernel.record_test("pytest:metadata-validation", passed=True)
    kernel.record_adversarial_test("pytest:metadata-validation", passed=True)

    before = kernel.snapshot()
    with pytest.raises(RuntimeViolation, match="provider-or-kind:locator form"):
        kernel.record_verification("invalid-reference", passed=True)
    assert kernel.snapshot() == before

    cyclic = {}
    cyclic["self"] = cyclic
    with pytest.raises((TypeError, ValueError)):
        kernel.record_verification(
            "verification:cyclic-details", passed=True, details=cyclic
        )
    assert kernel.snapshot() == before

    repaired = kernel.record_verification("verification:valid-no-gain", passed=True)
    assert repaired.phase == "repairing"
    assert "verified_gain_reference_missing" in repaired.repair_reasons
    assert "verification" not in repaired.receipt_kinds


def test_readback_mismatch_routes_to_repair_without_erasing_execution(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    _bind_mutation(kernel)
    kernel.begin()
    kernel.record_execution("execution:first")
    kernel.record_test("pytest:first", passed=True)
    kernel.record_adversarial_test("pytest:adversarial", passed=True)
    kernel.record_verification(
        "verification:first",
        passed=True,
        verified_gain_refs=("gain:one",),
    )
    kernel.begin_persistence()
    kernel.record_persistence("persistence:first")

    result = kernel.record_readback(
        "readback:first",
        matches_expected_state=False,
        target_reached=False,
    )

    assert result.phase == "repairing"
    assert "readback_mismatch" in result.repair_reasons
    assert "execution" in result.receipt_kinds
    assert "persistence" in result.receipt_kinds


def test_failed_outcome_reenters_execution_and_can_finish_after_repair(monkeypatch) -> None:
    """A missed real target must cause fresh execution, not endless retesting."""
    kernel = _arm(monkeypatch)
    _bind_mutation(kernel)
    kernel.begin()
    kernel.record_execution("provider-action:first")
    kernel.record_test("pytest:first", passed=True)
    kernel.record_adversarial_test("pytest:adversarial-first", passed=True)
    kernel.record_verification(
        "verification:first", passed=True, verified_gain_refs=("gain:attempt-one",)
    )
    kernel.begin_persistence()
    kernel.record_persistence("provider-write:first")

    failed = kernel.record_readback(
        "provider-readback:first", matches_expected_state=True, target_reached=False
    )
    assert failed.phase == "repairing"
    assert "target_not_reached" in failed.repair_reasons

    resumed = kernel.record_repair("repair:reconcile-and-retry-provider-action")
    assert resumed.phase == "executing"
    assert resumed.verified_gain_refs == ("gain:attempt-one",)

    kernel.record_execution("provider-action:second")
    kernel.record_test("pytest:second", passed=True)
    kernel.record_adversarial_test("pytest:adversarial-second", passed=True)
    kernel.record_verification(
        "verification:second", passed=True, verified_gain_refs=("gain:attempt-two",)
    )
    kernel.begin_persistence()
    kernel.record_persistence("provider-write:second")
    result = kernel.record_readback(
        "provider-readback:second", matches_expected_state=True, target_reached=True
    )
    assert result.phase == "complete"
    assert "gain:attempt-two" in result.verified_gain_refs
    assert result.receipt_kinds.count("execution") == 2


def test_missing_outcome_and_missing_gain_do_not_resume_as_test_only(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    _bind_mutation(kernel)
    kernel.begin()
    kernel.record_execution("provider-action:initial")
    kernel.record_test("pytest:initial", passed=True)
    kernel.record_adversarial_test("pytest:adversarial-initial", passed=True)
    assert kernel.record_verification("verification:no-gain", passed=True).phase == "repairing"
    assert kernel.record_repair("repair:retry-to-obtain-real-gain").phase == "executing"


def test_concrete_provider_blocker_is_resumable_and_route_local(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    _bind_mutation(kernel)
    kernel.begin()

    blocked = kernel.block(
        "provider rejected write",
        reference="provider-error:403",
    )
    # One failed provider path is not a global execution halt.
    assert blocked.phase == "executing"
    assert blocked.unresolved_blockers == ("provider rejected write",)
    kernel.record_execution("provider-action:independent-alternative")
    assert kernel.phase is RuntimePhase.TESTING

    # Reconciliation of the failed route remains possible after other work.
    resumed = kernel.resolve_blocker(
        "provider rejected write",
        resolution_reference="provider-recovery:alternate-route",
    )
    assert resumed.phase == "testing"
    assert resumed.unresolved_blockers == ()


def test_verification_plan_is_auto_strengthened_when_omitted(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    kernel.bind_task(
        literal_instruction="improve the runtime",
        target_state="runtime improved and read back",
        operation_class="update_runtime",
        mode="mutation",
        action_scope="internal",
    )
    assert "read back provider or target state" in kernel.task.verification_plan


def test_audit_never_contains_literal_instruction_or_receipt_details(monkeypatch) -> None:
    kernel = _arm(monkeypatch)
    secret_phrase = "literal private operator instruction"
    kernel.bind_task(
        literal_instruction=secret_phrase,
        target_state="done",
        operation_class="mutation",
        mode="mutation",
        action_scope="internal",
        verification_plan=("verify",),
    )
    kernel.record_context_recovery(
        "context-recovery:audit-test",
        recovered_refs=("operator-context:current",),
        details={
            "prior_corrections_checked": True,
            "material_context_found": False,
            "material_context_applied": False,
            "applied_context_refs": (),
        },
    )
    kernel.begin()
    kernel.record_execution(
        "execution:1",
        details={"private_tool_argument": "never log this payload"},
    )

    serialized = repr(kernel.audit_events())
    assert secret_phrase not in serialized
    assert "never log this payload" not in serialized
    assert kernel.snapshot().instruction_sha256 is not None
