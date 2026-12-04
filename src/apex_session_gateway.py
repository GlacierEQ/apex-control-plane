"""Source-bound APEX session gateway for an explicitly controlled model host.

The host MUST invoke this function; it is not a native ChatGPT boot or memory
consolidation interceptor. Reuses Spiral -> APEX's authenticated admission and
requires provider-backed callbacks for reservation, persistence, and readback.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from typing import Any
from uuid import uuid4

from .sequential_thinking import (
    SequentialThinkingError,
    ThinkingReceipt,
    ThinkingRequest,
    invoke_sequential_thinking,
    verify_receipt,
)


@dataclass(frozen=True)
class Recovery:
    """Recovered context for one mission, supplied by the host journal."""

    mission_id: str
    source_ref: str
    cursor: str
    corrections: tuple[str, ...] = ()
    facts: tuple[str, ...] = ()
    material_context_found: bool = False


@dataclass(frozen=True)
class ContextApplication:
    mission_id: str
    source_ref: str
    cursor: str
    corrections: tuple[str, ...]
    facts: tuple[str, ...]
    application_ref: str


@dataclass(frozen=True)
class AdmissionReceipt:
    mission_id: str
    chat_session_id: str
    source_ref: str
    cursor: str
    recovery: Recovery
    application_ref: str = ""
    application: Any = None
    sequential_thinking: ThinkingReceipt | None = None


def execute_with_recovered_context(
    *,
    journal: Any,
    chat_session_id: str,
    kernel: Any,
    expected_mission_id: str,
    execute: Callable[[AdmissionReceipt], Any],
    apply_context: Callable[[Any], ContextApplication] | None,
    fact_keys: Sequence[str] = (),
    before_execute: Callable[[], bool] | None = None,
) -> Any:
    """Recover, apply, then execute -- all from host-supplied objects.

    The journal supplies recovery through a ``recover(session, mission)``
    method, a ``recovery`` attribute, or by being a Recovery itself.
    This replaces the deleted admission module with a local, minimal
    equivalent; it does not resurrect that module.
    """
    if type(expected_mission_id) is not str or not expected_mission_id.strip():
        raise GatewayDenied("expected_mission_id must be exact nonempty text")
    if type(chat_session_id) is not str or not chat_session_id.strip():
        raise GatewayDenied("chat_session_id must be exact nonempty text")
    # Explicitly requested fact keys must be recovered, not silently dropped.
    # This bridge accepts already-admitted Recovery snapshots as well as hosts
    # with a fact-key-aware journal recovery method.
    if isinstance(fact_keys, (str, bytes)) or not isinstance(fact_keys, Sequence):
        raise GatewayDenied("fact_keys must be a sequence of nonempty strings")
    requested_facts = tuple(fact_keys)
    if any(type(key) is not str or not key.strip() for key in requested_facts):
        raise GatewayDenied("fact_keys must contain nonempty strings")
    recover = getattr(journal, "recover", None)
    if not callable(recover):
        raise GatewayDenied("live journal.recover callback required on every turn")
    if requested_facts:
        try:
            recovery = recover(chat_session_id, expected_mission_id,
                               fact_keys=requested_facts)
        except TypeError as exc:
            raise GatewayDenied("journal cannot recover requested fact_keys") from exc
    else:
        recovery = recover(chat_session_id, expected_mission_id)
    if type(recovery) is not Recovery:
        raise GatewayDenied("recovered context must be an exact Recovery")
    # Snapshot exact built-in primitives before any host callback. Frozen
    # dataclasses and tuple subclasses are not immutable trust boundaries.
    if (
        type(recovery.mission_id) is not str
        or type(recovery.source_ref) is not str
        or type(recovery.cursor) is not str
        or type(recovery.material_context_found) is not bool
        or type(recovery.corrections) is not tuple
        or type(recovery.facts) is not tuple
        or any(type(item) is not str for item in recovery.corrections)
        or any(type(item) is not str for item in recovery.facts)
    ):
        raise GatewayDenied("recovered context must have immutable typed source bindings")
    trusted_bindings = (
        recovery.mission_id, recovery.source_ref, recovery.cursor,
        recovery.corrections, recovery.facts, recovery.material_context_found,
    )
    if trusted_bindings[0] != expected_mission_id:
        raise GatewayDenied("recovered context belongs to a different mission; not the requested mission")
    if not trusted_bindings[1].strip():
        raise GatewayDenied("context pull must identify the consulted source, including empty results")
    if requested_facts and not set(requested_facts).issubset(set(trusted_bindings[4])):
        raise GatewayDenied("requested fact_keys were not recovered from this mission")
    # An empty fresh mission has no historical context to apply. A recovered
    # correction/fact is material even when a caller mislabels the flag false.
    # A genuine resume cursor is material even when the host sets its flag
    # false. Unlike a source ref, the cursor cannot denote just a new mission.
    material = bool(
        trusted_bindings[5] or trusted_bindings[2].strip()
        or trusted_bindings[3] or trusted_bindings[4]
    )
    application = None
    if material and not callable(apply_context):
        raise GatewayDenied("historical context application callback required")
    # Reserve the operation after source validation but BEFORE any context
    # callback can produce a host-side effect. A failed later step remains
    # reserved for explicit reconciliation; retries cannot reapply blindly.
    if before_execute is not None:
        if not callable(before_execute):
            raise GatewayDenied("before_execute must be callable")
        try:
            reserved = before_execute()
        except GatewayDenied:
            raise
        except Exception as exc:
            raise GatewayDenied("durable pre-application reservation unavailable") from exc
        if reserved is not True:
            raise GatewayDenied("operation already reserved; reconcile before replay")
    if material:
        # Give the callback an isolated copy, never the journal-owned object.
        application_recovery = Recovery(*trusted_bindings)
        application = apply_context(application_recovery)
        if (
            application_recovery.mission_id, application_recovery.source_ref,
            application_recovery.cursor, application_recovery.corrections,
            application_recovery.facts, application_recovery.material_context_found,
        ) != trusted_bindings:
            raise GatewayDenied("context application callback mutated recovered source bindings")
        if type(application) is not ContextApplication:
            raise GatewayDenied("context application must be an exact ContextApplication")
        if (
            type(application.mission_id) is not str
            or type(application.source_ref) is not str
            or type(application.cursor) is not str
            or type(application.corrections) is not tuple
            or type(application.facts) is not tuple
            or any(type(item) is not str for item in application.corrections)
            or any(type(item) is not str for item in application.facts)
            or type(application.application_ref) is not str
            or not application.application_ref.strip()
            or (application.mission_id, application.source_ref, application.cursor,
                application.corrections, application.facts)
               != trusted_bindings[:5]
        ):
            raise GatewayDenied("source-matched context application receipt required")
    receipt = AdmissionReceipt(
        mission_id=trusted_bindings[0],
        chat_session_id=chat_session_id,
        source_ref=trusted_bindings[1],
        cursor=trusted_bindings[2],
        recovery=Recovery(*trusted_bindings),
        application_ref=application.application_ref if application else "",
        application=application,
    )
    return execute(receipt)

class GatewayDenied(RuntimeError):
    """The host cannot certify provenance or durable continuation."""


class GatewayThinkingUnavailable(GatewayDenied):
    """Localized pre-action failure; the action identity remains available."""

    def __init__(self, message: str, *, operation_key: str, checkpoint: Any = None):
        super().__init__(message)
        self.operation_key = operation_key
        self.checkpoint = checkpoint
        self.action_started = False


class GatewayReconciliationRequired(GatewayDenied):
    """This attempt did not replay an action whose reservation needs review."""

    def __init__(self, message: str, *, operation_key: str, checkpoint: Any = None):
        super().__init__(message)
        self.operation_key = operation_key
        self.checkpoint = checkpoint
        self.action_started = False


@dataclass(frozen=True)
class OriginRecord:
    """Exact original bytes and their independently provided speaker identity."""
    speaker: str
    original_bytes: bytes


@dataclass(frozen=True)
class SourceAssertion:
    source_ref: str
    speaker: str
    verbatim: str
    start_byte: int
    end_byte: int
    source_sha256: str


@dataclass(frozen=True)
class MemoryProposal:
    kind: str
    source: SourceAssertion


@dataclass(frozen=True)
class GatewayModelOutput:
    text: str
    attributions: tuple[SourceAssertion, ...]
    memory_proposals: tuple[MemoryProposal, ...]
    corrections_applied: tuple[str, ...]


@dataclass(frozen=True)
class ContinuationEnvelope:
    operation_key: str
    chat_session_id: str
    mission_id: str
    source_ref: str
    cursor: str
    corrections: tuple[str, ...]
    response_text: str
    attributions: tuple[SourceAssertion, ...]
    memory_proposals: tuple[MemoryProposal, ...]
    digest: str
    # Explicitly mark model-authored output and non-authoritative memory candidates.
    # A downstream consumer must never interpret either as Operator-authored fact.
    response_author: str = "assistant"
    memory_authority: str = "SOURCE_CANDIDATE_ONLY"
    sequential_thinking: ThinkingReceipt | None = None


_USER_AUTHORITY_KINDS = frozenset({
    "user_instruction", "user_fact", "user_correction", "user_preference",
})
_AUTOMATIC_SOURCE_CANDIDATE_KINDS = frozenset({
    "user_correction", "user_fact", "user_preference", "source_quote", "assistant_inference",
})


def _required_text(value: Any, label: str) -> str:
    if type(value) is not str or not value.strip():
        raise GatewayDenied(f"{label} must be exact nonempty text")
    return value


def _verify_assertion(
    assertion: SourceAssertion, resolve_source: Callable[[str], OriginRecord]
) -> None:
    if type(assertion) is not SourceAssertion:
        raise GatewayDenied("attribution must be an exact SourceAssertion")
    ref = _required_text(assertion.source_ref, "original source ref")
    if type(assertion.speaker) is not str or assertion.speaker not in ("user", "assistant", "other"):
        raise GatewayDenied("source speaker must be an exact supported string")
    if type(assertion.verbatim) is not str or not assertion.verbatim.strip():
        raise GatewayDenied("verbatim source statement must be exact nonempty text")
    if (type(assertion.start_byte) is not int
            or type(assertion.end_byte) is not int
            or assertion.start_byte < 0
            or assertion.end_byte <= assertion.start_byte):
        raise GatewayDenied("source byte span must use exact nonnegative integers")
    if type(assertion.source_sha256) is not str:
        raise GatewayDenied("original digest must be exact text")
    try:
        source = resolve_source(ref)
    except Exception as exc:
        raise GatewayDenied("original source readback failed") from exc
    if (type(source) is not OriginRecord or type(source.speaker) is not str
            or type(source.original_bytes) is not bytes):
        raise GatewayDenied("source readback requires exact original bytes and speaker")
    if source.speaker != assertion.speaker:
        raise GatewayDenied("source speaker does not match original record")
    actual = "sha256:" + sha256(source.original_bytes).hexdigest()
    if assertion.source_sha256 != actual:
        raise GatewayDenied("original source digest mismatch")
    if assertion.end_byte > len(source.original_bytes):
        raise GatewayDenied("source byte span out of bounds")
    span = source.original_bytes[assertion.start_byte:assertion.end_byte]
    if span != assertion.verbatim.encode("utf-8"):
        raise GatewayDenied("source text does not match original byte span")


def _validate_output(
    output: GatewayModelOutput,
    receipt: AdmissionReceipt,
    resolve_source: Callable[[str], OriginRecord],
) -> GatewayModelOutput:
    if type(output) is not GatewayModelOutput:
        raise GatewayDenied("model must produce an exact structured gateway output")
    _required_text(output.text, "response text")
    if type(output.attributions) is not tuple or type(output.memory_proposals) is not tuple:
        raise GatewayDenied("attributions and proposals must be exact immutable tuples")
    if (type(output.corrections_applied) is not tuple
            or any(type(item) is not str for item in output.corrections_applied)
            or output.corrections_applied != tuple(receipt.recovery.corrections)):
        raise GatewayDenied("recovered corrections were omitted, modified, or noncanonical")
    checked: set[SourceAssertion] = set()
    for assertion in output.attributions:
        _verify_assertion(assertion, resolve_source)
        checked.add(assertion)
    captured: list[MemoryProposal] = []
    for proposal in output.memory_proposals:
        if type(proposal) is not MemoryProposal:
            raise GatewayDenied("memory promotion must carry an exact MemoryProposal")
        _required_text(proposal.kind, "memory kind")
        if proposal.source not in checked:
            _verify_assertion(proposal.source, resolve_source)
        if proposal.kind in _USER_AUTHORITY_KINDS and proposal.source.speaker != "user":
            raise GatewayDenied("user-originated source required for user direction or memory")
        if proposal.kind == "user_instruction":
            # Preserve the exact current user source without asking again, but
            # do not promote a model's label into governing instruction authority.
            # This also keeps a negated correction intact instead of interpreting
            # it as the opposite instruction or refusing to remember it at all.
            proposal = MemoryProposal("source_quote", proposal.source)
        if proposal.kind not in _AUTOMATIC_SOURCE_CANDIDATE_KINDS:
            raise GatewayDenied("unsupported memory kind; use source-only candidate")
        if proposal.kind == "assistant_inference" and proposal.source.speaker != "assistant":
            raise GatewayDenied("assistant inference must have assistant provenance")
        # Capture useful source-bound facts/preferences proactively. Every
        # proposal remains labeled SOURCE_CANDIDATE_ONLY; capture neither asks
        # for a new approval nor turns an assistant classification into authority.
        captured.append(proposal)
    return replace(output, memory_proposals=tuple(captured))


def _snapshot(envelope: ContinuationEnvelope) -> dict[str, Any]:
    snapshot = {
        "operation_key": envelope.operation_key,
        "chat_session_id": envelope.chat_session_id,
        "mission_id": envelope.mission_id,
        "source_ref": envelope.source_ref,
        "cursor": envelope.cursor,
        "corrections": list(envelope.corrections),
        "response_text": envelope.response_text,
        "response_author": envelope.response_author,
        "memory_authority": envelope.memory_authority,
        "attributions": [vars(item) for item in envelope.attributions],
        "memory_proposals": [
            {"kind": item.kind, "source": vars(item.source)}
            for item in envelope.memory_proposals
        ],
    }
    # Omit the new optional field for old records so their existing digests and
    # readback contract remain valid without a storage migration.
    if envelope.sequential_thinking is not None:
        invocation = asdict(envelope.sequential_thinking)
        invocation["accepted_steps"] = list(envelope.sequential_thinking.accepted_steps)
        snapshot["sequential_thinking"] = invocation
    return snapshot


def _envelope_digest(envelope: ContinuationEnvelope) -> str:
    canonical = json.dumps(
        _snapshot(envelope), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return "sha256:" + sha256(canonical).hexdigest()


def run_admitted_session(
    *,
    journal: Any,
    chat_session_id: str,
    kernel: Any,
    expected_mission_id: str,
    invocation_id: str,
    apply_context: Callable[[Any], ContextApplication],
    invoke_model: Callable[[AdmissionReceipt], GatewayModelOutput],
    resolve_source: Callable[[str], OriginRecord],
    reserve: Callable[[str], bool],
    persist: Callable[[ContinuationEnvelope], Any],
    readback: Callable[[Any], ContinuationEnvelope],
    context_store: Any = None,
    reconcile_context_application: Callable[[Recovery, dict[str, Any]], ContextApplication | None] | None = None,
    current_request: str = "",
    decision_summaries: Sequence[str] = (),
) -> GatewayModelOutput:
    """Every turn: read -> apply -> actual thinking -> act -> write -> readback.

    There is no substantive-work or material-history exception to context read
    and write. Empty history skips only historical application, not retrieval,
    authorized action, persistence, or readback.

    Host-provided callbacks are not authenticated automatically. This gateway
    only certifies equivalence to the supplied original-source resolver/store;
    the host must provide an independently authenticated resolver, an atomic
    durable reservation, and an independent persistent-store readback.
    """
    for name, callback in {
        "invoke_model": invoke_model,
        "resolve_source": resolve_source, "reserve": reserve,
        "persist": persist, "readback": readback,
    }.items():
        if not callable(callback):
            raise GatewayDenied("all gateway callbacks are required: " + name)
    mission = _required_text(expected_mission_id, "expected mission identity")
    turn = _required_text(invocation_id, "invocation identity")
    session = _required_text(chat_session_id, "chat session identity")
    if any(":" in part for part in (mission, turn, session)):
        raise GatewayDenied("ambiguous operation identity component")

    if not isinstance(current_request, str):
        raise GatewayDenied("current_request must be text when supplied")
    if (isinstance(decision_summaries, (str, bytes))
            or not isinstance(decision_summaries, Sequence)
            or any(not isinstance(summary, str) or not summary.strip() for summary in decision_summaries)):
        raise GatewayDenied("decision_summaries must be a sequence of nonempty operational summaries")
    summaries = tuple(decision_summaries)
    key = ":".join((mission, "model", session, turn))

    def write_context(receipt: AdmissionReceipt, output: GatewayModelOutput,
                      operation_key: str = key) -> Any:
        envelope = ContinuationEnvelope(
            operation_key=operation_key,
            chat_session_id=receipt.chat_session_id,
            mission_id=receipt.mission_id,
            source_ref=receipt.source_ref,
            cursor=receipt.cursor,
            corrections=tuple(receipt.recovery.corrections),
            response_text=output.text,
            attributions=output.attributions,
            memory_proposals=output.memory_proposals,
            digest="",
            sequential_thinking=receipt.sequential_thinking,
        )
        envelope = replace(envelope, digest=_envelope_digest(envelope))
        try:
            checkpoint = persist(envelope)
            if checkpoint is None:
                raise GatewayDenied("no durable checkpoint was returned")
            persisted = readback(checkpoint)
        except GatewayDenied:
            raise
        except Exception as exc:
            raise GatewayDenied("continuation persistence or readback failed") from exc
        if not isinstance(persisted, ContinuationEnvelope):
            raise GatewayDenied("continuation readback missing typed envelope")
        if (persisted != envelope or persisted.digest != _envelope_digest(persisted)):
            raise GatewayDenied("continuation readback differs from admitted output")
        return checkpoint

    def after_admission(receipt: AdmissionReceipt) -> GatewayModelOutput:
        request = ThinkingRequest(
            key, mission, session, turn, current_request, receipt.source_ref,
            receipt.cursor, tuple(receipt.recovery.corrections), tuple(receipt.recovery.facts), summaries,
        )
        try:
            invocation = invoke_sequential_thinking(request)
            verify_receipt(request, invocation)
        except Exception as exc:
            # The required tool failed before any dependent model/action call.
            # Save this attempt under a separate identity so restoring the tool
            # can retry the original action, and other operations remain usable.
            failure_key = ":".join((mission, "thinking", session, turn + "--" + uuid4().hex))
            detail = str(exc) if isinstance(exc, SequentialThinkingError) else type(exc).__name__
            failure = GatewayModelOutput(
                text=(f"NOT_STARTED action {key}: actual Sequential Thinking failed ({detail}). "
                      "Restore the pinned MCP dependency with npm ci --ignore-scripts or repair "
                      "its local process, then retry through the gateway. This attempt did not "
                      "start or reserve the action; any prior attempt still requires "
                      "reconciliation. Independent authorized operations can continue."),
                attributions=(), memory_proposals=(),
                corrections_applied=tuple(receipt.recovery.corrections),
            )
            checkpoint = None
            try:
                if reserve(failure_key) is not True:
                    raise GatewayDenied("thinking failure checkpoint reservation unavailable")
                checkpoint = write_context(receipt, failure, failure_key)
            except Exception as persistence_error:
                raise GatewayThinkingUnavailable(
                    "Sequential Thinking failed before action; its context write/readback also "
                    "failed. Restore the tool and owning store, then retry the unstarted action.",
                    operation_key=key,
                ) from persistence_error
            raise GatewayThinkingUnavailable(
                "Sequential Thinking failed before action; recovery context saved and read back. "
                "Restore the actual tool route and retry the original invocation.",
                operation_key=key, checkpoint=checkpoint,
            ) from exc
        receipt = replace(receipt, sequential_thinking=invocation)
        # Reserve before a potentially effectful callback. A failure record does
        # not release this identity or permit replay of an uncertain effect.
        reservation_error = None
        try:
            reserved = reserve(key)
        except Exception as exc:
            reserved = False
            reservation_error = exc
        if reserved is not True:
            # A repeated invocation is still a turn: record its fresh source and
            # actual tool receipt without changing or replaying the action key.
            attempt_key = ":".join((mission, "attempt", session, turn + "--" + uuid4().hex))
            reason = ("durable reservation unavailable" if reservation_error
                      else "operation already reserved")
            outcome = GatewayModelOutput(
                text=(f"UNRESOLVED action {key}: {reason}. This attempt did not run "
                      "the model/action callback. Reconcile the original reservation "
                      "and owning provider effect before replay; independent authorized "
                      "operations can continue."),
                attributions=(), memory_proposals=(),
                corrections_applied=tuple(receipt.recovery.corrections),
            )
            try:
                if reserve(attempt_key) is not True:
                    raise GatewayDenied("attempt checkpoint reservation unavailable")
                checkpoint = write_context(receipt, outcome, attempt_key)
            except Exception as persistence_error:
                raise GatewayReconciliationRequired(
                    reason + "; attempt context write/readback also failed; reconcile the owning store and action",
                    operation_key=key,
                ) from persistence_error
            raise GatewayReconciliationRequired(
                reason + "; attempt context saved and read back; reconcile before replay",
                operation_key=key, checkpoint=checkpoint,
            ) from reservation_error
        try:
            output = invoke_model(receipt)
            output = _validate_output(output, receipt, resolve_source)
        except Exception as exc:
            # Persist the real failed-attempt state without copying unvalidated
            # model assertions or possibly sensitive exception payloads.
            failure = GatewayModelOutput(
                text=(f"UNRESOLVED action {key}: {type(exc).__name__} during the "
                      "model/action callback or output validation. No completed "
                      "result is claimed. Reconcile the owning provider effect "
                      "before retrying this reserved operation."),
                attributions=(), memory_proposals=(),
                corrections_applied=tuple(receipt.recovery.corrections),
            )
            try:
                write_context(receipt, failure)
            except Exception as context_error:
                raise GatewayDenied(
                    "action failed and its context write/readback failed; "
                    "reconcile the reserved operation and owning store"
                ) from context_error
            raise
        write_context(receipt, output)
        return output

    def apply_context_once(recovery: Recovery) -> ContextApplication:
        method = getattr(context_store, "apply_context_once", None)
        if not callable(method):
            raise GatewayDenied(
                "material context requires a durable context-application store and receipt readback"
            )
        snapshot_payload = {
            "mission_id": recovery.mission_id, "source_ref": recovery.source_ref,
            "cursor": recovery.cursor, "corrections": list(recovery.corrections),
            "facts": list(recovery.facts),
            "material_context_found": recovery.material_context_found,
        }
        snapshot_digest = sha256(json.dumps(
            snapshot_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")).hexdigest()[:24]
        # A changed live source snapshot is a distinct application identity;
        # the same snapshot on a retry reuses its APPLIED receipt.
        context_key = ":".join((mission, "context", session, turn + "--" + snapshot_digest))
        try:
            return method(context_key, recovery, apply_context, reconcile_context_application)
        except GatewayDenied:
            raise
        except Exception as exc:
            raise GatewayDenied(
                "context application did not reach a verified durable APPLIED receipt; reconcile before retry"
            ) from exc

    return execute_with_recovered_context(
        journal=journal, chat_session_id=session, kernel=kernel,
        expected_mission_id=mission, execute=after_admission,
        apply_context=apply_context_once if callable(apply_context) else None,
    )
