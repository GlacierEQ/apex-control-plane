from __future__ import annotations

import json
from hashlib import sha256
import sqlite3

import pytest

from src.apex_session_gateway import GatewayDenied, Recovery
from src.apex_session_gateway_store import GatewayCheckpointStore, GatewayStoreDenied
from src.preflight_context_release import _canonical, prepare_context_release


def recovery():
    return Recovery(
        mission_id="glaciereq-chatgpt-context-enforcement",
        source_ref="spiral-journal:" + "a" * 64,
        cursor="next:authenticated-preflight",
        corrections=("CONTEXT FIRST", "Never claim native host invocation without proof"),
        facts=(
            json.dumps({
                "key": "apex_continuity_repair_sha",
                "record": {
                    "source": "github:GlacierEQ/apex-control-plane@" + "b" * 40,
                    "value": "b" * 40,
                },
            }, sort_keys=True),
        ),
        material_context_found=True,
    )


class LiveJournal:
    def __init__(self, value):
        self.value = value
        self.calls = 0
    def recover(self, session_id, mission_id):
        self.calls += 1
        assert mission_id == self.value.mission_id
        return self.value

def live_journal(value=None):
    return LiveJournal(value or recovery())

def store_at(tmp_path):
    tmp_path.chmod(0o700)
    return GatewayCheckpointStore(
        tmp_path / "apex-preflight-checkpoints.db",
        mission_id="glaciereq-chatgpt-context-enforcement",
    )


def test_preflight_release_applies_context_then_reads_back_both_receipts(tmp_path):
    store = store_at(tmp_path)
    result = prepare_context_release(live_journal(), mission_id="glaciereq-chatgpt-context-enforcement", store=store, session_id="session-one",
        invocation_id="invocation-one", prompt_sha256="c" * 64,
    )
    assert result["status"] == "PREFLIGHT_CONTEXT_APPLIED"
    assert result["context_application_state"] == "APPLIED"
    assert result["preflight_release_prepared"] is True
    assert result["chatgpt_model_invoked"] is False
    assert result["automatic_chatgpt_host_hook_verified"] is False
    assert result["prompt_sha256"] == "c" * 64
    context = store.read_context_application(result["context_key"])
    checkpoint = store.readback(result["operation_key"])
    assert context["state"] == "APPLIED"
    assert context["application"].application_ref == result["application_ref"]
    assert checkpoint.digest == result["checkpoint_digest"]
    assert json.loads(checkpoint.response_text)["prompt_sha256"] == "c" * 64


def test_duplicate_preflight_invocation_never_replays(tmp_path):
    store = store_at(tmp_path)
    kwargs = dict(
        mission_id="glaciereq-chatgpt-context-enforcement",
        store=store, session_id="session-one",
        invocation_id="invocation-one", prompt_sha256="c" * 64,
    )
    first = prepare_context_release(live_journal(), **kwargs)
    with pytest.raises(GatewayDenied, match="already reserved"):
        prepare_context_release(live_journal(), **kwargs)
    assert store.read_context_application(first["context_key"])["state"] == "APPLIED"


def test_changed_prompt_cannot_reuse_existing_invocation_receipt(tmp_path):
    store = store_at(tmp_path)
    first = prepare_context_release(live_journal(), mission_id="glaciereq-chatgpt-context-enforcement", store=store, session_id="session-one",
        invocation_id="invocation-one", prompt_sha256="c" * 64,
    )
    with pytest.raises(GatewayDenied, match="already reserved"):
        prepare_context_release(live_journal(), mission_id="glaciereq-chatgpt-context-enforcement", store=store, session_id="session-one",
            invocation_id="invocation-one", prompt_sha256="d" * 64,
        )
    assert store.read_context_application(first["context_key"])["state"] == "APPLIED"


def test_interrupted_reserved_context_requires_reconciliation(tmp_path):
    store = store_at(tmp_path)
    recovered = recovery()
    snapshot = {
        "mission_id": recovered.mission_id,
        "source_ref": recovered.source_ref,
        "cursor": recovered.cursor,
        "corrections": list(recovered.corrections),
        "facts": list(recovered.facts),
        "material_context_found": recovered.material_context_found,
    }
    digest = sha256(_canonical(snapshot).encode("utf-8")).hexdigest()[:24]
    context_key = f"{recovered.mission_id}:context:session-one:{digest}"
    assert store.reserve_context_application(context_key, recovered) is True
    restarted = GatewayCheckpointStore(
        tmp_path / "apex-preflight-checkpoints.db",
        mission_id=recovered.mission_id,
    )
    with pytest.raises(GatewayStoreDenied, match="reconciliation required"):
        prepare_context_release(live_journal(recovered), mission_id=recovered.mission_id, store=restarted, session_id="session-one",
            invocation_id="invocation-one", prompt_sha256="c" * 64,
        )
    assert restarted.read_context_application(context_key)["state"] == "RESERVED"


