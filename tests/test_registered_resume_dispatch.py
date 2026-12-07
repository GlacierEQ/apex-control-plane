"""Source-gated dispatch requires durable at-most-once effect receipts."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import run_owned_continuity as host
from src.apex_session_gateway import ContextApplication, GatewayModelOutput
from src.apex_session_gateway_store import GatewayCheckpointStore
from src.mission_startup import run_authenticated_mission


class RegisteredResumeDispatchTests(unittest.TestCase):
    def setUp(self):
        self.path = Path('/private/profile.json')
        self.profile = {'startup_registered_action': 'VERIFY_REQUIRED_RETRIEVED_SOURCES'}
        self.outcome = {'status': 'STARTUP_DECISION_RECORDED',
                        'startup_receipt_digest': 'sha256:one',
                        'retrieval_digest': 'sha256:two',
                        'action_source_ids': ['source:a']}
        self.receipt = {'status': 'STARTUP_DECISION_VERIFIED',
                        'registered_action': 'VERIFY_REQUIRED_RETRIEVED_SOURCES',
                        'action_result': 'REQUIRED_RETRIEVED_SOURCES_VERIFIED',
                        'startup_receipt_digest': 'sha256:one',
                        'retrieval_digest': 'sha256:two',
                        'action_source_ids': ['source:a']}

    def invoke(self, handler):
        return host.run_registered_resume(self.path, session_id='s', invocation_id='i',
            previous_session_id='old', previous_invocation_id='prior',
            handlers={'VERIFY_REQUIRED_RETRIEVED_SOURCES': handler})

    def test_authenticated_receipt_reaches_registered_consumer(self):
        calls = []
        reservation = {'state': 'RESERVED', 'operation_key': 'k',
                       'identity_digest': 'sha256:id'}
        applied = {'status': 'RESUME_EFFECT_APPLIED', 'result': 'executed'}
        with (patch.object(host, 'load_profile', return_value=self.profile),
              patch.object(host, 'run_profile', return_value=self.outcome),
              patch.object(host, 'read_startup_decision', return_value=self.receipt),
              patch.object(host, 'reserve_resume_effect', return_value=reservation),
              patch.object(host, 'persist_resume_effect', return_value=applied)):
            result = self.invoke(lambda receipt: calls.append(receipt['retrieval_digest']) or 'executed')
        self.assertEqual(result, applied)
        self.assertEqual(calls, ['sha256:two'])

    def test_mismatched_readback_blocks_consumer(self):
        for field, value in [('retrieval_digest', 'sha256:tampered'),
                             ('action_result', 'UNVERIFIED'),
                             ('startup_receipt_digest', 'sha256:changed'),
                             ('action_source_ids', ['source:other'])]:
            calls = []
            with (patch.object(host, 'load_profile', return_value=self.profile),
                  patch.object(host, 'run_profile', return_value=self.outcome),
                  patch.object(host, 'read_startup_decision', return_value={**self.receipt, field:value}),
                  patch.object(host, 'reserve_resume_effect') as reserve):
                with self.assertRaises(ValueError):
                    self.invoke(lambda receipt: calls.append(receipt))
            self.assertEqual(calls, [])
            reserve.assert_not_called()

    def test_no_registration_or_recovery_blocks_consumer(self):
        with patch.object(host, 'load_profile', return_value={}):
            with self.assertRaises(ValueError):
                self.invoke(lambda _: None)
        with (patch.object(host, 'load_profile', return_value=self.profile),
              patch.object(host, 'run_profile', return_value={'status':'NEW_INDEX'})):
            with self.assertRaises(ValueError):
                self.invoke(lambda _: None)


class DurableResumeEffectTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db = self.root / 'checkpoint.sqlite3'
        GatewayCheckpointStore(self.db, mission_id='mission-A')
        self.path = self.root / 'profile.json'
        profile = {
            'schema': host.PROFILE_SCHEMA,
            'store': str(self.root / 'store'),
            'spiral_root': str(self.root / 'spiral'),
            'bridge': str(self.root / 'bridge.py'),
            'cloud_store': str(self.root / 'cloud'),
            'cloud_index_db': str(self.root / 'index.sqlite3'),
            'checkpoint_db': str(self.db),
            'mission_id': 'mission-A',
            'namespace': 'architecture',
            'expected_cursor': 'continue:next-operation',
            'source_ids': ['drive:primary:doc-A'],
            'required_corrections': ['CONTEXT FIRST'],
            'required_fact_keys': [],
            'startup_registered_action': 'VERIFY_REQUIRED_RETRIEVED_SOURCES',
            'startup_search_query': 'APEX continuity',
            'startup_required_source_ids': ['drive:primary:doc-A'],
        }
        self.path.write_text(json.dumps(profile))
        self.path.chmod(0o600)
        self.outcome = {'status': 'STARTUP_DECISION_RECORDED',
                        'startup_receipt_digest': 'sha256:startup',
                        'retrieval_digest': 'sha256:retrieval',
                        'action_source_ids': ['drive:primary:doc-A']}
        self.receipt = {'status': 'STARTUP_DECISION_VERIFIED',
                        'registered_action': 'VERIFY_REQUIRED_RETRIEVED_SOURCES',
                        'action_result': 'REQUIRED_RETRIEVED_SOURCES_VERIFIED',
                        'startup_receipt_digest': 'sha256:startup',
                        'retrieval_digest': 'sha256:retrieval',
                        'action_source_ids': ['drive:primary:doc-A']}

    def tearDown(self):
        self.temp.cleanup()

    def invoke(self, handler):
        with (patch.object(host, 'run_profile', return_value=self.outcome),
              patch.object(host, 'read_startup_decision', return_value=self.receipt)):
            return host.run_registered_resume(
                self.path, session_id='fresh', invocation_id='turn-1',
                previous_session_id='prior', previous_invocation_id='done',
                handlers={'VERIFY_REQUIRED_RETRIEVED_SOURCES': handler})

    def _verified(self):
        return host.reserve_resume_effect(
            self.path, session_id='fresh', invocation_id='turn-1',
            verified=self.receipt)

    def _row(self):
        store = GatewayCheckpointStore(self.db, mission_id='mission-A')
        with store._connect() as db:
            return db.execute(
                "SELECT * FROM glaciereq_resume_effects").fetchone()

    def test_effect_is_applied_once_and_independently_read_back(self):
        calls = []
        first = self.invoke(lambda receipt: calls.append(receipt['retrieval_digest']) or {'changed': True})
        self.assertEqual(first['status'], 'RESUME_EFFECT_APPLIED')
        self.assertEqual(first['result'], {'changed': True})
        self.assertEqual(self._row()['state'], 'APPLIED')
        self.assertEqual(first['result_digest'],
                         'sha256:' + hashlib.sha256(b'{"changed":true}').hexdigest())
        second = self.invoke(lambda _: calls.append('REPLAYED'))
        self.assertTrue(second['replayed'])
        self.assertEqual(second['result'], {'changed': True})
        self.assertEqual(calls, ['sha256:retrieval'])
        code = (
            "import json; from pathlib import Path; "
            "from scripts import run_owned_continuity as host; "
            f"print(json.dumps(host.reserve_resume_effect(Path({str(self.path)!r}), "
            "session_id='fresh', invocation_id='turn-1', "
            f"verified={self.receipt!r})))"
        )
        independent = subprocess.run([sys.executable, "-c", code], check=True,
                                      capture_output=True, text=True)
        self.assertEqual(json.loads(independent.stdout)["state"], "APPLIED")

    def test_interrupted_reserved_effect_becomes_uncertain_without_replay(self):
        self.assertEqual(self._verified()['state'], 'RESERVED')
        calls = []
        with self.assertRaisesRegex(ValueError, 'uncertain'):
            self.invoke(lambda receipt: calls.append(receipt))
        self.assertEqual(self._row()['state'], 'UNCERTAIN')
        self.assertEqual(calls, [])

    def test_registered_effect_runs_fresh_authenticated_apex_session(self):
        checkpoint = GatewayCheckpointStore(self.db, mission_id='mission-A')
        applied = []

        def runner(command, **kwargs):
            session = command[-1]
            payload = {
                'status': 'VERIFIED_EXISTING',
                'mission_id': 'mission-A',
                'session_id': session,
                'head': 'a' * 64,
                'source_ref': 'spiral-journal:' + 'a' * 64,
                'cursor': 'continue:next-operation',
                'corrections': ['CONTEXT FIRST'],
                'facts': {'owner': {'source': 'notion:operator', 'value': 'APEX'}},
                'requires_actual_action_application': True,
                'automatic_chatgpt_host_hook_verified': False,
            }
            return subprocess.CompletedProcess(
                command, 0, stdout=json.dumps(payload), stderr='')

        def handler(verified):
            def apply_context(recovery):
                applied.append((recovery.mission_id, recovery.cursor))
                return ContextApplication(
                    recovery.mission_id, recovery.source_ref, recovery.cursor,
                    recovery.corrections, recovery.facts, 'owner-context:applied')
            def invoke_model(receipt):
                return GatewayModelOutput(
                    text=json.dumps({
                        'action': 'resume_next',
                        'cursor': receipt.cursor,
                        'recovered_fact_used': 'owner',
                    }),
                    attributions=(), memory_proposals=(),
                    corrections_applied=receipt.recovery.corrections)
            output = run_authenticated_mission(
                bridge=self.root / 'bridge.py',
                store=self.root / 'spiral-store',
                spiral_root=self.root / 'spiral',
                mission_id='mission-A',
                session_id='fresh',
                invocation_id='turn-1',
                apply_context=apply_context,
                invoke_model=invoke_model,
                resolve_source=lambda _: None,
                reserve=checkpoint.reserve,
                persist=checkpoint.persist,
                readback=checkpoint.readback,
                context_store=checkpoint,
                required_fact_keys=('owner',),
                runner=runner,
            )
            key = 'mission-A:model:fresh:turn-1'
            saved = checkpoint.readback(key)
            return {
                'apex_checkpoint_key': key,
                'apex_checkpoint_digest': saved.digest,
                'recovered_cursor': saved.cursor,
                'model_output': output.text,
            }

        result = self.invoke(handler)
        self.assertEqual(result['status'], 'RESUME_EFFECT_APPLIED')
        self.assertEqual(applied, [('mission-A', 'continue:next-operation')])
        self.assertEqual(result['result']['recovered_cursor'], 'continue:next-operation')
        self.assertEqual(
            json.loads(result['result']['model_output'])['recovered_fact_used'], 'owner')
        saved = checkpoint.readback('mission-A:model:fresh:turn-1')
        self.assertEqual(saved.chat_session_id, 'fresh')
        self.assertEqual(saved.cursor, 'continue:next-operation')
        self.assertEqual(self._row()['state'], 'APPLIED')

    def test_process_crash_after_reservation_is_reconciled_without_replay(self):
        code = (
            "from pathlib import Path; import os; "
            "from scripts import run_owned_continuity as host; "
            f"host.reserve_resume_effect(Path({str(self.path)!r}), "
            "session_id='fresh', invocation_id='turn-1', "
            f"verified={self.receipt!r}); os._exit(0)"
        )
        crashed = subprocess.run([sys.executable, "-c", code], check=False,
                                 capture_output=True, text=True)
        self.assertEqual(crashed.returncode, 0)
        calls = []
        with self.assertRaisesRegex(ValueError, 'uncertain'):
            self.invoke(lambda receipt: calls.append(receipt))
        self.assertEqual(self._row()['state'], 'UNCERTAIN')
        self.assertEqual(calls, [])

    def test_handler_failure_marks_effect_uncertain_and_prevents_retry(self):
        calls = []
        def fail(_):
            calls.append('called')
            raise RuntimeError('simulated handler interruption')
        with self.assertRaisesRegex(RuntimeError, 'interruption'):
            self.invoke(fail)
        self.assertEqual(self._row()['state'], 'UNCERTAIN')
        with self.assertRaisesRegex(ValueError, 'uncertain'):
            self.invoke(lambda _: calls.append('replayed'))
        self.assertEqual(calls, ['called'])

    def test_applied_result_tampering_blocks_replay(self):
        self.invoke(lambda _: {'changed': True})
        store = GatewayCheckpointStore(self.db, mission_id='mission-A')
        with store._connect() as db:
            db.execute("UPDATE glaciereq_resume_effects SET result_json='{}'")
            db.commit()
        calls = []
        with self.assertRaisesRegex(ValueError, 'integrity'):
            self.invoke(lambda _: calls.append('replayed'))
        self.assertEqual(calls, [])

    def test_conflicting_receipt_identity_blocks_replay(self):
        self.invoke(lambda _: {'changed': True})
        conflicting = {**self.receipt, 'retrieval_digest': 'sha256:other'}
        with self.assertRaisesRegex(ValueError, 'identity conflict'):
            host.reserve_resume_effect(
                self.path, session_id='fresh', invocation_id='turn-1',
                verified=conflicting)


if __name__ == '__main__':
    unittest.main()
