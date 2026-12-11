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
    before_application: Callable[[], None] | None = None,
) -> Any:
    """Recover, apply, then execute -- all from host-supplied objects.

    The journal supplies recovery through a ``recover(session, mission)``
    method, a ``recovery`` attribute, or by being a Recovery itself.
    This replaces the deleted admission module with a local, minimal
    equivalent; it does not resurrect that module.
    """
    # Explicitly requested fact keys must be recovered, not silently dropped.
    # This bridge accepts already-admitted Recovery snapshots as well as hosts
    # with a fact-key-aware journal recovery method.
    if isinstance(fact_keys, (str, bytes)) or not isinstance(fact_keys, Sequence):
        raise GatewayDenied("fact_keys must be a sequence of nonempty strings")
    requested_facts = tuple(dict.fromkeys(fact_keys))  # stable deduplication preserves caller priority
    if any(not isinstance(key, str) or not key.strip() for key in requested_facts):
        raise GatewayDenied("fact_keys must contain nonempty strings")
    # A cached Recovery or .recovery attribute cannot prove that the journal
    # was authenticated and freshly read for this invocation. Require the live
    # journal callback on every model action; this is the host contract.
    recover = getattr(journal, "recover", None)
    if not callable(recover):
        raise GatewayDenied("live authenticated journal recover callback required")
    if requested_facts:
        try:
            recovery = recover(chat_session_id, expected_mission_id,
                               fact_keys=requested_facts)
        except TypeError as exc:
            raise GatewayDenied("journal cannot recover requested fact_keys") from exc
    else:
        recovery = recover(chat_session_id, expected_mission_id)
    if not isinstance(recovery, Recovery):
        raise GatewayDenied("recovered context must be a Recovery")
    recovery = _owned_recovery(recovery)
    if recovery.mission_id != expected_mission_id:
        raise GatewayDenied("recovered context belongs to a different mission; not the requested mission")
    if requested_facts and not set(requested_facts).issubset(set(recovery.facts)):
        raise GatewayDenied("requested fact_keys were not recovered from this mission")
    # An empty fresh mission has no historical context to apply. A recovered
    # correction/fact OR a resumable checkpoint cursor is material even when
    # a caller mislabels the flag false. Otherwise cursor-only continuity can
    # bypass application and execute with stale runtime context.
    if not isinstance(recovery.cursor, str):
        raise GatewayDenied("recovered cursor must be text")
    material = bool(recovery.material_context_found or recovery.corrections
                    or recovery.facts or recovery.cursor.strip())
    application = None
    if material and not callable(apply_context):
        raise GatewayDenied("historical context application callback required")
    if before_application is not None:
        before_application()
    if material:
        if not callable(apply_context):
            raise GatewayDenied("historical context application callback required")
        callback_recovery = _owned_recovery(recovery)
        application = apply_context(callback_recovery)
        if _owned_recovery(callback_recovery) != recovery:
            raise GatewayDenied("context application callback mutated recovered source bindings")
        if type(application) is not ContextApplication:
            raise GatewayDenied("context application must be a ContextApplication")
        if (type(application.application_ref) is not str
                or not application.application_ref.strip()
                or application.mission_id != recovery.mission_id
                or application.source_ref != recovery.source_ref
                or application.cursor != recovery.cursor
                or type(application.corrections) is not tuple
                or type(application.facts) is not tuple
                or any(type(x) is not str for x in (*application.corrections, *application.facts))
                or any(type(x) is not str for x in (application.mission_id, application.source_ref, application.cursor))
                or application.corrections != recovery.corrections
                or application.facts != recovery.facts):
            raise GatewayDenied("source-matched context application receipt required")
        application = ContextApplication(
            recovery.mission_id, recovery.source_ref, recovery.cursor,
            recovery.corrections, recovery.facts, application.application_ref,
        )
    receipt = AdmissionReceipt(
        mission_id=recovery.mission_id,
        chat_session_id=chat_session_id,
        source_ref=recovery.source_ref,
        cursor=recovery.cursor,
        recovery=recovery,
        application_ref=application.application_ref if application else "",
        application=application,
    )
    return execute(receipt)


class GatewayDenied(RuntimeError):
    """The host cannot certify provenance or durable continuation."""


def _owned_recovery(value: Recovery) -> Recovery:
    if type(value) is not Recovery:
        raise GatewayDenied("recovered context must have immutable typed source bindings")
    mission, source, cursor = value.mission_id, value.source_ref, value.cursor
    corrections, facts, material = value.corrections, value.facts, value.material_context_found
    if (any(type(x) is not str for x in (mission, source, cursor))
            or not mission.strip() or not source.strip()
            or type(material) is not bool
            or type(corrections) is not tuple or type(facts) is not tuple
            or any(type(x) is not str for x in (*corrections, *facts))):
        raise GatewayDenied("recovered context must have immutable typed source bindings")
    return Recovery(mission, source, cursor, corrections, facts, material)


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
    if type(source) is not OriginRecord:
        raise GatewayDenied("source readback requires original bytes and speaker")
    speaker, original_bytes = source.speaker, source.original_bytes
    if type(speaker) is not str or type(original_bytes) is not bytes:
        raise GatewayDenied("source readback requires original bytes and speaker")
    if speaker != assertion.speaker:
        raise GatewayDenied("source speaker does not match original record")
    actual = "sha256:" + sha256(original_bytes).hexdigest()
    if assertion.source_sha256 != actual:
        raise GatewayDenied("original source digest mismatch")
    if assertion.end_byte > len(original_bytes):
        raise GatewayDenied("source byte span out of bounds")
    span = original_bytes[assertion.start_byte:assertion.end_byte]
    if span != assertion.verbatim.encode("utf-8"):
        raise GatewayDenied("source text does not match original byte span")


