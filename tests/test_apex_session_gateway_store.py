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

from src.apex_session_gateway import (
    ContextApplication,
    GatewayModelOutput,
    MemoryProposal,
    Recovery,
    run_admitted_session,
)
from src.apex_session_gateway_store import GatewayCheckpointStore, GatewayStoreDenied
from tests.test_apex_session_gateway import (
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
            capture_output=True, text=True, check=True,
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

    def test_each_turn_reads_current_source_acts_and_writes_durable_context(self):
        context_path = Path(self.tmp.name) / "source-context.json"
        artifact = Path(self.tmp.name) / "requested-result.txt"
        events = []

        class FileJournal:
            def recover(inner, session, mission):
                state = json.loads(context_path.read_text())
                events.append(("read", state["version"]))
                return Recovery(
                    mission, context_path.as_uri(), str(state["version"]),
                    tuple(state["corrections"]), (state["work_value"],), True,
                )

        def act(receipt):
            value = receipt.recovery.facts[0]
            artifact.write_text(value)
            events.append(("act", artifact.read_text()))
            return GatewayModelOutput(
                f"Wrote requested artifact: {artifact.read_text()}", (), (),
                receipt.recovery.corrections,
            )

        def persist(envelope):
            key = self.store.persist(envelope)
            events.append(("write", envelope.cursor))
            return key

        def readback(key):
            envelope = GatewayCheckpointStore(self.db, mission_id="case-A").readback(key)
            events.append(("readback", envelope.cursor))
            return envelope

        journal = FileJournal()
        for version, value in ((1, "first result"), (2, "corrected result")):
            context_path.write_text(json.dumps({
                "version": version, "work_value": value,
                "corrections": [] if version == 1 else ["apply the updated source"],
            }))
            run_admitted_session(
                journal=journal, chat_session_id="same-chat", kernel=RecordingKernel(),
                expected_mission_id="case-A", invocation_id=f"turn-{version}",
                apply_context=self.apply, invoke_model=act,
                resolve_source=self._source, reserve=self.store.reserve,
                persist=persist, readback=readback, context_store=self.store,
            )
        self.assertEqual(events, [
            ("read", 1), ("act", "first result"), ("write", "1"), ("readback", "1"),
            ("read", 2), ("act", "corrected result"), ("write", "2"), ("readback", "2"),
        ])
        self.assertEqual(artifact.read_text(), "corrected result")
        reopened = GatewayCheckpointStore(self.db, mission_id="case-A")
        first = reopened.readback("case-A:model:same-chat:turn-1")
        second = reopened.readback("case-A:model:same-chat:turn-2")
        self.assertEqual(first.corrections, ())
        self.assertEqual(second.corrections, ("apply the updated source",))
        self.assertIn("first result", first.response_text)
        self.assertIn("corrected result", second.response_text)

    def test_empty_history_turn_still_writes_and_reads_back_real_sqlite_context(self):
        reads = []
        class EmptyJournal:
            def recover(inner, session, mission):
                reads.append((session, mission))
                return Recovery(mission, "journal:empty-query-result", "")

        output = run_admitted_session(
            journal=EmptyJournal(), chat_session_id="fresh-chat", kernel=RecordingKernel(),
            expected_mission_id="case-A", invocation_id="fresh-turn",
            apply_context=None,
            invoke_model=lambda receipt: GatewayModelOutput("Completed the current request.", (), (), ()),
            resolve_source=self._source, reserve=self.store.reserve,
            persist=self.store.persist, readback=self.store.readback,
            context_store=self.store,
        )
        self.assertEqual(reads, [("fresh-chat", "case-A")])
        actual = GatewayCheckpointStore(self.db, mission_id="case-A").readback(
            "case-A:model:fresh-chat:fresh-turn"
        )
        self.assertEqual(actual.response_text, output.text)
        self.assertEqual(actual.source_ref, "journal:empty-query-result")

    def test_failed_action_writes_recoverable_context_without_replaying_effect(self):
        artifact = Path(self.tmp.name) / "uncertain-effect.txt"
        attempts = []
        def fail_after_effect(receipt):
            attempts.append(receipt.mission_id)
            artifact.write_text("effect occurred before callback failed")
            raise RuntimeError("unvalidated provider details must not enter context")

        def invoke():
            return run_admitted_session(
                journal=ExistingJournal(), chat_session_id="failed-chat", kernel=RecordingKernel(),
                expected_mission_id="case-A", invocation_id="failed-turn",
                apply_context=self.apply, invoke_model=fail_after_effect,
                resolve_source=self._source, reserve=self.store.reserve,
                persist=self.store.persist, readback=self.store.readback,
                context_store=self.store,
            )
        with self.assertRaisesRegex(RuntimeError, "unvalidated provider"):
            invoke()
        actual = GatewayCheckpointStore(self.db, mission_id="case-A").readback(
            "case-A:model:failed-chat:failed-turn"
        )
        self.assertTrue(artifact.exists())
        self.assertIn("UNRESOLVED", actual.response_text)
        self.assertIn("RuntimeError", actual.response_text)
        self.assertIn("Reconcile", actual.response_text)
        self.assertNotIn("unvalidated provider details", actual.response_text)
        self.assertEqual(actual.memory_proposals, ())
        with self.assertRaisesRegex(Exception, "reserved"):
            invoke()
        self.assertEqual(attempts, ["case-A"])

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

        complete = self.store.complete_context_application

        def fail_receipt_commit(_key, _recovery, _application):
            raise GatewayStoreDenied("simulated receipt persistence interruption")

        self.store.complete_context_application = fail_receipt_commit
        with self.assertRaisesRegex(GatewayStoreDenied, "receipt persistence interruption"):
            self.store.apply_context_once(key, recovery, apply_once)
        self.store.complete_context_application = complete

        interrupted = self.store.read_context_application(key)
        self.assertEqual(interrupted["state"], "UNCERTAIN")

        def reconcile(snapshot, record):
            self.assertEqual(record["state"], "UNCERTAIN")
            return self.apply(snapshot)

        result = self.store.apply_context_once(key, recovery, apply_once, reconcile)
        self.assertEqual(applied, ["apply"])
        self.assertEqual(self.store.read_context_application(key)["state"], "APPLIED")
        self.assertEqual(self.store.read_context_application(key)["application"], result)

    def test_context_reservation_rejects_changed_source_snapshot(self):
        recovery = ExistingJournal().recover("session", "case-A")
        key = "case-A:context:session:turn-source-change"
        self.assertTrue(self.store.reserve_context_application(key, recovery))
        changed = Recovery("case-A", "original:user:middle", "cursor-new",
                           ("different correction",), (), True)
        with self.assertRaisesRegex(GatewayStoreDenied, "different source snapshot"):
            self.store.reserve_context_application(key, changed)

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
