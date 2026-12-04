"""Durable, cross-process admission-store regression for APEX model host."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from src.apex_session_gateway import (
    GatewayModelOutput, MemoryProposal, run_admitted_session,
)
from src.apex_session_gateway_store import GatewayCheckpointStore, GatewayStoreDenied
from src.apex_session_gateway import ContextApplication, Recovery
from tests.test_apex_session_gateway import (
    USER_MIDDLE, assertion,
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
            readback=self.store.readback,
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
                persist=persist, readback=readback,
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


    def test_context_reservation_is_distinct_from_model_action_reservation(self):
        context_key = "case-A:context:session:turn"
        action_key = "case-A:model:session:turn"
        self.assertTrue(self.store.reserve(context_key))
        self.assertTrue(self.store.reserve(action_key))
        self.assertFalse(self.store.reserve(context_key))
        self.assertFalse(self.store.reserve(action_key))


if __name__ == "__main__":
    unittest.main()