def _owned_assertion(value: SourceAssertion) -> SourceAssertion:
    if type(value) is not SourceAssertion:
        raise GatewayDenied("attribution must have an original-source assertion")
    fields = (value.source_ref, value.speaker, value.verbatim,
              value.start_byte, value.end_byte, value.source_sha256)
    if (any(type(fields[i]) is not str for i in (0, 1, 2, 5))
            or any(type(fields[i]) is not int for i in (3, 4))):
        raise GatewayDenied("source assertion requires exact primitive types")
    return SourceAssertion(*fields)


def _owned_output(value: GatewayModelOutput) -> GatewayModelOutput:
    if type(value) is not GatewayModelOutput:
        raise GatewayDenied("model must produce a structured gateway output")
    response, assertions, proposals, corrections = (
        value.text, value.attributions, value.memory_proposals,
        value.corrections_applied,
    )
    if (type(response) is not str or type(assertions) is not tuple
            or type(proposals) is not tuple or type(corrections) is not tuple
            or any(type(item) is not str for item in corrections)):
        raise GatewayDenied("model output requires exact immutable types")
    owned_proposals = []
    for proposal in proposals:
        if type(proposal) is not MemoryProposal or type(proposal.kind) is not str:
            raise GatewayDenied("memory promotion must carry a typed source proposal")
        owned_proposals.append(MemoryProposal(proposal.kind, _owned_assertion(proposal.source)))
    return GatewayModelOutput(response, tuple(_owned_assertion(a) for a in assertions),
                              tuple(owned_proposals), corrections)


def _validate_output(
    output: GatewayModelOutput,
    receipt: AdmissionReceipt,
    resolve_source: Callable[[str], OriginRecord],
) -> None:
    if not isinstance(output, GatewayModelOutput):
        raise GatewayDenied("model must produce a structured gateway output")
    _required_text(output.text, "response text")
    if not isinstance(output.attributions, tuple) or not isinstance(output.memory_proposals, tuple):
        raise GatewayDenied("attributions and proposals must be immutable tuples")
    if (not isinstance(output.corrections_applied, tuple)
            or output.corrections_applied != tuple(receipt.recovery.corrections)):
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

    key = ":".join((mission, "model", session, turn))

    def reserve_before_application() -> None:
        # Reservation occurs BEFORE any potentially effectful model callback.
        # On failure the reservation stays reserved: a host must reconcile
        # provider state before retrying an uncertain invocation.
        try:
            reserved = reserve(key)
        except Exception as exc:
            raise GatewayDenied("durable reservation unavailable") from exc
        if reserved is not True:
            raise GatewayDenied("operation already reserved; reconcile before replay")
    def after_admission(receipt: AdmissionReceipt) -> GatewayModelOutput:
        from copy import deepcopy
        callback_receipt = deepcopy(receipt)
        output = _owned_output(invoke_model(callback_receipt))
        if callback_receipt != receipt:
            raise GatewayDenied("model callback mutated admitted context")
        _validate_output(output, receipt, resolve_source)
        envelope = ContinuationEnvelope(
            operation_key=key,
            chat_session_id=receipt.chat_session_id,
            mission_id=receipt.mission_id,
            source_ref=receipt.source_ref,
            cursor=receipt.cursor,
            corrections=tuple(receipt.recovery.corrections),
            response_text=output.text,
            attributions=output.attributions,
            memory_proposals=output.memory_proposals,
            digest="",
        )
        from dataclasses import replace
        # Own the validated envelope independently of both model and store.
        envelope = deepcopy(envelope)
        envelope = replace(envelope, digest=_envelope_digest(envelope))
        expected_digest = envelope.digest
        callback_envelope = deepcopy(envelope)
        try:
            checkpoint = persist(callback_envelope)
            if (callback_envelope != envelope
                    or _envelope_digest(callback_envelope) != expected_digest):
                raise GatewayDenied("persistence callback mutated admitted output")
            if checkpoint is None:
                raise GatewayDenied("no durable checkpoint was returned")
            persisted = readback(checkpoint)
        except GatewayDenied:
            raise
        except Exception as exc:
            raise GatewayDenied("continuation persistence or readback failed") from exc
        if not isinstance(persisted, ContinuationEnvelope):
            raise GatewayDenied("continuation readback missing typed envelope")
        if (persisted != envelope or persisted.digest != expected_digest
                or _envelope_digest(persisted) != expected_digest):
            raise GatewayDenied("continuation readback differs from admitted output")
        return output

    return execute_with_recovered_context(
        journal=journal, chat_session_id=session, kernel=kernel,
        expected_mission_id=mission, execute=after_admission,
        apply_context=apply_context,
        before_application=reserve_before_application,
    )
