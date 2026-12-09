"""Bind authenticated Spiral recovery to a durable ChatGPT preflight release.

This records a local preflight preparation, not a native ChatGPT model invocation.
The browser consumer may release the hydrated prompt only after this receipt is
APPLIED and independently read back from the owner-private checkpoint store.
"""
from __future__ import annotations

from hashlib import sha256
import json
import re
from typing import Any

from .apex_session_gateway import (
    AdmissionReceipt,
    ContextApplication,
    GatewayDenied,
    GatewayModelOutput,
    Recovery,
    run_admitted_session,
)


_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def _canonical(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    )


def _context_snapshot(recovery: Recovery) -> dict[str, Any]:
    if type(recovery) is not Recovery:
        raise GatewayDenied("exact authenticated Recovery required")
    if (
        type(recovery.mission_id) is not str
        or type(recovery.source_ref) is not str
        or type(recovery.cursor) is not str
        or type(recovery.material_context_found) is not bool
        or type(recovery.corrections) is not tuple
        or type(recovery.facts) is not tuple
        or any(type(item) is not str for item in (*recovery.corrections, *recovery.facts))
        or not recovery.mission_id.strip()
        or not recovery.source_ref.startswith("spiral-journal:")
    ):
        raise GatewayDenied("recovered context contains invalid source-bound fields")
    return {
        "mission_id": recovery.mission_id,
        "source_ref": recovery.source_ref,
        "cursor": recovery.cursor,
        "corrections": list(recovery.corrections),
        "facts": list(recovery.facts),
        "material_context_found": recovery.material_context_found,
    }


def prepare_context_release(
    recovery: Recovery,
    *,
    store: Any,
    session_id: str,
    invocation_id: str,
    prompt_sha256: str,
) -> dict[str, Any]:
    """Apply authenticated context once, then persist/read back the release digest."""
    snapshot = _context_snapshot(recovery)
    mission_id = recovery.mission_id
    if getattr(store, "mission_id", None) != mission_id:
        raise GatewayDenied("checkpoint store belongs to a different mission")
    for name, value in (("session_id", session_id), ("invocation_id", invocation_id)):
        if type(value) is not str or not value.strip() or ":" in value:
            raise GatewayDenied(f"{name} must be explicit unambiguous text")
    if type(prompt_sha256) is not str or not _HEX64.fullmatch(prompt_sha256):
        raise GatewayDenied("exact hydrated-prompt SHA-256 required")

    snapshot_digest = sha256(_canonical(snapshot).encode("utf-8")).hexdigest()[:24]
    context_key = ":".join((
        mission_id, "context", session_id, snapshot_digest,
    ))
    operation_key = ":".join((mission_id, "model", session_id, invocation_id))
    # Context application is stable per session and authenticated source snapshot.
    # Per-turn prompt hashes and invocation IDs belong to the separate release/model receipt.
    application_payload = {
        "schema": "glaciereq.chatgpt-preflight-application.v1",
        "mission_id": mission_id,
        "session_id": session_id,
        "source_ref": recovery.source_ref,
        "cursor": recovery.cursor,
        "corrections": list(recovery.corrections),
        "facts": list(recovery.facts),
        "material_context_found": recovery.material_context_found,
    }
    application_ref = "chatgpt-preflight:" + sha256(
        _canonical(application_payload).encode("utf-8")
    ).hexdigest()
    observed: dict[str, Any] = {}

    def apply_context(current: Recovery) -> ContextApplication:
        if _context_snapshot(current) != snapshot:
            raise GatewayDenied("recovered source snapshot changed before application")
        application = ContextApplication(
            mission_id=current.mission_id,
            source_ref=current.source_ref,
            cursor=current.cursor,
            corrections=current.corrections,
            facts=current.facts,
            application_ref=application_ref,
        )
        observed["application_ref"] = application.application_ref
        return application

    def invoke_preflight(receipt: AdmissionReceipt) -> GatewayModelOutput:
        if (
            receipt.application_ref != application_ref
            or receipt.source_ref != recovery.source_ref
            or receipt.cursor != recovery.cursor
        ):
            raise GatewayDenied("preflight action did not receive the APPLIED source snapshot")
        payload = {
            "schema": "glaciereq.chatgpt-preflight-release.v1",
            "status": "PREFLIGHT_CONTEXT_PREPARED",
            "mission_id": mission_id,
            "session_id": session_id,
            "invocation_id": invocation_id,
            "source_ref": recovery.source_ref,
            "cursor": recovery.cursor,
            "prompt_sha256": prompt_sha256,
            "application_ref": application_ref,
            "context_application_state": "APPLIED",
            "chatgpt_model_invoked": False,
            "automatic_chatgpt_host_hook_verified": False,
        }
        observed["preflight_action"] = payload
        return GatewayModelOutput(
            text=_canonical(payload),
            attributions=(),
            memory_proposals=(),
            corrections_applied=receipt.recovery.corrections,
        )

    def reject_unexpected_source(_source_ref: str):
        raise GatewayDenied("preflight release does not accept model-authored source attributions")

    output = run_admitted_session(
        journal=recovery,
        chat_session_id=session_id,
        kernel=None,
        expected_mission_id=mission_id,
        invocation_id=invocation_id,
        apply_context=apply_context,
        invoke_model=invoke_preflight,
        resolve_source=reject_unexpected_source,
        reserve=store.reserve,
        persist=store.persist,
        readback=store.readback,
        context_store=store,
    )
    context_receipt = store.read_context_application(context_key)
    if (
        context_receipt.get("state") != "APPLIED"
        or context_receipt.get("application") != ContextApplication(
            mission_id=mission_id,
            source_ref=recovery.source_ref,
            cursor=recovery.cursor,
            corrections=recovery.corrections,
            facts=recovery.facts,
            application_ref=application_ref,
        )
    ):
        raise GatewayDenied("independent APPLIED context receipt readback failed")

    checkpoint = store.readback(operation_key)
    try:
        checkpoint_payload = json.loads(checkpoint.response_text)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise GatewayDenied("preflight continuation checkpoint is invalid") from exc
    if (
        checkpoint.operation_key != operation_key
        or checkpoint.mission_id != mission_id
        or checkpoint.source_ref != recovery.source_ref
        or checkpoint.cursor != recovery.cursor
        or checkpoint_payload != observed.get("preflight_action")
        or checkpoint_payload.get("prompt_sha256") != prompt_sha256
        or checkpoint_payload.get("application_ref") != application_ref
    ):
        raise GatewayDenied("independent preflight checkpoint readback mismatch")

    facts = []
    for encoded in recovery.facts:
        try:
            item = json.loads(encoded)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise GatewayDenied("authenticated fact serialization is invalid") from exc
        if not isinstance(item, dict) or not isinstance(item.get("key"), str):
            raise GatewayDenied("authenticated fact identity is invalid")
        facts.append(item)

    return {
        "schema": "glaciereq.chatgpt-preflight-context-release.v1",
        "status": "PREFLIGHT_CONTEXT_APPLIED",
        "mission_id": mission_id,
        "session_id": session_id,
        "invocation_id": invocation_id,
        "source_ref": recovery.source_ref,
        "cursor": recovery.cursor,
        "corrections": list(recovery.corrections),
        "facts": facts,
        "prompt_sha256": prompt_sha256,
        "context_key": context_key,
        "context_application_state": context_receipt["state"],
        "application_ref": application_ref,
        "operation_key": operation_key,
        "checkpoint_digest": checkpoint.digest,
        "preflight_release_prepared": True,
        "chatgpt_model_invoked": False,
        "automatic_chatgpt_host_hook_verified": False,
    }