def test_tampered_application_receipt_fails_independent_readback(tmp_path):
    store = store_at(tmp_path)
    result = prepare_context_release(live_journal(), mission_id="glaciereq-chatgpt-context-enforcement", store=store, session_id="session-one",
        invocation_id="invocation-one", prompt_sha256="c" * 64,
    )
    with sqlite3.connect(store.path) as db:
        db.execute(
            "UPDATE apex_context_applications SET application_digest=? WHERE context_key=?",
            ("sha256:" + "0" * 64, result["context_key"]),
        )
    with pytest.raises(GatewayStoreDenied, match="digest mismatch"):
        store.read_context_application(result["context_key"])



def test_same_session_snapshot_reuses_context_receipt_across_distinct_invocations(tmp_path):
    store = store_at(tmp_path)
    recovered = recovery()
    first = prepare_context_release(live_journal(recovered), mission_id=recovered.mission_id, store=store, session_id="session-one",
        invocation_id="invocation-one", prompt_sha256="c" * 64,
    )
    second = prepare_context_release(live_journal(recovered), mission_id=recovered.mission_id, store=store, session_id="session-one",
        invocation_id="invocation-two", prompt_sha256="d" * 64,
    )
    assert first["context_key"] == second["context_key"]
    assert first["application_ref"] == second["application_ref"]
    assert first["operation_key"] != second["operation_key"]
    assert first["checkpoint_digest"] != second["checkpoint_digest"]
    assert store.read_context_application(first["context_key"])["state"] == "APPLIED"
    assert store.readback(first["operation_key"]).operation_key == first["operation_key"]
    assert store.readback(second["operation_key"]).operation_key == second["operation_key"]



def test_different_sessions_do_not_share_context_application_receipts(tmp_path):
    store = store_at(tmp_path)
    recovered = recovery()
    first = prepare_context_release(live_journal(recovered), mission_id=recovered.mission_id, store=store, session_id="session-one",
        invocation_id="invocation-one", prompt_sha256="c" * 64,
    )
    second = prepare_context_release(live_journal(recovered), mission_id=recovered.mission_id, store=store, session_id="session-two",
        invocation_id="invocation-two", prompt_sha256="c" * 64,
    )
    assert first["context_key"] != second["context_key"]
    assert first["application_ref"] != second["application_ref"]
    assert store.read_context_application(first["context_key"])["state"] == "APPLIED"
    assert store.read_context_application(second["context_key"])["state"] == "APPLIED"


def test_changed_authenticated_snapshot_gets_new_context_application(tmp_path):
    store = store_at(tmp_path)
    original = recovery()
    changed = Recovery(
        mission_id=original.mission_id,
        source_ref=original.source_ref,
        cursor="next:different-authenticated-step",
        corrections=original.corrections,
        facts=original.facts,
        material_context_found=True,
    )
    first = prepare_context_release(live_journal(original), mission_id=original.mission_id, store=store, session_id="session-one",
        invocation_id="invocation-one", prompt_sha256="c" * 64,
    )
    second = prepare_context_release(live_journal(changed), mission_id=changed.mission_id, store=store, session_id="session-one",
        invocation_id="invocation-two", prompt_sha256="d" * 64,
    )
    assert first["context_key"] != second["context_key"]
    assert first["application_ref"] != second["application_ref"]
    assert store.read_context_application(first["context_key"])["state"] == "APPLIED"
    assert store.read_context_application(second["context_key"])["state"] == "APPLIED"


@pytest.mark.parametrize("prompt_hash", ["", "g" * 64, "a" * 63, "a" * 65])
def test_invalid_prompt_digest_is_rejected(tmp_path, prompt_hash):
    store = store_at(tmp_path)
    with pytest.raises(GatewayDenied, match="prompt SHA-256"):
        prepare_context_release(live_journal(), mission_id="glaciereq-chatgpt-context-enforcement", store=store, session_id="session-one",
            invocation_id="invocation-one", prompt_sha256=prompt_hash,
        )
