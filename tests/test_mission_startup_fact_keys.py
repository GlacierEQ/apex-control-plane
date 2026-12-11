import json
import unittest
from types import SimpleNamespace

from src.mission_startup import _LiveAuthenticatedJournal


class LiveJournalFactKeyTests(unittest.TestCase):
    def test_gateway_requested_fact_keys_are_merged_and_deduplicated(self):
        head = "a" * 64
        payload = {
            "status": "VERIFIED_EXISTING",
            "mission_id": "mission-1",
            "session_id": "session-1",
            "head": head,
            "source_ref": "spiral-journal:" + head,
            "corrections": [],
            "facts": {
                "owner.preference": {"value": "deterministic", "source": "chat:1"},
                "project.cursor": {"value": "resume", "source": "linear:HI-161"},
            },
            "cursor": "resume:project.cursor",
            "requires_actual_action_application": True,
            "automatic_chatgpt_host_hook_verified": False,
        }
        calls = []

        def runner(command, **kwargs):
            calls.append((command, kwargs))
            return SimpleNamespace(stdout=json.dumps(payload))

        journal = _LiveAuthenticatedJournal(
            bridge="bridge.py", store="store.db", spiral_root="spiral",
            mission_id="mission-1", session_id="session-1",
            required_fact_keys=("owner.preference",), runner=runner,
        )
        recovery = journal.recover(
            "session-1", "mission-1",
            fact_keys=("project.cursor", "owner.preference", "project.cursor"),
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(recovery.mission_id, "mission-1")
        self.assertEqual({json.loads(item)["key"] for item in recovery.facts},
                         {"owner.preference", "project.cursor"})

    def test_rejects_wrong_owner_bound_session_before_recovery(self):
        def runner(*args, **kwargs):
            self.fail("runner must not execute for a mismatched session")

        journal = _LiveAuthenticatedJournal(
            bridge="bridge.py", store="store.db", spiral_root="spiral",
            mission_id="mission-1", session_id="session-1",
            required_fact_keys=(), runner=runner,
        )
        with self.assertRaises(Exception):
            journal.recover("session-2", "mission-1", fact_keys=("project.cursor",))


if __name__ == "__main__":
    unittest.main()
