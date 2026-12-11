"""Durable, cross-process admission-store regression for APEX model host."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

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

    @staticmethod
    def apply(recovery):
        return ContextApplication(
            recovery.mission_id, recovery.source_ref, recovery.cursor,
            recovery.corrections, tuple(recovery.facts), "host:applied:source",
        )

    def model(self, receipt):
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

    def test_legacy_context_table_migrates_updated_at_and_remains_writable(self):
        # Simulate an owner-private database created before updated_at existed.
        with self.store._connect() as db:
            db.execute("ALTER TABLE apex_context_applications DROP COLUMN updated_at")

        migrated = GatewayCheckpointStore(self.db, mission_id="case-A")
        recovery = ExistingJournal().recover("session", "case-A")
        key = "case-A:context:new-chat:legacy-snapshot"
        self.assertTrue(migrated.reserve_context_application(key, recovery))
        migrated.mark_context_application_uncertain(key)
        state = migrated.read_context_application(key)
        self.assertEqual(state["state"], "UNCERTAIN")
        with migrated._connect() as db:
            row = db.execute(
                "SELECT updated_at FROM apex_context_applications WHERE context_key=?",
                (key,),
            ).fetchone()
        self.assertIsNotNone(row["updated_at"])

    def test_actual_sqlite_store_survives_new_process_with_authorship_and_corrections(self):
        result = self.invoke()
        self.assertIn("correction", result.text)
        self.assertEqual(self.invocations, ["case-A"])
        self.assertEqual(os.stat(self.db).st_mode & 0o077, 0)
        key = "case-A:model:new-chat:user-turn-1"
        code = (
            "import json,sys;"
            "from src.apex_session_gateway_store import GatewayCheckpointStore;"
            "e=GatewayCheckpointStore(sys.argv[1], mission_id='case-A').readback(sys.argv[2]);"
            "print(json.dumps({'mission':e.mission_id,'speaker':e.memory_proposals[0].source.speaker,"
            "'corrections':list(e.corrections),'authority':e.memory_authority,"
            "'author':e.response_author,'digest':e.digest}))"
        )
        run = subprocess.run(
            [sys.executable, "-c", code, str(self.db), key],
            cwd=str(Path(__file__).resolve().parents[1]),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True,
        )
        proof = json.loads(run.stdout)
        self.assertEqual(proof["mission"], "case-A")
        self.assertEqual(proof["speaker"], "user")
        self.assertEqual(proof["authority"], "SOURCE_CANDIDATE_ONLY")
        self.assertEqual(proof["author"], "assistant")
        self.assertEqual(proof["corrections"], ["preserve the complete mission scope"])
        self.assertTrue(proof["digest"].startswith("sha256:"))

    def test_cross_process_replay_is_denied_before_another_model_call(self):
        self.invoke()
        with self.assertRaisesRegex(Exception, "already reserved"):
            self.invoke()
        self.assertEqual(len(self.invocations), 1)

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


    def test_context_application_receipt_is_durable_and_reused_without_reapplying(self):
        recovery = ExistingJournal().recover("session", "case-A")
        key = "case-A:context:session:turn-reuse"
        calls = []
        def apply(snapshot):
            calls.append("apply")
            return self.apply(snapshot)
        first = self.store.apply_context_once(key, recovery, apply)
        second = GatewayCheckpointStore(self.db, mission_id="case-A").apply_context_once(
            key, recovery, apply
        )
        self.assertEqual(first, second)
        self.assertEqual(calls, ["apply"])
        proof = self.store.read_context_application(key)
        self.assertEqual(proof["state"], "APPLIED")
        self.assertEqual(proof["application"], first)


    def test_context_application_receipt_survives_independent_process_readback(self):
        recovery = ExistingJournal().recover("session", "case-A")
        key = "case-A:context:session:turn-cross-process"
        self.store.apply_context_once(key, recovery, self.apply)
        code = (
            "import json,sys;"
            "from src.apex_session_gateway_store import GatewayCheckpointStore;"
            "r=GatewayCheckpointStore(sys.argv[1],mission_id='case-A').read_context_application(sys.argv[2]);"
            "print(json.dumps({'state':r['state'],'application_ref':r['application'].application_ref}))"
        )
        run = subprocess.run(
            [sys.executable, "-c", code, str(self.db), key],
            cwd=str(Path(__file__).resolve().parents[1]),
            capture_output=True, text=True, check=True,
        )
        proof = json.loads(run.stdout)
        self.assertEqual(proof, {"state": "APPLIED", "application_ref": "host:applied:source"})


    def test_tampered_context_application_receipt_fails_digest_readback(self):
        recovery = ExistingJournal().recover("session", "case-A")
        key = "case-A:context:session:turn-tamper"
        self.store.apply_context_once(key, recovery, self.apply)
        with sqlite3.connect(self.db) as conn:
            row = conn.execute(
                "SELECT application_json FROM apex_context_applications WHERE context_key=?",
                (key,),
            ).fetchone()
            payload = json.loads(row[0])
            payload["application_ref"] = "forged"
            tampered = json.dumps(payload, sort_keys=True, separators=(",", ":"))
            conn.execute(
                "UPDATE apex_context_applications SET application_json=? WHERE context_key=?",
                (tampered, key),
            )
        with self.assertRaisesRegex(GatewayStoreDenied, "receipt digest mismatch"):
            self.store.read_context_application(key)


    def test_interrupted_context_application_requires_fresh_reconciliation(self):
        recovery = ExistingJournal().recover("session", "case-A")
        key = "case-A:context:session:turn-uncertain"
        def fail(_):
            raise RuntimeError("interrupted after external application may have begun")
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            self.store.apply_context_once(key, recovery, fail)
        self.assertEqual(self.store.read_context_application(key)["state"], "UNCERTAIN")
        with self.assertRaisesRegex(GatewayStoreDenied, "reconciliation required"):
            self.store.apply_context_once(key, recovery, self.apply)
        reconciled = self.store.apply_context_once(
            key, recovery, self.apply,
            lambda snapshot, record: self.apply(snapshot),
        )
        self.assertEqual(self.store.read_context_application(key)["state"], "APPLIED")
        self.assertEqual(self.store.read_context_application(key)["application"], reconciled)


    def test_receipt_commit_failure_after_host_apply_becomes_uncertain_and_reconciles(self):
        recovery = ExistingJournal().recover("session", "case-A")
        key = "case-A:context:session:turn-commit-interrupted"
        applied = []

        def apply_once(snapshot):
            applied.append("apply")
            return self.apply(snapshot)

        def fail_receipt_commit(_key, _recovery, _application):
            raise GatewayStoreDenied("simulated receipt persistence interruption")

        with patch.object(
            self.store, "complete_context_application", side_effect=fail_receipt_commit
        ):
            with self.assertRaisesRegex(GatewayStoreDenied, "receipt persistence interruption"):
                self.store.apply_context_once(key, recovery, apply_once)

        interrupted = self.store.read_context_application(key)
        self.assertEqual(interrupted["state"], "UNCERTAIN")

        def reconcile(snapshot, record):
            self.assertEqual(record["state"], "UNCERTAIN")
            return self.apply(snapshot)

        result = self.store.apply_context_once(key, recovery, apply_once, reconcile)
        self.assertEqual(applied, ["apply"])
        self.assertEqual(self.store.read_context_application(key)["state"], "APPLIED")
        self.assertEqual(self.store.read_context_application(key)["application"], result)


    def test_receipt_commit_then_raises_recovers_applied_without_reapplying(self):
        recovery = ExistingJournal().recover("session", "case-A")
        key = "case-A:context:session:turn-commit-then-raise"
        applied = []
        complete = self.store.complete_context_application

        def apply_once(snapshot):
            applied.append("apply")
            return self.apply(snapshot)

        def commit_then_raise(_key, _recovery, application):
            complete(_key, _recovery, application)
            raise RuntimeError("connection lost after durable commit")

        with patch.object(
            self.store, "complete_context_application", side_effect=commit_then_raise
        ):
            result = self.store.apply_context_once(key, recovery, apply_once)

        self.assertEqual(applied, ["apply"])
        self.assertEqual(self.store.read_context_application(key)["state"], "APPLIED")
        self.assertEqual(self.store.read_context_application(key)["application"], result)
        replay = self.store.apply_context_once(key, recovery, apply_once)
        self.assertEqual(replay, result)
        self.assertEqual(applied, ["apply"])


    def test_context_reservation_rejects_changed_source_snapshot(self):
        recovery = ExistingJournal().recover("session", "case-A")
        key = "case-A:context:session:turn-source-change"
        self.assertTrue(self.store.reserve_context_application(key, recovery))
        changed = Recovery("case-A", "original:user:middle", "cursor-new",
                           ("different correction",), (), True)
        with self.assertRaisesRegex(GatewayStoreDenied, "different source snapshot"):
            self.store.reserve_context_application(key, changed)


    def test_gateway_uses_durable_context_receipt_before_model_reservation(self):
        events = []

        def apply(snapshot):
            events.append("context-apply")
            return self.apply(snapshot)

        def reserve(key):
            events.append("model-reserve")
            return self.store.reserve(key)

        def invoke():
            return run_admitted_session(
                journal=ExistingJournal(), chat_session_id="new-chat",
                kernel=RecordingKernel(), expected_mission_id="case-A",
                invocation_id="durable-context-turn", apply_context=apply,
                invoke_model=self.model,
                resolve_source=lambda ref: self._source(ref),
                reserve=reserve, persist=self.store.persist, readback=self.store.readback,
                context_store=self.store,
            )

        invoke()
        self.assertEqual(events, ["context-apply", "model-reserve"])
        with self.assertRaisesRegex(Exception, "already reserved"):
            invoke()
        self.assertEqual(events.count("context-apply"), 1)
        with sqlite3.connect(self.db) as conn:
            row = conn.execute(
                "SELECT state FROM apex_context_applications WHERE mission_id='case-A'"
            ).fetchone()
        self.assertEqual(row[0], "APPLIED")


    def test_new_model_attempt_reuses_same_context_snapshot_application(self):
        applied = []

        def apply_once(recovery):
            applied.append(recovery.cursor)
            return self.apply(recovery)

        def invoke(invocation_id):
            return run_admitted_session(
                journal=ExistingJournal(), chat_session_id="stable-chat",
                kernel=RecordingKernel(), expected_mission_id="case-A",
                invocation_id=invocation_id, apply_context=apply_once,
                invoke_model=self.model,
                resolve_source=lambda ref: self._source(ref),
                reserve=self.store.reserve, persist=self.store.persist,
                readback=self.store.readback, context_store=self.store,
            )

        first = invoke("model-attempt-1")
        second = invoke("model-attempt-2")

        self.assertEqual(first.text, second.text)
        self.assertEqual(applied, ["cursor-7"])
        self.assertEqual(self.invocations, ["case-A", "case-A"])
        with sqlite3.connect(self.db) as conn:
            contexts = conn.execute(
                "SELECT context_key,state FROM apex_context_applications WHERE mission_id='case-A'"
            ).fetchall()
            actions = conn.execute(
                "SELECT operation_key FROM apex_session_gateway_continuations WHERE mission_id='case-A' ORDER BY operation_key"
            ).fetchall()
        self.assertEqual(len(contexts), 1)
        self.assertEqual(contexts[0][1], "APPLIED")
        self.assertRegex(contexts[0][0], r"^case-A:context:stable-chat:[0-9a-f]{24}$")
        self.assertEqual(
            [row[0] for row in actions],
            ["case-A:model:stable-chat:model-attempt-1",
             "case-A:model:stable-chat:model-attempt-2"],
        )



if __name__ == "__main__":
    unittest.main()
