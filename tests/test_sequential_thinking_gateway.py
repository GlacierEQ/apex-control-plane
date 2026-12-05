"""Actual MCP integration plus isolated transport-failure tests for the turn path."""
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from time import monotonic
from unittest.mock import patch

from src.apex_session_gateway import (
    ContextApplication,
    GatewayModelOutput,
    GatewayReconciliationRequired,
    GatewayThinkingUnavailable,
    Recovery,
    run_admitted_session,
)
from src.apex_session_gateway_store import GatewayCheckpointStore
from src.sequential_thinking import (
    SERVER_NAME,
    SERVER_VERSION,
    SequentialThinkingError,
    ThinkingReceipt,
    ThinkingRequest,
    _arguments,
    _digest,
    invoke_sequential_thinking,
    verify_receipt,
)


class SequentialGatewayIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.context = self.root / 'context.json'
        self.context.write_text(json.dumps({'version': 1, 'result': 'initial result', 'corrections': []}))
        self.db = self.root / 'continuity.sqlite'
        self.store = GatewayCheckpointStore(self.db, mission_id='mission')
        self.events = []
        self.artifact = self.root / 'result.txt'
        owner = self

        class Journal:
            def recover(self, session, mission):
                state = json.loads(owner.context.read_text())
                owner.events.append(('read', state['version']))
                return Recovery(mission, owner.context.as_uri(), str(state['version']),
                                tuple(state['corrections']), (state['result'],), True)
        self.journal = Journal()

    def apply(self, recovery):
        return ContextApplication(recovery.mission_id, recovery.source_ref, recovery.cursor,
                                  recovery.corrections, recovery.facts, 'context-applied')

    def model(self, receipt):
        self.assertIsNotNone(receipt.sequential_thinking)
        self.assertEqual(receipt.sequential_thinking.tool, 'sequentialthinking')
        self.artifact.write_text(receipt.recovery.facts[0])
        self.events.append(('act', receipt.cursor))
        return GatewayModelOutput('Wrote ' + self.artifact.read_text(), (), (), receipt.recovery.corrections)

    def persist(self, envelope):
        result = self.store.persist(envelope)
        self.events.append(('write', envelope.cursor))
        return result

    def readback(self, key):
        result = GatewayCheckpointStore(self.db, mission_id='mission').readback(key)
        self.events.append(('readback', result.cursor))
        return result

    def run_turn(self, turn, request='Continue the authorized task.', *, summaries=(), model=None):
        return run_admitted_session(
            journal=self.journal, chat_session_id='session', kernel=None,
            expected_mission_id='mission', invocation_id=turn,
            current_request=request, decision_summaries=summaries,
            apply_context=self.apply, invoke_model=model or self.model,
            resolve_source=lambda _: None, reserve=self.store.reserve,
            persist=self.persist, readback=self.readback,
            context_store=self.store,
        )

    def test_real_mcp_runs_between_fresh_context_and_action_on_brief_followup(self):
        invocations = []
        def observed_call(request):
            self.events.append(('think', request.cursor))
            receipt = invoke_sequential_thinking(request)
            invocations.append(receipt)
            return receipt
        with patch('src.apex_session_gateway.invoke_sequential_thinking', observed_call):
            self.run_turn('turn-1', 'Create the requested result.')
            self.context.write_text(json.dumps({'version': 2, 'result': 'corrected result',
                                                'corrections': ['use the changed source']}))
            self.run_turn('turn-2', 'ok')
        self.assertEqual(self.events, [
            ('read', 1), ('think', '1'), ('act', '1'), ('write', '1'), ('readback', '1'),
            ('read', 2), ('think', '2'), ('act', '2'), ('write', '2'), ('readback', '2'),
        ])
        self.assertEqual(self.artifact.read_text(), 'corrected result')
        self.assertNotEqual(invocations[0].invocation_ref, invocations[1].invocation_ref)
        self.assertNotEqual(invocations[0].request_sha256, invocations[1].request_sha256)
        for i, invocation in enumerate(invocations, 1):
            saved = GatewayCheckpointStore(self.db, mission_id='mission').readback(
                f'mission:model:session:turn-{i}')
            self.assertEqual(saved.sequential_thinking, invocation)
            self.assertEqual(invocation.server_version, '2.2.0')
            self.assertEqual(invocation.accepted_steps, (1, 2))

    def test_task_specific_variable_sequence_uses_actual_mcp_and_binds_all_inputs(self):
        summaries = (
            'Use the freshly recovered source for the requested result.',
            'Write the result to the existing authorized artifact.',
            'Read the artifact to verify its actual content.',
            'Persist the observed outcome and current source lineage.',
        )
        self.run_turn('four-steps', summaries=summaries)
        actual = self.store.readback('mission:model:session:four-steps').sequential_thinking
        self.assertEqual(actual.accepted_steps, (1, 2, 3, 4))
        self.assertEqual(len(json.loads(actual.results_json)), 4)
        self.assertFalse(json.loads(actual.results_json)[-1]['nextThoughtNeeded'])
        self.assertNotIn(summaries[0], actual.results_json)
        # A previous accepted tool receipt cannot replace a new input sequence.
        with patch('src.apex_session_gateway.invoke_sequential_thinking', return_value=actual):
            with self.assertRaises(GatewayThinkingUnavailable):
                self.run_turn('four-steps', summaries=summaries + ('Inspect a new result.',))
        self.assertEqual(sum(event[0] == 'act' for event in self.events), 1)

    def test_reserved_retry_saves_fresh_attempt_without_replaying_uncertain_effect(self):
        calls = []
        def uncertain_action(receipt):
            calls.append(receipt.sequential_thinking.invocation_ref)
            self.artifact.write_text('effect already occurred')
            raise RuntimeError('provider result unknown')
        with self.assertRaisesRegex(RuntimeError, 'provider result unknown'):
            self.run_turn('reserved', model=uncertain_action)
        original = self.store.readback('mission:model:session:reserved')
        self.context.write_text(json.dumps({'version': 2, 'result': 'fresh context',
                                            'corrections': ['reconcile the prior effect']}))
        self.events.clear()
        with self.assertRaises(GatewayReconciliationRequired) as caught:
            self.run_turn('reserved', 'Continue', model=uncertain_action)
        attempt = self.store.readback(caught.exception.checkpoint)
        self.assertTrue(attempt.operation_key.startswith('mission:attempt:session:reserved--'))
        self.assertEqual(attempt.cursor, '2')
        self.assertEqual(attempt.corrections, ('reconcile the prior effect',))
        self.assertIn('Reconcile', attempt.response_text)
        self.assertNotEqual(attempt.sequential_thinking.invocation_ref,
                            original.sequential_thinking.invocation_ref)
        self.assertEqual(self.events, [('read', 2), ('write', '2'), ('readback', '2')])
        self.assertEqual(self.store.readback(original.operation_key), original)
        self.assertFalse(caught.exception.action_started)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.artifact.read_text(), 'effect already occurred')
        # Another task remains executable under its own action identity.
        self.run_turn('independent-after-reserved')
        self.assertEqual(self.artifact.read_text(), 'fresh context')

    def test_missing_adapter_writes_recovery_and_original_action_can_retry(self):
        with patch('src.sequential_thinking._command', side_effect=SequentialThinkingError('server-not-installed')):
            with self.assertRaises(GatewayThinkingUnavailable) as caught:
                self.run_turn('same-action')
        failure = caught.exception
        self.assertFalse(failure.action_started)
        self.assertTrue(failure.checkpoint.startswith('mission:thinking:session:'))
        saved = self.store.readback(failure.checkpoint)
        self.assertIn('NOT_STARTED', saved.response_text)
        self.assertIn('npm ci', saved.response_text)
        self.assertIsNone(saved.sequential_thinking)
        self.assertFalse(self.artifact.exists())
        with sqlite3.connect(self.db) as db:
            count = db.execute('SELECT count(*) FROM apex_session_gateway_continuations WHERE operation_key=?',
                               ('mission:model:session:same-action',)).fetchone()[0]
        self.assertEqual(count, 0)
        # Restored routing supports independent work and the original identity.
        self.run_turn('independent-action')
        self.run_turn('same-action')
        self.assertEqual(self.artifact.read_text(), 'initial result')

    def test_incompatible_node_runtime_records_actionable_recovery(self):
        wrong_node = subprocess.CompletedProcess(['node', '--version'], 0, 'v22.0.0\n', '')
        with patch('src.sequential_thinking.subprocess.run', return_value=wrong_node):
            with self.assertRaises(GatewayThinkingUnavailable) as caught:
                self.run_turn('wrong-node')
        saved = self.store.readback(caught.exception.checkpoint)
        self.assertIn('Node.js 24 or newer', saved.response_text)
        self.assertFalse(self.artifact.exists())
        self.run_turn('wrong-node')
        self.assertEqual(self.artifact.read_text(), 'initial result')

    def test_stale_receipt_does_not_admit_another_turn(self):
        self.run_turn('first')
        old = self.store.readback('mission:model:session:first').sequential_thinking
        self.context.write_text(json.dumps({'version': 2, 'result': 'new content', 'corrections': []}))
        with patch('src.apex_session_gateway.invoke_sequential_thinking', return_value=old):
            with self.assertRaises(GatewayThinkingUnavailable):
                self.run_turn('second')
        self.assertEqual(self.artifact.read_text(), 'initial result')
        self.assertIn(('read', 2), self.events)
        self.assertNotIn(('act', '2'), self.events)

    def test_same_action_receipt_cannot_substitute_for_a_new_attempt(self):
        self.run_turn('same-input')
        original = self.store.readback('mission:model:session:same-input')
        with patch('src.apex_session_gateway.invoke_sequential_thinking',
                   return_value=original.sequential_thinking):
            with self.assertRaises(GatewayThinkingUnavailable) as caught:
                self.run_turn('same-input')
        saved = self.store.readback(caught.exception.checkpoint)
        self.assertIn('invocation-receipt-binding-mismatch', saved.response_text)
        self.assertEqual(sum(event[0] == 'act' for event in self.events), 1)
        self.assertEqual(self.store.readback(original.operation_key), original)

    def test_tool_error_is_recorded_before_dependent_action(self):
        server = self.root / 'failing_mcp.py'
        server.write_text('''import json,sys
for line in sys.stdin:
    message=json.loads(line)
    if 'id' not in message: continue
    method=message['method']
    result=({'serverInfo':{'name':'sequential-thinking-server','version':'2.2.0'}}
            if method=='initialize' else {'tools':[{'name':'sequentialthinking'}]}
            if method=='tools/list' else {'isError':True,'content':[]})
    print(json.dumps({'jsonrpc':'2.0','id':message['id'],'result':result}),flush=True)
''')
        with patch('src.sequential_thinking._command', return_value=[sys.executable, str(server)]):
            with self.assertRaises(GatewayThinkingUnavailable) as caught:
                self.run_turn('tool-error')
        self.assertIn('sequentialthinking-call-failed', self.store.readback(caught.exception.checkpoint).response_text)
        self.assertFalse(self.artifact.exists())

    def test_null_initialize_result_is_a_controlled_protocol_failure(self):
        server = self.root / 'null_initialize.py'
        server.write_text('''import json,sys
for line in sys.stdin:
    message=json.loads(line)
    if 'id' not in message: continue
    print(json.dumps({'jsonrpc':'2.0','id':message['id'],'result':None}),flush=True)
''')
        request = ThinkingRequest('mission:model:session:null-init', 'mission', 'session',
                                  'null-init', 'Continue', 'source', '1', (), ())
        with patch('src.sequential_thinking._command', return_value=[sys.executable, str(server)]):
            with self.assertRaisesRegex(SequentialThinkingError, 'invalid-initialize-response'):
                invoke_sequential_thinking(request)

    def test_null_tools_list_result_is_a_controlled_protocol_failure(self):
        server = self.root / 'null_tools_list.py'
        server.write_text('''import json,sys
for line in sys.stdin:
    message=json.loads(line)
    if 'id' not in message: continue
    result = ({'serverInfo':{'name':'sequential-thinking-server','version':'2.2.0'}}
              if message['method']=='initialize' else None)
    print(json.dumps({'jsonrpc':'2.0','id':message['id'],'result':result}),flush=True)
''')
        request = ThinkingRequest('mission:model:session:null-tools', 'mission', 'session',
                                  'null-tools', 'Continue', 'source', '1', (), ())
        with patch('src.sequential_thinking._command', return_value=[sys.executable, str(server)]):
            with self.assertRaisesRegex(SequentialThinkingError, 'invalid-tools-list-response'):
                invoke_sequential_thinking(request)

    def test_malformed_mcp_content_items_are_a_controlled_protocol_failure(self):
        server = self.root / 'malformed_content.py'
        server.write_text('''import json,sys
for line in sys.stdin:
    message=json.loads(line)
    if 'id' not in message: continue
    method=message['method']
    result=({'serverInfo':{'name':'sequential-thinking-server','version':'2.2.0'}}
            if method=='initialize' else {'tools':[{'name':'sequentialthinking'}]}
            if method=='tools/list' else {'content':[None]})
    print(json.dumps({'jsonrpc':'2.0','id':message['id'],'result':result}),flush=True)
''')
        request = ThinkingRequest('mission:model:session:malformed-content', 'mission', 'session',
                                  'malformed-content', 'Continue', 'source', '1', (), ())
        with patch('src.sequential_thinking._command', return_value=[sys.executable, str(server)]):
            with self.assertRaisesRegex(SequentialThinkingError, 'invalid-tool-bookkeeping'):
                invoke_sequential_thinking(request)

    def test_boolean_sequence_counters_are_rejected_by_mcp_parser(self):
        server = self.root / 'boolean_counters.py'
        server.write_text('''import json,sys
for line in sys.stdin:
    message=json.loads(line)
    if 'id' not in message: continue
    method=message['method']
    accepted={'thoughtNumber':True,'thoughtHistoryLength':True,
              'totalThoughts':1,'nextThoughtNeeded':False}
    result=({'serverInfo':{'name':'sequential-thinking-server','version':'2.2.0'}}
            if method=='initialize' else {'tools':[{'name':'sequentialthinking'}]}
            if method=='tools/list' else {'content':[{'type':'text','text':json.dumps(accepted)}]})
    print(json.dumps({'jsonrpc':'2.0','id':message['id'],'result':result}),flush=True)
''')
        request = ThinkingRequest(
            'mission:model:session:boolean-counters', 'mission', 'session',
            'boolean-counters', 'Continue', 'source', '1', (), (),
            decision_summaries=('One step only.',),
        )
        with patch('src.sequential_thinking._command', return_value=[sys.executable, str(server)]):
            with self.assertRaisesRegex(SequentialThinkingError, 'invalid-tool-bookkeeping'):
                invoke_sequential_thinking(request)

    def test_receipt_verifier_rejects_boolean_sequence_counters(self):
        request = ThinkingRequest(
            'mission:model:session:boolean-receipt', 'mission', 'session',
            'boolean-receipt', 'Continue', 'source', '1', (), (),
            decision_summaries=('One step only.',),
        )
        receipt = ThinkingReceipt(
            tool='sequentialthinking', server_name=SERVER_NAME,
            server_version=SERVER_VERSION, invocation_ref='mcp-invocation:test',
            completed_at='2026-12-03T00:00:00+00:00',
            request_sha256=_digest(asdict(request)),
            input_sha256=_digest(_arguments(request)), accepted_steps=(1,),
            results_json=json.dumps([{
                'thoughtNumber': True, 'thoughtHistoryLength': True,
                'totalThoughts': 1, 'nextThoughtNeeded': False,
            }]),
        )
        with self.assertRaisesRegex(SequentialThinkingError, 'incomplete-tool-sequence'):
            verify_receipt(request, receipt)

    def test_oversized_protocol_line_is_rejected_at_the_read_boundary(self):
        server = self.root / 'oversized_line.py'
        server.write_text('''import json,sys
for line in sys.stdin:
    message=json.loads(line)
    if 'id' not in message: continue
    response = {'jsonrpc':'2.0','id':message['id'],
                'result':{'serverInfo':{'name':'sequential-thinking-server','version':'2.2.0'}},
                'padding':'x' * (1024 * 1024 + 32)}
    print(json.dumps(response),flush=True)
''')
        request = ThinkingRequest('mission:model:session:oversized', 'mission', 'session',
                                  'oversized', 'Continue', 'source', '1', (), ())
        with patch('src.sequential_thinking._command', return_value=[sys.executable, str(server)]):
            with self.assertRaisesRegex(SequentialThinkingError, 'protocol-response-too-large'):
                invoke_sequential_thinking(request)

    def test_aggregate_protocol_stream_is_bounded(self):
        server = self.root / 'aggregate_oversized_stream.py'
        server.write_text('''import json,sys
for line in sys.stdin:
    message=json.loads(line)
    if 'id' not in message: continue
    for _ in range(5):
        print(json.dumps({'jsonrpc':'2.0','method':'notifications/message',
                          'params':{'padding':'x' * 900000}}), flush=True)
''')
        request = ThinkingRequest('mission:model:session:aggregate-oversized', 'mission', 'session',
                                  'aggregate-oversized', 'Continue', 'source', '1', (), ())
        with patch('src.sequential_thinking._command', return_value=[sys.executable, str(server)]):
            with self.assertRaisesRegex(SequentialThinkingError, 'protocol-stream-too-large'):
                invoke_sequential_thinking(request)

    def test_multibyte_protocol_line_is_rejected_by_byte_limit(self):
        server = self.root / 'multibyte_oversized_line.py'
        server.write_text('''import json,sys
for line in sys.stdin:
    message=json.loads(line)
    if 'id' not in message: continue
    response = {'jsonrpc':'2.0','id':message['id'],
                'result':{'serverInfo':{'name':'sequential-thinking-server','version':'2.2.0'}},
                'padding':'é' * 600000}
    print(json.dumps(response,ensure_ascii=False),flush=True)
''')
        request = ThinkingRequest('mission:model:session:multibyte-oversized', 'mission', 'session',
                                  'multibyte-oversized', 'Continue', 'source', '1', (), ())
        with patch('src.sequential_thinking._command', return_value=[sys.executable, str(server)]):
            with self.assertRaisesRegex(SequentialThinkingError, 'protocol-response-too-large'):
                invoke_sequential_thinking(request)

    def test_timed_out_mcp_process_is_terminated(self):
        request = ThinkingRequest('mission:model:session:timeout', 'mission', 'session', 'timeout',
                                  'Continue', 'source', '1', (), ())
        started = monotonic()
        with patch('src.sequential_thinking._command', return_value=[sys.executable, '-u', '-c', 'import time; time.sleep(10)']):
            with self.assertRaisesRegex(SequentialThinkingError, 'timeout'):
                invoke_sequential_thinking(request, timeout=0.05)
        self.assertLess(monotonic() - started, 2)

    def test_stalled_stdin_cannot_escape_the_process_deadline(self):
        server = self.root / 'stalled_mcp.py'
        server.write_text('''import json,sys,time
for line in sys.stdin:
    message=json.loads(line)
    if 'id' not in message: continue
    method=message['method']
    result=({'serverInfo':{'name':'sequential-thinking-server','version':'2.2.0'}}
            if method=='initialize' else {'tools':[{'name':'sequentialthinking'}]})
    print(json.dumps({'jsonrpc':'2.0','id':message['id'],'result':result}),flush=True)
    if method=='tools/list': time.sleep(10)
''')
        request = ThinkingRequest('mission:model:session:blocked-write', 'mission', 'session',
                                  'blocked-write', 'x' * 1024 * 1024, 'source', '1', (), ())
        started = monotonic()
        with patch('src.sequential_thinking._command', return_value=[sys.executable, str(server)]):
            with self.assertRaisesRegex(SequentialThinkingError, 'timeout'):
                invoke_sequential_thinking(request, timeout=0.2)
        self.assertLess(monotonic() - started, 2)


if __name__ == '__main__':
    unittest.main()
