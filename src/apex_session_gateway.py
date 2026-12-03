"""Source-bound APEX session gateway for an explicitly controlled model host.

The host MUST invoke this function; it is not a native ChatGPT boot or memory
consolidation interceptor. Reuses Spiral -> APEX's authenticated admission and
requires provider-backed callbacks for reservation, persistence, and readback.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from typing import Any, Callable, Sequence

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
    if isinstance(journal, Recovery):
        recovery = journal
    elif hasattr(journal, "recover"):
        if requested_facts:
            try:
                recovery = journal.recover(chat_session_id, expected_mission_id,
                                           fact_keys=requested_facts)
            except TypeError as exc:
                raise GatewayDenied("journal cannot recover requested fact_keys") from exc
        else:
            recovery = journal.recover(chat_session_id, expected_mission_id)
    elif hasattr(journal, "recovery"):
        recovery = journal.recovery
    else:
        raise GatewayDenied("journal supplies no recoverable context")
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
    if trusted_bindings[2].strip() and not trusted_bindings[1].strip():
        raise GatewayDenied("cursor-bearing recovery requires a nonempty source anchor")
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


_USER_AUTHORITY_KINDS = frozenset({
    "user_instruction", "user_fact", "user_correction", "user_preference",
})
_MANUAL_ADOPTION_KINDS = frozenset({
    "user_instruction", "user_fact", "user_preference",
})
_AUTOMATIC_SOURCE_CANDIDATE_KINDS = frozenset({
    "user_correction", "source_quote", "assistant_inference",
})


def _required_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise GatewayDenied(f"{label} must be nonempty text")
    return value


def _verify_assertion(
    assertion: SourceAssertion, resolve_source: Callable[[str], OriginRecord]
) -> None:
    if not isinstance(assertion, SourceAssertion):
        raise GatewayDenied("attribution must have an original-source assertion")
    ref = _required_text(assertion.source_ref, "original source ref")
    if assertion.speaker not in ("user", "assistant", "other"):
        raise GatewayDenied("source speaker must be explicitly user, assistant or other")
    if not isinstance(assertion.verbatim, str) or not assertion.verbatim.strip():
        raise GatewayDenied("verbatim source statement required")
    if (not isinstance(assertion.start_byte, int)
            or isinstance(assertion.start_byte, bool)
            or not isinstance(assertion.end_byte, int)
            or isinstance(assertion.end_byte, bool)
            or assertion.start_byte < 0
            or assertion.end_byte <= assertion.start_byte):
        raise GatewayDenied("invalid source byte span")
    if not isinstance(assertion.source_sha256, str):
        raise GatewayDenied("original digest missing")
    try:
        source = resolve_source(ref)
    except Exception as exc:
        raise GatewayDenied("original source readback failed") from exc
    if not isinstance(source, OriginRecord) or not isinstance(source.original_bytes, bytes):
        raise GatewayDenied("source readback requires original bytes and speaker")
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
    expected_corrections: tuple[str, ...],
    resolve_source: Callable[[str], OriginRecord],
) -> None:
    if not isinstance(output, GatewayModelOutput):
        raise GatewayDenied("model must produce a structured gateway output")
    _required_text(output.text, "response text")
    if not isinstance(output.attributions, tuple) or not isinstance(output.memory_proposals, tuple):
        raise GatewayDenied("attributions and proposals must be immutable tuples")
    if (type(output.corrections_applied) is not tuple
            or any(type(item) is not str for item in output.corrections_applied)
            or output.corrections_applied != expected_corrections):
        raise GatewayDenied("recovered corrections were omitted or modified")
    checked: set[SourceAssertion] = set()
    for assertion in output.attributions:
        _verify_assertion(assertion, resolve_source)
        checked.add(assertion)
    for proposal in output.memory_proposals:
        if not isinstance(proposal, MemoryProposal):
            raise GatewayDenied("memory promotion must carry a typed source proposal")
        _required_text(proposal.kind, "memory kind")
        if proposal.source not in checked:
            _verify_assertion(proposal.source, resolve_source)
        if proposal.kind in _USER_AUTHORITY_KINDS and proposal.source.speaker != "user":
            raise GatewayDenied("user-originated source required for user direction or memory")
        if proposal.kind in _MANUAL_ADOPTION_KINDS:
            # A quote from the user is NOT authority for an LLM to infer that it
            # is an instruction/fact/preference. In particular, a negated
            # correction must never be inverted into an adopted direction.
            # An explicitly authenticated Operator adoption path is required.
            raise GatewayDenied("explicit authority required for memory classification")
        if proposal.kind not in _AUTOMATIC_SOURCE_CANDIDATE_KINDS:
            raise GatewayDenied("unsupported memory kind; use source-only candidate")
        if proposal.kind == "assistant_inference" and proposal.source.speaker != "assistant":
            raise GatewayDenied("assistant inference must have assistant provenance")
        # All proposals remain untrusted, source-only candidates. No model-authored
        # proposal is a governing user instruction or an accepted factual memory.


def _snapshot(envelope: ContinuationEnvelope) -> dict[str, Any]:
    return {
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
    fact_keys: Sequence[str] = (),
) -> GatewayModelOutput:
    """Admit -> reserve -> invoke -> validate -> persist -> independent readback.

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

    operation_key = ":".join((mission, "model", session, turn))

    def reserve_before_application() -> bool:
        try:
            reserved = reserve(operation_key)
        except Exception as exc:
            raise GatewayDenied("durable reservation unavailable") from exc
        if reserved is not True:
            raise GatewayDenied("operation already reserved; reconcile before replay")
        return True

    def after_admission(receipt: AdmissionReceipt) -> GatewayModelOutput:
        # Capture trusted source bindings before exposing the receipt to the
        # model callback. The callback may mutate frozen dataclasses with
        # object.__setattr__; persistence must use this private snapshot.
        if type(receipt) is not AdmissionReceipt or type(receipt.recovery) is not Recovery:
            raise GatewayDenied("exact admitted recovery receipt required")
        trusted = (
            receipt.mission_id, receipt.source_ref, receipt.cursor,
            receipt.recovery.corrections, receipt.recovery.facts,
            receipt.recovery.material_context_found,
        )
        if (
            type(receipt.mission_id) is not str
            or type(receipt.chat_session_id) is not str
            or type(receipt.source_ref) is not str
            or type(receipt.cursor) is not str
            or type(receipt.recovery.mission_id) is not str
            or type(receipt.recovery.source_ref) is not str
            or type(receipt.recovery.cursor) is not str
            or type(receipt.recovery.corrections) is not tuple
            or type(receipt.recovery.facts) is not tuple
            or type(receipt.recovery.material_context_found) is not bool
            or any(type(item) is not str for item in receipt.recovery.corrections)
            or any(type(item) is not str for item in receipt.recovery.facts)
            or (receipt.recovery.mission_id, receipt.recovery.source_ref,
                receipt.recovery.cursor, receipt.recovery.corrections,
                receipt.recovery.facts, receipt.recovery.material_context_found)
               != trusted
            or (receipt.mission_id, receipt.source_ref, receipt.cursor)
               != trusted[:3]
        ):
            raise GatewayDenied("admitted source bindings are not immutable and source-matched")
        # The durable reservation was acquired before context application.
        # On any later failure, reconcile provider state before replay.
        key = operation_key
        output = invoke_model(receipt)
        # Reject callback mutation and validate against the private snapshot,
        # never against the callback-visible Recovery object.
        if type(receipt) is not AdmissionReceipt or type(receipt.recovery) is not Recovery:
            raise GatewayDenied("model callback replaced the admitted recovery receipt")
        if (
            type(receipt.mission_id) is not str
            or type(receipt.source_ref) is not str
            or type(receipt.cursor) is not str
            or type(receipt.recovery.mission_id) is not str
            or type(receipt.recovery.source_ref) is not str
            or type(receipt.recovery.cursor) is not str
            or type(receipt.recovery.corrections) is not tuple
            or type(receipt.recovery.facts) is not tuple
            or type(receipt.recovery.material_context_found) is not bool
            or any(type(item) is not str for item in receipt.recovery.corrections)
            or any(type(item) is not str for item in receipt.recovery.facts)
            or (
                receipt.mission_id, receipt.source_ref, receipt.cursor,
                receipt.chat_session_id,
                receipt.recovery.mission_id, receipt.recovery.source_ref,
                receipt.recovery.cursor, receipt.recovery.corrections,
                receipt.recovery.facts, receipt.recovery.material_context_found,
            ) != (
                trusted[0], trusted[1], trusted[2], session,
                trusted[0], trusted[1], trusted[2], trusted[3], trusted[4], trusted[5],
            )
        ):
            raise GatewayDenied("model callback mutated admitted source bindings")
        _validate_output(output, trusted[3], resolve_source)
        envelope = ContinuationEnvelope(
            operation_key=key,
            chat_session_id=session,
            mission_id=trusted[0],
            source_ref=trusted[1],
            cursor=trusted[2],
            corrections=trusted[3],
            response_text=output.text,
            attributions=output.attributions,
            memory_proposals=output.memory_proposals,
            digest="",
        )
        from dataclasses import replace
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
        return output

    return execute_with_recovered_context(
        journal=journal, chat_session_id=session, kernel=kernel,
        expected_mission_id=mission, execute=after_admission,
        apply_context=apply_context, fact_keys=fact_keys,
        before_execute=reserve_before_application,
    )
