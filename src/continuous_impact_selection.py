"""Continuous impact evaluation for APEX action selection.

This module turns the Operator's long-standing "evaluate everything / understand
impact" working method into an executable selection function instead of another
passive rule. It composes with ``adaptive_intelligence`` and is provider-neutral:
model hosts, tool routers, workers, and task runners can all submit candidate
operations and receive one inspectable selection.

The selector does not grant authority. The bound Operator operation class remains
controlling. Candidates that rewrite that operation are rejected before scoring.
The important distinction is causal: a candidate must be selected through impact
comparison before it is eligible to become the next operation.
"""
from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import Any

try:  # Package import under pytest / library consumers.
    from .adaptive_intelligence import (
        DEFAULT_WEIGHTS,
        AdaptiveCandidate,
        AdaptiveIntelligenceEngine,
        AdaptiveRanker,
    )
except ImportError:  # Direct src-on-PYTHONPATH runtime entrypoints.
    from adaptive_intelligence import (
        DEFAULT_WEIGHTS,
        AdaptiveCandidate,
        AdaptiveIntelligenceEngine,
        AdaptiveRanker,
    )

try:
    from .prosecution_pressure import (
        ProsecutionPressure,
        ProsecutionSignal,
        assess_prosecution_pressure,
        pressure_adjusted_features,
    )
except ImportError:
    from prosecution_pressure import (
        ProsecutionPressure,
        ProsecutionSignal,
        assess_prosecution_pressure,
        pressure_adjusted_features,
    )


class ImpactSelectionViolation(RuntimeError):
    """Raised when action selection bypasses impact-aware comparison."""


IMPACT_WEIGHTS: dict[str, float] = {
    "mission_advancement": 2.40,
    "state_change_value": 2.20,
    "success_impact": 1.60,
    "second_order_value": 1.10,
    "prior_gain_preservation": 1.70,
    "execution_proximity": 1.55,
    "reversibility": 0.80,
    "failure_risk": -1.45,
    "delay_cost": -0.80,
    "already_done_risk": -2.75,
    "meta_substitution_risk": -2.90,
    "rule_accretion_risk": -2.25,
    "rediscovery_risk": -2.70,
    "scope_drift_risk": -2.40,
}


@dataclass(frozen=True, slots=True)
class ImpactCandidate:
    """One possible next operation and its current impact model."""

    candidate_id: str
    operation: str
    operation_class: str
    expected_delta: str
    features: Mapping[str, float]
    evidence_refs: tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ImpactDecision:
    task_id: str
    mission_sha256: str
    operation_class: str
    state_version: str
    selected_candidate_id: str
    selected_operation: str
    selected_expected_delta: str
    score: float
    contributions: Mapping[str, float]
    ranked_candidate_ids: tuple[str, ...]
    rejected_candidate_ids: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    decision_sha256: str
    pressure_level: str = "normal"
    pressure_score: float = 0.0
    pressure_reasons: tuple[str, ...] = ()
    prosecution_eligible: bool = False
    rejection_reasons: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ImpactAttempt:
    """Owning-provider receipt for a previous attempted action.

    An authenticated APEX/Spiral journal, not an assistant summary, must supply
    these receipts in a resumed worker. This is a replay/eligibility check, not
    another action ranker or storage system.
    """
    mission_sha256: str
    candidate_id: str
    method_id: str
    source_state_ref: str
    stage: str
    provider_ref: str
    after_state_ref: str | None = None
    readback_ref: str | None = None
    source_class: str = "provider"

    def verify_claim(self) -> None:
        if not isinstance(self.mission_sha256, str) or len(self.mission_sha256) != 64:
            raise ImpactSelectionViolation("attempt requires exact mission SHA256")
        if not all(char in "0123456789abcdef" for char in self.mission_sha256):
            raise ImpactSelectionViolation("attempt mission digest must be hexadecimal")
        for name in ("candidate_id", "method_id", "source_state_ref", "provider_ref"):
            value = _required_text(getattr(self, name), name)
            if name.endswith("_ref") and (":" not in value or
                                          not all(value.split(":", 1))):
                raise ImpactSelectionViolation(f"{name} must be kind:locator")
        stages = {"BLOCKED", "NO_DELTA", "ATTEMPTED", "INTERMEDIATE",
                  "VERIFIED_MATERIAL_DELTA", "HUMAN_OUTCOME"}
        if self.stage not in stages:
            raise ImpactSelectionViolation(f"unknown provider stage: {self.stage}")
        if self.stage in {"VERIFIED_MATERIAL_DELTA", "HUMAN_OUTCOME"}:
            if self.source_class != "source_native":
                raise ImpactSelectionViolation("native source proof required for outcome")
            if not self.readback_ref or not self.after_state_ref:
                raise ImpactSelectionViolation("native independent readback and after-state required")
            if self.after_state_ref == self.source_state_ref:
                raise ImpactSelectionViolation("no mission state delta: not a verified outcome")
            for ref in (self.provider_ref, self.readback_ref):
                kind, sep, locator = ref.partition(":")
                if not sep or not locator or kind in {
                    "assistant", "report", "summary", "matrix", "artifact", "plan", "ledger"
                }:
                    raise ImpactSelectionViolation("native provider receipts, not assistant artifacts, required")


