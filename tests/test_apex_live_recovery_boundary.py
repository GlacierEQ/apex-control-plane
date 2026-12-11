"""Adversarial live-recovery boundary tests for cross-session continuity."""
import unittest

from src.apex_session_gateway import (
    GatewayDenied, Recovery, execute_with_recovered_context,
)


class LiveJournal:
    def __init__(self, recovery):
        self.recovery = recovery
        self.calls = []

    def recover(self, session, mission, *, fact_keys=()):
        self.calls.append((session, mission, tuple(fact_keys)))
        return self.recovery


class LiveRecoveryBoundaryTests(unittest.TestCase):
    def test_cached_recovery_object_is_rejected(self):
        recovery = Recovery("mission", "spiral-journal:head", "cursor")
        with self.assertRaisesRegex(GatewayDenied, "live journal"):
            execute_with_recovered_context(
                journal=recovery, chat_session_id="session",
                kernel=object(), expected_mission_id="mission",
                execute=lambda _: self.fail("must not execute"), apply_context=None,
            )

    def test_cached_recovery_attribute_is_rejected(self):
        class Cached:
            recovery = Recovery("mission", "spiral-journal:head", "cursor")
        with self.assertRaisesRegex(GatewayDenied, "live journal"):
            execute_with_recovered_context(
                journal=Cached(), chat_session_id="session",
                kernel=object(), expected_mission_id="mission",
                execute=lambda _: self.fail("must not execute"), apply_context=None,
            )

    def test_fresh_empty_recovery_requires_source_identity(self):
        journal = LiveJournal(Recovery("mission", "", "", (), (), False))
        with self.assertRaisesRegex(GatewayDenied, "identify the consulted source"):
            execute_with_recovered_context(
                journal=journal, chat_session_id="session",
                kernel=object(), expected_mission_id="mission",
                execute=lambda _: self.fail("must not execute"), apply_context=None,
            )
        self.assertEqual(len(journal.calls), 1)

    def test_live_recovery_is_called_on_each_invocation(self):
        recovery = Recovery("mission", "spiral-journal:head", "", (), (), False)
        journal = LiveJournal(recovery)
        for _ in range(2):
            result = execute_with_recovered_context(
                journal=journal, chat_session_id="session",
                kernel=object(), expected_mission_id="mission",
                execute=lambda receipt: receipt.source_ref, apply_context=None,
            )
            self.assertEqual(result, "spiral-journal:head")
        self.assertEqual(len(journal.calls), 2)

    def test_requested_fact_keys_are_forwarded_to_live_read(self):
        recovery = Recovery("mission", "spiral-journal:head", "", (), ("project.cursor",), True)
        journal = LiveJournal(recovery)
        with self.assertRaisesRegex(GatewayDenied, "historical context application"):
            execute_with_recovered_context(
                journal=journal, chat_session_id="session",
                kernel=object(), expected_mission_id="mission",
                execute=lambda _: self.fail("must not execute"), apply_context=None,
                fact_keys=("project.cursor",),
            )
        self.assertEqual(journal.calls, [("session", "mission", ("project.cursor",))])


if __name__ == "__main__":
    unittest.main()
