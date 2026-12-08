"""Durable, cross-process admission-store regression for APEX model host."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from src.apex_session_gateway import (
    ContextApplication,
    GatewayModelOutput,
    MemoryProposal,
    Recovery,
    run_admitted_session,
)
from src.apex_session_gateway_store import GatewayCheckpointStore, GatewayStoreDenied

try:
    from tests.test_apex_session_gateway import (
        USER_MIDDLE,
        assertion,
    )
except ModuleNotFoundError:
    from test_apex_session_gateway import (
        USER_MIDDLE,
        assertion,
    )


class ExistingJournal:
    def recover(self, session, mission):
        return Recovery(mission_id="case-A", source_ref="original:user:middle", cursor="cursor-7", corrections=("preserve the complete mission scope",), facts=(), material_context_found=True)


class RecordingKernel:
    pass


class GatewaySQLiteIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "apex-continuations.sqlite"
        self.store = GatewayCheckpointStore(self.db, mission_id="case-A")
        self.user_span = assertion("user-message:correction", "user", USER_MIDDLE)
        self.source = {"user-message:correction": USER_MIDDLE.encode("utf-8")}
        self.invocations = []
        self.context_invocations = []

    def apply(self, recovery):
        self.context_invocations.append(recovery.cursor)
        return ContextApplication(
            recovery.mission_id, recovery.source_ref, recovery.cursor,
            recovery.corrections, tuple(recovery.facts), "host:applied:source",
        )

    def model(self, receipt):
        context_key = self.store.context_key_for(
            receipt.recovery,
            chat_session_id=receipt.chat_session_id,
            invocation_id="user-turn-1",
        )
        context_receipt = self.store.read_context_application(context_key)
        if context_receipt["state"] != "APPLIED":
            raise AssertionError("model invocation preceded durable context APPLIED readback")
        self.invocations.append(receipt.mission_id)
        return GatewayModelOutput(
            text="A correction was recorded by the user.",
            attributions=(self.user_span,),
            memory_proposals=(MemoryProposal("user_correction", self.user_span),),
            corrections_applied=receipt.recovery.corrections,
        )

    def invoke(self):
        return run_admitted_session(
            journal=ExistingJournal(), chat_session_id="new-chat",
            kernel=RecordingKernel(), expected_mission_id="case-A",
            invocation_id="user-turn-1", apply_context=self.apply,
            invoke_model=self.model,
            resolve_source=lambda ref: self._source(ref),
            reserve=self.store.reserve, persist=self.store.persist,
            readback=self.store.readback, context_store=self.store,
        )

    def _source(self, ref):
        from src.apex_session_gateway import OriginRecord
        return OriginRecord("user", self.source[ref])

    def test_actual_sqlite_store_survives_new_process_with_authorship_and_corrections(self):
        result = self.invoke()
        self.assertIn("correction", result.text)
        self.assertEqual(self.invocations, ["case-A"])
        self.assertEqual(self.context_invocations, ["cursor-7"])
        self.assertEqual(os.stat(self.db).st_mode & 0o077, 0)
        recovery = ExistingJournal().recover("new-chat", "case-A")
        context_key = self.store.context_key_for(
            recovery, chat_session_id="new-chat", invocation_id="user-turn-1"
        )
        context_receipt = self.store.read_context_application(context_key)
        self.assertEqual(context_receipt["state"], "APPLIED")
        self.assertEqual(context_receipt["application"].application_ref, "host:applied:source")
        key = "case-A:model:new-chat:user-turn-1"
        code = (
            "import json,sys;"
            "from src.apex_session_gateway_store import GatewayCheckpointStore;"
            "from src.apex_session_gateway import Recovery;"
            "s=GatewayCheckpointStore(sys.argv[1], mission_id='case-A');"
            "e=s.readback(sys.argv[2]);"
            "c=s.read_context_application(sys.argv[3]);"
            "r=Recovery('case-A','original:user:middle','cursor-7',"
            "('preserve the complete mission scope',),(),True);"
            "a=s.apply_context_once(sys.argv[3],r,"
            "lambda _r: (_ for _ in ()).throw(AssertionError('APPLIED context must not replay')));"
            "print(json.dumps({'mission':e.mission_id,'speaker':e.memory_proposals[0].source.speaker,"
            "'corrections':list(e.corrections),'authority':e.memory_authority,"
            "'author':e.response_author,'digest':e.digest,"
            "'context_state':c['state'],'context_application_ref':c['application'].application_ref,"
            "'context_reused':a.application_ref==c['application'].application_ref}))"
        )
        run = subprocess.run(
            [sys.executable, "-c", code, str(self.db), key, context_key],
            cwd=str(Path(__file__).resolve().parents[1]),
            capture_output=True, text=True, check=True,
        )
        proof = json.loads(run.stdout)
        self.assertEqual(proof["mission"], "case-A")
        self.assertEqual(proof["speaker"], "user")
        self.assertEqual(proof["authority"], "SOURCE_CANDIDATE_ONLY")
        self.assertEqual(proof["author"], "assistant")
        self.assertEqual(proof["corrections"], ["preserve the complete mission scope"])
        self.assertTrue(proof["digest"].startswith("sha256:"))
        self.assertEqual(proof["context_state"], "APPLIED")
        self.assertEqual(proof["context_application_ref"], "host:applied:source")
        self.assertTrue(proof["context_reused"])

    def test_legacy_context_table_migrates_application_digest_additively(self):
        legacy_db = Path(self.tmp.name) / "legacy-context.db"
        with sqlite3.connect(legacy_db) as conn:
            conn.execute("""
                CREATE TABLE apex_context_applications (
                    context_key TEXT PRIMARY KEY,
                    mission_id TEXT NOT NULL,
                    snapshot_digest TEXT NOT NULL,
                    state TEXT NOT NULL CHECK (state IN ('RESERVED','APPLIED','UNCERTAIN')),
                    application_json TEXT,
                    reserved_at TEXT NOT NULL DEFAULT (datetime('now')),
                    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
                )
            """)
        os.chmod(legacy_db, 0o600)
        GatewayCheckpointStore(legacy_db, mission_id="case-A")
        with sqlite3.connect(legacy_db) as conn:
            columns = {row[1] for row in conn.execute(
                "PRAGMA table_info(apex_context_applications)"
            )}
        self.assertIn("application_digest", columns)

    def test_context_application_is_idempotent_and_source_bound(self):
        recovery = ExistingJournal().recover("new-chat", "case-A")
        key = self.store.context_key_for(
            recovery, chat_session_id="new-chat", invocation_id="context-only-turn"
        )
        first = self.store.apply_context_once(key, recovery, self.apply)
        second = self.store.apply_context_once(key, recovery, self.apply)
        self.assertEqual(first, second)
        self.assertEqual(self.context_invocations, ["cursor-7"])
        receipt = self.store.read_context_application(key)
        self.assertEqual(receipt["state"], "APPLIED")
        self.assertEqual(receipt["application"], first)

    def test_reserved_context_requires_reconciliation_after_restart(self):
        recovery = ExistingJournal().recover("new-chat", "case-A")
        key = self.store.context_key_for(
            recovery, chat_session_id="new-chat", invocation_id="reserved-turn"
        )
        self.assertTrue(self.store.reserve_context_application(key, recovery))
        self.assertEqual(self.store.read_context_application(key)["state"], "RESERVED")
        calls = []
        with self.assertRaisesRegex(GatewayStoreDenied, "reconciliation"):
            self.store.apply_context_once(
                key, recovery, lambda item: calls.append("apply") or self.apply(item)
            )
        self.assertEqual(calls, [])
        result = self.store.apply_context_once(
            key, recovery, lambda item: calls.append("apply") or self.apply(item),
            reconcile_context=lambda item, state: self.apply(item)
            if state["state"] == "RESERVED" else None,
        )
        self.assertEqual(result.application_ref, "host:applied:source")
        self.assertEqual(calls, [])
        self.assertEqual(self.store.read_context_application(key)["state"], "APPLIED")

    def test_failed_context_effect_becomes_uncertain_and_is_reconciled_without_reapply(self):
        recovery = ExistingJournal().recover("new-chat", "case-A")
        key = self.store.context_key_for(
            recovery, chat_session_id="new-chat", invocation_id="uncertain-turn"
        )
        calls = []
        def effect_then_lose_receipt(item):
            calls.append("effect")
            raise RuntimeError("provider response lost after context effect")
        with self.assertRaisesRegex(RuntimeError, "response lost"):
            self.store.apply_context_once(key, recovery, effect_then_lose_receipt)
        self.assertEqual(self.store.read_context_application(key)["state"], "UNCERTAIN")
        with self.assertRaisesRegex(GatewayStoreDenied, "reconciliation"):
            self.store.apply_context_once(key, recovery, effect_then_lose_receipt)
        result = self.store.apply_context_once(
            key, recovery, effect_then_lose_receipt,
            reconcile_context=lambda item, state: self.apply(item)
            if state["state"] == "UNCERTAIN" else None,
        )
        self.assertEqual(result.application_ref, "host:applied:source")
        self.assertEqual(calls, ["effect"])
        self.assertEqual(self.store.read_context_application(key)["state"], "APPLIED")

    def test_uncertain_context_reconciles_in_fresh_process_without_replaying_effect(self):
        recovery = ExistingJournal().recover("new-chat", "case-A")
        key = self.store.context_key_for(
            recovery, chat_session_id="new-chat", invocation_id="fresh-process-reconcile"
        )
        calls = []
        def effect_then_lose_receipt(item):
            calls.append("effect")
            raise RuntimeError("host process lost its receipt after applying context")
        with self.assertRaisesRegex(RuntimeError, "lost its receipt"):
            self.store.apply_context_once(key, recovery, effect_then_lose_receipt)
        self.assertEqual(calls, ["effect"])
        self.assertEqual(self.store.read_context_application(key)["state"], "UNCERTAIN")

        code = (
            "import json,sys;"
            "from src.apex_session_gateway import Recovery,ContextApplication;"
            "from src.apex_session_gateway_store import GatewayCheckpointStore;"
            "s=GatewayCheckpointStore(sys.argv[1], mission_id='case-A');"
            "r=Recovery('case-A','original:user:middle','cursor-7',"
            "('preserve the complete mission scope',),(),True);"
            "apply=lambda _r: (_ for _ in ()).throw(AssertionError('must not replay context effect'));"
            "reconcile=lambda r,state: ContextApplication(r.mission_id,r.source_ref,r.cursor,"
            "r.corrections,r.facts,'host:reconciled-after-restart') "
            "if state['state']=='UNCERTAIN' else None;"
            "a=s.apply_context_once(sys.argv[2],r,apply,reconcile);"
            "v=s.read_context_application(sys.argv[2]);"
            "print(json.dumps({'state':v['state'],'application_ref':a.application_ref}))"
        )
        result = subprocess.run(
            [sys.executable, "-c", code, str(self.db), key],
            cwd=str(Path(__file__).resolve().parents[1]),
            capture_output=True,
            text=True,
            check=True,
        )
        proof = json.loads(result.stdout)
        self.assertEqual(proof["state"], "APPLIED")
        self.assertEqual(proof["application_ref"], "host:reconciled-after-restart")
        self.assertEqual(calls, ["effect"])

    def test_context_key_and_snapshot_conflicts_are_rejected(self):
        recovery = ExistingJournal().recover("new-chat", "case-A")
        key = self.store.context_key_for(
            recovery, chat_session_id="new-chat", invocation_id="conflict-turn"
        )
        self.assertIn(":context:", key)
        self.assertTrue(self.store.reserve_context_application(key, recovery))
        changed = Recovery(
            recovery.mission_id, recovery.source_ref, "different-cursor",
            recovery.corrections, recovery.facts, recovery.material_context_found,
        )
        with self.assertRaisesRegex(GatewayStoreDenied, "source snapshot"):
            self.store.reserve_context_application(key, changed)
        with self.assertRaisesRegex(GatewayStoreDenied, "only a model invocation"):
            self.store.reserve(key)

    def test_context_receipt_tampering_fails_independent_readback(self):
        recovery = ExistingJournal().recover("new-chat", "case-A")
        key = self.store.context_key_for(
            recovery, chat_session_id="new-chat", invocation_id="tampered-turn"
        )
        self.store.apply_context_once(key, recovery, self.apply)
        with sqlite3.connect(self.db) as conn:
            conn.execute(
                "UPDATE apex_context_applications SET application_json=? WHERE context_key=?",
                ('{"application_ref":"tampered"}', key),
            )
        with self.assertRaisesRegex(GatewayStoreDenied, "corrupt|digest"):
            self.store.read_context_application(key)

    def test_concurrent_context_application_has_one_effect(self):
        recovery = ExistingJournal().recover("new-chat", "case-A")
        key = self.store.context_key_for(
            recovery, chat_session_id="new-chat", invocation_id="concurrent-context"
        )
        calls = []
        lock = threading.Lock()
        def apply_once(item):
            with lock:
                calls.append("apply")
            time.sleep(0.02)
            return self.apply(item)
        def worker(_):
            store = GatewayCheckpointStore(self.db, mission_id="case-A")
            try:
                return store.apply_context_once(key, recovery, apply_once)
            except GatewayStoreDenied:
                return None
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(worker, range(24)))
        self.assertEqual(calls, ["apply"])
        self.assertTrue(any(result is not None for result in results))
        self.assertEqual(self.store.read_context_application(key)["state"], "APPLIED")

    def test_cross_process_replay_is_denied_before_another_model_call(self):
        self.invoke()
        with self.assertRaisesRegex(Exception, "already reserved"):
            self.invoke()
        self.assertEqual(len(self.invocations), 1)
        self.assertEqual(self.context_invocations, ["cursor-7"])

    def test_sqlite_atomic_reservation_has_one_winner_for_concurrent_workers(self):
        key = "case-A:model:concurrent-chat:concurrent-turn"
        def claim(_):
            store = GatewayCheckpointStore(self.db, mission_id="case-A")
            return store.reserve(key)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(claim, range(30)))
        self.assertEqual(results.count(True), 1)
        self.assertEqual(results.count(False), 29)

    def test_tampered_storage_never_passes_readback(self):
        self.invoke()
        key = "case-A:model:new-chat:user-turn-1"
        with sqlite3.connect(self.db) as conn:
            conn.execute(
                "UPDATE apex_session_gateway_continuations SET envelope_json=? WHERE operation_key=?",
                ('{"response_text":"tampered"}', key),
            )
        with self.assertRaisesRegex(GatewayStoreDenied, "readback|digest|invalid"):
            self.store.readback(key)

    def test_wrong_mission_cannot_claim_or_read_another_mission_checkpoint(self):
        wrong = GatewayCheckpointStore(self.db, mission_id="another-mission")
        with self.assertRaisesRegex(GatewayStoreDenied, "mission"):
            wrong.reserve("case-A:model:session:turn")
        self.invoke()
        with self.assertRaisesRegex(GatewayStoreDenied, "mission"):
            wrong.readback("case-A:model:new-chat:user-turn-1")

    def test_unsafe_symlink_db_path_is_denied(self):
        alias = Path(self.tmp.name) / "alias.db"
        alias.symlink_to(self.db)
        with self.assertRaisesRegex(GatewayStoreDenied, "symlink|regular"):
            GatewayCheckpointStore(alias, mission_id="case-A")


if __name__ == "__main__":
    unittest.main()