class ContinuousImpactSelector:
    """Select the strongest current operation by mission impact.

    Call ``select`` again whenever a material tool result, source update,
    verification result, failure, correction, or target-state change alters the
    situation. Re-evaluation replaces the prior decision for execution purposes;
    history remains inspectable.
    """

    def __init__(
        self,
        engine: AdaptiveIntelligenceEngine | None = None,
        *,
        model_state_path: str | Path | None = None,
    ) -> None:
        if engine is None:
            # Runtime operators may bind one persistent path across workers.
            # Without that explicit binding, legacy in-memory behavior remains.
            configured = model_state_path or os.environ.get(
                "GLACIEREQ_APEX_LEARNING_STATE_PATH"
            )
            if configured:
                path = Path(configured)
                engine = AdaptiveIntelligenceEngine(model_state_path=path)
                if not path.exists():
                    engine.ranker.weights.update(IMPACT_WEIGHTS)
            else:
                weights = dict(DEFAULT_WEIGHTS)
                weights.update(IMPACT_WEIGHTS)
                engine = AdaptiveIntelligenceEngine(ranker=AdaptiveRanker(weights=weights))
        self.engine = engine
        self._history: list[ImpactDecision] = []

    def select(
        self,
        *,
        task_id: str,
        mission: str,
        operation_class: str,
        state_version: str,
        candidates: Sequence[ImpactCandidate],
        pressure: ProsecutionPressure | None = None,
        prior_attempts: Sequence[ImpactAttempt] = (),
        require_authenticated_frontier: bool = False,
    ) -> ImpactDecision:
        task = _required_text(task_id, "task_id")
        mission_text = _required_text(mission, "mission")
        bound_operation = _required_text(operation_class, "operation_class")
        version = _required_text(state_version, "state_version")
        if not candidates:
            raise ImpactSelectionViolation("at least one candidate operation is required")

        active_mission_sha = _digest(mission_text)
        attempts: dict[tuple[str, str, str], ImpactAttempt] = {}
        for attempt in prior_attempts:
            attempt.verify_claim()
            if attempt.mission_sha256 != active_mission_sha:
                raise ImpactSelectionViolation(
                    "recovered attempt belongs to a different mission; do not replay"
                )
            attempts[(attempt.candidate_id, attempt.method_id, attempt.source_state_ref)] = attempt
        # Source-/authority-bound selection is mandatory for continuity workers
        # that assert require_authenticated_frontier. Legacy callers stay compatible.
        guard = require_authenticated_frontier or bool(prior_attempts)
        seen: set[str] = set()
        eligible: list[ImpactCandidate] = []
        rejected: list[str] = []
        rejection_reasons: dict[str, str] = {}
        for candidate in candidates:
            candidate_id = _required_text(candidate.candidate_id, "candidate_id")
            if candidate_id in seen:
                raise ImpactSelectionViolation(f"duplicate candidate_id: {candidate_id}")
            seen.add(candidate_id)
            _required_text(candidate.operation, "candidate.operation")
            _required_text(candidate.expected_delta, "candidate.expected_delta")
            candidate_class = _required_text(
                candidate.operation_class, "candidate.operation_class"
            )
            if candidate_class != bound_operation:
                rejected.append(candidate_id)
                rejection_reasons[candidate_id] = "operation class differs from Operator-bound task"
                continue
            meta = candidate.metadata
            if guard:
                source_ref = meta.get("source_state_ref")
                method_id = meta.get("method_id")
                flags = ("authorized", "external_effect",
                         "external_effect_authorized", "already_completed")
                if (
                    not isinstance(source_ref, str)
                    or ":" not in source_ref
                    or not all(source_ref.split(":", 1))
                    or not isinstance(method_id, str)
                    or not method_id.strip()
                    or any(type(meta.get(name)) is not bool for name in flags)
                ):
                    rejected.append(candidate_id)
                    rejection_reasons[candidate_id] = "missing authenticated source/method/authorization metadata"
                    continue
                if meta["already_completed"]:
                    rejected.append(candidate_id)
                    rejection_reasons[candidate_id] = "completed work is not a fresh frontier"
                    continue
                if not meta["authorized"]:
                    rejected.append(candidate_id)
                    rejection_reasons[candidate_id] = "no explicit or standing Operator authorization"
                    continue
                if meta["external_effect"] and not meta["external_effect_authorized"]:
                    rejected.append(candidate_id)
                    rejection_reasons[candidate_id] = "external effect requires distinct Operator authorization"
                    continue
                key = candidate_id, method_id, source_ref
                if key in attempts:
                    rejected.append(candidate_id)
                    rejection_reasons[candidate_id] = (
                        "unchanged previous " + attempts[key].stage.lower()
                        + " action/method/source; reroute or recover a material delta"
                    )
                    continue
            elif meta.get("external_effect") is True and meta.get("external_effect_authorized") is not True:
                # Safety invariant even for legacy callers: a marked external
                # effect cannot be elevated through impact score alone.
                rejected.append(candidate_id)
                rejection_reasons[candidate_id] = "external effect requires distinct Operator authorization"
                continue
            eligible.append(candidate)

        if not eligible:
            raise ImpactSelectionViolation(
                "no fresh authorized candidate for this mission; "
                "preserve exact blockers and discover another lawful route. "
                "Exhaustion of candidate routes is not mission completion "
                "(legacy: no candidate preserves the bound Operator operation class)"
            )

        ranking = self.engine.rank(
            [self._to_adaptive(candidate, pressure=pressure) for candidate in eligible]
        )
        if not ranking:
            raise ImpactSelectionViolation("impact ranker returned no eligible candidate")

        selected_rank = ranking[0]
        selected = _candidate_by_id(eligible, selected_rank.candidate.candidate_id)
        decision_payload = {
            "task_id": task,
            "mission_sha256": _digest(mission_text),
            "operation_class": bound_operation,
            "state_version": version,
            "selected_candidate_id": selected.candidate_id,
            "selected_operation": selected.operation,
            "selected_expected_delta": selected.expected_delta,
            "score": selected_rank.score,
            "contributions": dict(sorted(selected_rank.contributions.items())),
            "ranked_candidate_ids": [row.candidate.candidate_id for row in ranking],
            "rejected_candidate_ids": rejected,
            "rejection_reasons": dict(sorted(rejection_reasons.items())),
            "evidence_refs": list(selected.evidence_refs),
            "pressure_level": pressure.level.value if pressure is not None else "normal",
            "pressure_score": pressure.score if pressure is not None else 0.0,
            "pressure_reasons": list(pressure.reasons) if pressure is not None else [],
            "prosecution_eligible": (
                pressure.prosecution_eligible if pressure is not None else False
            ),
        }
        decision = ImpactDecision(
            task_id=task,
            mission_sha256=decision_payload["mission_sha256"],
            operation_class=bound_operation,
            state_version=version,
            selected_candidate_id=selected.candidate_id,
            selected_operation=selected.operation,
            selected_expected_delta=selected.expected_delta,
            score=selected_rank.score,
            contributions=decision_payload["contributions"],
            ranked_candidate_ids=tuple(decision_payload["ranked_candidate_ids"]),
            rejected_candidate_ids=tuple(rejected),
            evidence_refs=tuple(selected.evidence_refs),
            decision_sha256=_digest(_canonical_json(decision_payload)),
            pressure_level=decision_payload["pressure_level"],
            pressure_score=decision_payload["pressure_score"],
            pressure_reasons=tuple(decision_payload["pressure_reasons"]),
            prosecution_eligible=decision_payload["prosecution_eligible"],
            rejection_reasons=dict(sorted(rejection_reasons.items())),
        )
        self._history.append(decision)
        return decision

    def record_verified_outcome(
        self,
        *,
        decision: ImpactDecision,
        candidates: Sequence[ImpactCandidate],
        success: bool,
        reason: str,
        provider_attempt: ImpactAttempt,
        verify_native_readback: Callable[[ImpactAttempt], bool],
    ) -> None:
        """Learn only from authenticated, outcome-specific provider evidence.

        The owning host must authenticate the provider journal before passing
        an ImpactAttempt. A success boolean, assistant report, or local
        checkpoint cannot by itself teach the next worker that work succeeded.
        """
        if type(success) is not bool or not isinstance(provider_attempt, ImpactAttempt):
            raise ImpactSelectionViolation("verified learning requires boolean success and native provider attempt")
        provider_attempt.verify_claim()
        selected = _candidate_by_id(candidates, decision.selected_candidate_id)
        if (selected.operation != decision.selected_operation
                or selected.expected_delta != decision.selected_expected_delta
                or selected.operation_class != decision.operation_class
                or provider_attempt.candidate_id != selected.candidate_id
                or provider_attempt.mission_sha256 != decision.mission_sha256):
            raise ImpactSelectionViolation("learning receipt does not match the selected mission operation")
        if provider_attempt.source_class != "source_native":
            raise ImpactSelectionViolation("verified learning requires source-native provider evidence")
        # The receipt shape is necessary but insufficient. The owning host must
        # independently read the provider's actual current state; no Boolean
        # in a candidate or locally fabricated receipt can establish that.
        if not callable(verify_native_readback) or verify_native_readback(provider_attempt) is not True:
            raise ImpactSelectionViolation("provider-native independent readback not verified")
        if success:
            if provider_attempt.stage not in {"VERIFIED_MATERIAL_DELTA", "HUMAN_OUTCOME"}:
                raise ImpactSelectionViolation("cannot reinforce an action without verified outcome evidence")
            if provider_attempt.stage == "VERIFIED_MATERIAL_DELTA":
                # A source delta can be valid intermediate progress without
                # completing the Operator's mission. Retain its journal receipt,
                # but never train the ranker that the mission succeeded.
                return
        elif provider_attempt.stage not in {"BLOCKED", "NO_DELTA"}:
            raise ImpactSelectionViolation("negative outcome must be a provider-confirmed blocked/no-delta state")
        self.engine.record_outcome(
            task_id=decision.task_id,
            candidate=self._to_adaptive(selected),
            reward=1.0 if success else -1.0,
            reason=_required_text(reason, "reason"),
            metadata={
                "decision_sha256": decision.decision_sha256,
                "state_version": decision.state_version,
                "provider_ref": provider_attempt.provider_ref,
                "readback_ref": provider_attempt.readback_ref,
                "source_state_ref": provider_attempt.source_state_ref,
                "after_state_ref": provider_attempt.after_state_ref,
                "native_stage": provider_attempt.stage,
            },
            verify_outcome=(lambda: verify_native_readback(provider_attempt))
            if success else None,
        )

    def record_operator_correction(
        self,
        *,
        decision: ImpactDecision,
        candidates: Sequence[ImpactCandidate],
        reason: str,
    ) -> None:
        """Apply the Operator's explicit failure feedback to future selection."""
        selected = _candidate_by_id(candidates, decision.selected_candidate_id)
        self.engine.record_operator_correction(
            task_id=decision.task_id,
            candidate=self._to_adaptive(selected),
            reason=_required_text(reason, "reason"),
            metadata={
                "decision_sha256": decision.decision_sha256,
                "state_version": decision.state_version,
            },
        )

    def history(self) -> tuple[ImpactDecision, ...]:
        return tuple(self._history)

    @staticmethod
    def assess_pressure(**signals: Any) -> ProsecutionPressure:
        """Build evidence-gated escalation pressure from observed runtime signals."""
        return assess_prosecution_pressure(ProsecutionSignal(**signals))

    @staticmethod
    def execution_frame(decision: ImpactDecision) -> dict[str, Any]:
        return {
            "role": "system",
            "type": "continuous_impact_selection",
            "content": (
                "CONTINUOUS IMPACT SELECTION IS BOUND FOR THIS STEP. "
                f"Operation class: {decision.operation_class}. "
                f"Selected operation: {decision.selected_operation}. "
                f"Expected mission delta: {decision.selected_expected_delta}. "
                f"Pressure level: {decision.pressure_level}; "
                f"prosecution eligible: {decision.prosecution_eligible}. "
                "Execute this selected operation; do not replace it with planning, "
                "rediscovery, rule creation, or another meta-operation. Re-evaluate "
                "after any material state change. "
                f"Decision receipt: {decision.decision_sha256}."
            ),
        }

    def _to_adaptive(
        self,
        candidate: ImpactCandidate,
        *,
        pressure: ProsecutionPressure | None = None,
    ) -> AdaptiveCandidate:
        features = {str(name): float(value) for name, value in candidate.features.items()}
        if pressure is not None:
            features = pressure_adjusted_features(
                features,
                metadata=candidate.metadata,
                pressure=pressure,
            )
        features["task_relevance"] = max(features.get("task_relevance", 0.0), 1.0)
        features["operator_alignment"] = max(
            features.get("operator_alignment", 0.0), 1.0
        )
        return AdaptiveCandidate(
            candidate_id=candidate.candidate_id,
            kind="action",
            features=features,
            metadata={
                "operation": candidate.operation,
                "expected_delta_sha256": _digest(candidate.expected_delta),
                **dict(candidate.metadata),
            },
        )


def _candidate_by_id(
    candidates: Sequence[ImpactCandidate], candidate_id: str
) -> ImpactCandidate:
    for candidate in candidates:
        if candidate.candidate_id == candidate_id:
            return candidate
    raise ImpactSelectionViolation(f"candidate not found: {candidate_id}")


def _required_text(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ImpactSelectionViolation(f"{field_name} must be non-empty")
    return value.strip()


def _canonical_json(value: Mapping[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()
