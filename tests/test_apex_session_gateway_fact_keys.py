"""Regression for required-fact propagation through the real APEX model gateway."""
import unittest
from unittest.mock import patch

from src.apex_session_gateway import run_admitted_session


class RequiredFactPropagationTests(unittest.TestCase):
    def test_run_admitted_session_forwards_required_fact_keys_to_live_recovery(self):
        requested = ("project.cursor", "operator.correction")
        with patch(
            "src.apex_session_gateway.execute_with_recovered_context",
            side_effect=lambda **kwargs: kwargs,
        ) as admission:
            forwarded = run_admitted_session(
                journal=object(),
                chat_session_id="session-1",
                kernel=object(),
                expected_mission_id="mission-1",
                invocation_id="turn-1",
                fact_keys=requested,
                apply_context=lambda recovery: None,
                invoke_model=lambda receipt: None,
                resolve_source=lambda source_ref: None,
                reserve=lambda key: True,
                persist=lambda envelope: object(),
                readback=lambda checkpoint: None,
            )
        self.assertEqual(forwarded, admission.call_args.kwargs)
        self.assertEqual(forwarded["fact_keys"], requested)


if __name__ == "__main__":
    unittest.main()
