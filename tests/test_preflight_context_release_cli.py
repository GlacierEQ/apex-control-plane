import contextlib
import io
import sys
import unittest
from unittest.mock import patch

from scripts import preflight_context_release as cli
from src.apex_session_gateway import GatewayDenied, Recovery


class PreflightRequiredFactKeyTests(unittest.TestCase):
    def test_cli_forwards_deduplicated_required_keys_to_live_journal(self):
        head = "a" * 64
        captured = {}

        class Journal:
            def __init__(self, **kwargs):
                captured.update(kwargs)

            def recover(self, session_id, mission_id, *, fact_keys=()):
                # Mirror the production adapter: constructor-required keys are
                # merged with per-call keys before authenticated recovery.
                requested = tuple(dict.fromkeys((
                    *captured["required_fact_keys"], *fact_keys
                )))
                captured["forwarded_fact_keys"] = requested
                return Recovery(
                    mission_id, "spiral-journal:" + head, "resume:cursor",
                    facts=tuple(requested),
                )

        argv = [
            "preflight_context_release.py", "--store", "/private/store",
            "--spiral-root", "/private/spiral", "--mission-id", "mission-one",
            "--session-id", "session-one", "--invocation-id", "invoke-one",
            "--expected-head", head, "--prompt-sha256", "b" * 64,
            "--required-fact-key", "project.cursor",
            "--required-fact-key", "owner.preference",
            "--required-fact-key", "project.cursor",
        ]
        def prepare(journal, **kwargs):
            journal.recover("session-one", "mission-one")
            return {"status": "PREFLIGHT_CONTEXT_APPLIED"}

        output = io.StringIO()
        with (
            patch.object(sys, "argv", argv),
            patch.object(cli, "_LiveAuthenticatedJournal", Journal),
            patch.object(cli, "GatewayCheckpointStore", return_value=object()),
            patch.object(cli, "prepare_context_release", side_effect=prepare),
            contextlib.redirect_stdout(output),
        ):
            cli.main()

        self.assertEqual(
            captured["required_fact_keys"],
            ("project.cursor", "owner.preference"),
        )
        self.assertEqual(
            captured["forwarded_fact_keys"],
            ("project.cursor", "owner.preference"),
        )

    def test_expected_head_wrapper_rejects_changed_source_after_fact_read(self):
        head = "a" * 64

        class ChangedJournal:
            def recover(self, session_id, mission_id, *, fact_keys=()):
                self.asserted_fact_keys = fact_keys
                return Recovery(mission_id, "spiral-journal:" + "c" * 64, "")

        wrapped = cli._ExpectedHeadJournal(ChangedJournal(), head)
        with self.assertRaisesRegex(GatewayDenied, "head changed"):
            wrapped.recover("session-one", "mission-one", fact_keys=("project.cursor",))


if __name__ == "__main__":
    unittest.main()
