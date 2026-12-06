"""Real SQLite-backed connector continuation adapter regression tests.

Unlike in-memory mocks these prove restart, durable cursor, no-replay and tamper detection.
The SQLite proof applies to workers sharing a filesystem, NOT native ChatGPT cold boot.
"""
import json
import hashlib
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
import unittest

from src.connector_mission_router import (
    AdmissionDenied, ConnectorCapability, MissionAdmission, dispatch_once
)
from src.mission_resume import MissionCheckpointStore, ResumeError


class ConnectorContinuationSQLiteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "mission.db"
        self.store = MissionCheckpointStore(self.path, mission_id="case-A")
        self.store.initialize(
            mission_id="case-A", operator_objective="Preserve the exact case",
            desired_outcome="Durable, source-bound mission continuation",
            tasks=[{"id":"setup","order":1,"deps":[],"key":"setup-key",
                    "provider":"fixture","expected":"initialized"}]
        )
        self.mission = MissionAdmission("case-A", "case-A", True, "cursor-7",
                                        ("repair-1",), "spiral-journal:"+"a"*64)
        self.capability = ConnectorCapability("fixture", "create", True, True, True)
        self.key = "case-A:fixture:create:op-1"
        self.provider_path = Path(self.tmp.name) / "provider.db"
        with sqlite3.connect(self.provider_path) as db:
            db.execute("CREATE TABLE effects (native_id TEXT PRIMARY KEY, operation_key TEXT NOT NULL)")

    def tearDown(self):
        self.tmp.cleanup()

    def provider_effect(self):
        with sqlite3.connect(self.provider_path) as db:
            db.execute(
                "INSERT OR IGNORE INTO effects VALUES (?,?)",
                ("provider-10",self.key),
            )
        return {"native_id":"provider-10","private_data":"DO_NOT_PERSIST"}

    def provider_readback(self, native_id):
        with sqlite3.connect(self.provider_path) as db:
            row = db.execute("SELECT operation_key FROM effects WHERE native_id=?", (native_id,)).fetchone()
        return row is not None and row[0] == self.key

    def _run(self, store=None, operation="op-1"):
        ledger = store or self.store
        return dispatch_once(
            self.mission, self.capability, operation,
            ledger.reserve_connector_effect,
            self.provider_effect,
            lambda r: self.provider_readback(r["native_id"]),
            persist_continuation=lambda record: ledger.persist_connector_continuation(
                record, receipt_ref=(record.native_result or {}).get("native_id"),
                next_cursor="cursor-8" if record.outcome_state == "VERIFIED" else record.cursor),
            verify_continuation=ledger.verify_connector_continuation,
        )

    def test_durable_checkpoint_survives_new_python_process(self):
        result = self._run()
        self.assertEqual(result["native_id"], "provider-10")
        script = (
            "import json,sqlite3,sys;"
            "from src.mission_resume import MissionCheckpointStore;"
            "s=MissionCheckpointStore(sys.argv[1],mission_id='case-A');"
            "def_read=lambda p,r: sqlite3.connect(sys.argv[3]).execute('SELECT 1 FROM effects WHERE native_id=?',(r,)).fetchone() is not None;"
            "print(json.dumps(s.recover_connector_checkpoint(sys.argv[2],def_read)))"
        )
        root = Path(__file__).resolve().parents[1]
        proc = subprocess.run(
            [sys.executable, "-c", script, str(self.path), self.key, str(self.provider_path)],
            cwd=root, capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        checkpoint = json.loads(proc.stdout)
        self.assertEqual(checkpoint["cursor"], "cursor-7")
        self.assertEqual(checkpoint["next_cursor"], "cursor-8")
        self.assertEqual(checkpoint["correction_ids"], ["repair-1"])
        self.assertEqual(checkpoint["source_ref"], self.mission.source_ref)
        self.assertEqual(checkpoint["receipt_ref"], "provider-10")
        self.assertEqual(checkpoint["operation_key"], self.key)
        self.assertNotIn("private_data", json.dumps(checkpoint))
        with self.assertRaisesRegex(AdmissionDenied, "already reserved"):
            self._run(store=MissionCheckpointStore(self.path, mission_id="case-A"))

    def test_uncertain_effect_stays_reserved_and_cannot_replay(self):
        self.assertTrue(self.store.reserve_connector_effect(self.key))
        self.assertFalse(self.store.reserve_connector_effect(self.key))
        self.assertIsNone(self.store.load_connector_checkpoint(self.key))
        self.assertEqual(self.store.pending_connector_effects(), [self.key])
        attempts=[]
        with self.assertRaisesRegex(AdmissionDenied, "already reserved"):
            dispatch_once(
                self.mission,self.capability,"op-1",
                self.store.reserve_connector_effect,
                lambda: attempts.append("wrong replay"),
                lambda _: True,
                persist_continuation=lambda r: {},
                verify_continuation=lambda _: True,
            )
        self.assertEqual(attempts, [])

    def _run_failure(self, *, fail_readback=False):
        def act():
            result = self.provider_effect()
            if not fail_readback:
                raise RuntimeError("provider payload must not be persisted")
            return result
        return dispatch_once(
            self.mission, self.capability, "op-1", self.store.reserve_connector_effect,
            act, lambda result: False,
            persist_continuation=lambda record: self.store.persist_connector_continuation(
                record, receipt_ref=(record.native_result or {}).get("native_id")
            ),
            verify_continuation=self.store.verify_connector_continuation,
        )

    def test_failed_effect_writes_context_and_stays_pending_across_restart(self):
        with self.assertRaisesRegex(RuntimeError, "provider payload"):
            self._run_failure()
        reopened = MissionCheckpointStore(self.path, mission_id="case-A")
        checkpoint = reopened.load_connector_checkpoint(self.key)
        self.assertEqual(checkpoint["outcome_state"], "UNRESOLVED")
        self.assertEqual(checkpoint["failure_type"], "RuntimeError")
        self.assertEqual(checkpoint["cursor"], "cursor-7")
        self.assertEqual(checkpoint["next_cursor"], "cursor-7")
        self.assertEqual(reopened.pending_connector_effects(), [self.key])
        self.assertNotIn("provider payload", json.dumps(checkpoint))
        with self.assertRaisesRegex(AdmissionDenied, "already reserved"):
            self._run_failure()
        with sqlite3.connect(self.provider_path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM effects").fetchone()[0], 1)

    def test_failed_readback_writes_unresolved_context_without_false_promotion(self):
        with self.assertRaisesRegex(AdmissionDenied, "not independently verified"):
            self._run_failure(fail_readback=True)
        checkpoint = self.store.load_connector_checkpoint(self.key)
        self.assertEqual(checkpoint["outcome_state"], "UNRESOLVED")
        self.assertEqual(checkpoint["receipt_ref"], "provider-10")
        self.assertNotIn("private_data", json.dumps(checkpoint))
        self.assertEqual(self.store.pending_connector_effects(), [self.key])
        with self.assertRaisesRegex(ResumeError, "remains unresolved"):
            self.store.recover_connector_checkpoint(self.key, lambda p, r: True)

    def test_reconciliation_uses_fresh_provider_readback_without_reexecuting(self):
        with self.assertRaises(RuntimeError):
            self._run_failure()
        with self.assertRaisesRegex(ResumeError, "unverified"):
            self.store.reconcile_connector_checkpoint(
                self.key, receipt_ref="provider-10", next_cursor="cursor-8",
                provider_readback=lambda provider, ref: False,
            )
        self.assertEqual(self.store.pending_connector_effects(), [self.key])
        checkpoint = self.store.reconcile_connector_checkpoint(
            self.key, receipt_ref="provider-10", next_cursor="cursor-8",
            provider_readback=lambda provider, ref: self.provider_readback(ref),
        )
        self.assertEqual(checkpoint["outcome_state"], "VERIFIED")
        self.assertEqual(checkpoint["prior_unresolved_context"]["failure_type"], "RuntimeError")
        self.assertEqual(checkpoint["next_cursor"], "cursor-8")
        self.assertEqual(self.store.pending_connector_effects(), [])
        self.assertFalse(self.store.reserve_connector_effect(self.key))
        with sqlite3.connect(self.provider_path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM effects").fetchone()[0], 1)

    def test_existing_v1_verified_checkpoint_remains_readable(self):
        self._run()
        old = self.store.load_connector_checkpoint(self.key)
        old["schema"] = "glaciereq.apex.connector-continuation.v1"
        old.pop("outcome_state")
        old.pop("failure_type")
        encoded = json.dumps(old, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        digest = hashlib.sha256(encoded.encode()).hexdigest()
        with sqlite3.connect(self.path) as db:
            db.execute(
                "UPDATE connector_effect_reservations SET checkpoint_json=?,checkpoint_sha256=? WHERE operation_key=?",
                (encoded, digest, self.key),
            )
        actual = self.store.recover_connector_checkpoint(
            self.key, lambda provider, ref: self.provider_readback(ref)
        )
        self.assertEqual(actual, old)

    def test_unresolved_state_cannot_be_relabelled_verified_by_storage_state(self):
        with self.assertRaises(RuntimeError):
            self._run_failure()
        with sqlite3.connect(self.path) as db:
            db.execute(
                "UPDATE connector_effect_reservations SET state='CHECKPOINTED' WHERE operation_key=?",
                (self.key,),
            )
        with self.assertRaisesRegex(ResumeError, "outcome/state mismatch"):
            self.store.load_connector_checkpoint(self.key)

    def test_removed_failure_payload_is_corruption_not_absent_context(self):
        with self.assertRaises(RuntimeError):
            self._run_failure()
        with sqlite3.connect(self.path) as db:
            db.execute(
                "UPDATE connector_effect_reservations SET checkpoint_json=NULL WHERE operation_key=?",
                (self.key,),
            )
        with self.assertRaisesRegex(ResumeError, "integrity mismatch"):
            self.store.load_connector_checkpoint(self.key)
        self.assertEqual(self.store.pending_connector_effects(), [self.key])

    def test_wrong_mission_cannot_reserve_another_mission_key(self):
        before = self.store.pending_connector_effects()
        with self.assertRaisesRegex(ResumeError, "mission"):
            self.store.reserve_connector_effect("case-B:fixture:create:op-1")
        self.assertEqual(self.store.pending_connector_effects(), before)

    def test_parallel_claims_use_database_uniqueness(self):
        def reserve(_):
            return MissionCheckpointStore(self.path, mission_id="case-A").reserve_connector_effect(self.key)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results=list(pool.map(reserve,range(8)))
        self.assertEqual(results.count(True), 1)
        self.assertEqual(results.count(False), 7)

    def test_restart_cannot_promote_stale_or_unavailable_provider_claim(self):
        self._run()
        def unavailable(_provider,_ref):
            raise ConnectionError("provider offline")
        with self.assertRaisesRegex(ResumeError, "provider readback"):
            self.store.recover_connector_checkpoint(self.key, unavailable)
        with sqlite3.connect(self.provider_path) as db:
            db.execute("DELETE FROM effects")
        with self.assertRaisesRegex(ResumeError, "provider readback"):
            self.store.recover_connector_checkpoint(self.key, lambda p, r: self.provider_readback(r))
        self.assertIsNotNone(self.store.load_connector_checkpoint(self.key))
        self.assertFalse(self.store.reserve_connector_effect(self.key))

    def test_checkpoint_tampering_is_not_validated(self):
        self._run()
        with sqlite3.connect(self.path) as db:
            db.execute(
                "UPDATE connector_effect_reservations SET checkpoint_json=? WHERE operation_key=?",
                ('{"cursor":"injected"}', self.key)
            )
        with self.assertRaisesRegex(ResumeError, "integrity"):
            self.store.load_connector_checkpoint(self.key)


if __name__ == "__main__":
    unittest.main()
