#!/usr/bin/env python3
"""CLI for fresh authenticated Spiral -> durable APPLIED ChatGPT preflight release."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.apex_session_gateway import GatewayDenied
from src.apex_session_gateway_store import GatewayCheckpointStore
from src.mission_startup import _LiveAuthenticatedJournal
from src.preflight_context_release import prepare_context_release

_HEX64 = re.compile(r"^[0-9a-f]{64}$")


class _ExpectedHeadJournal:
    """Bind each live read to the operator-supplied authenticated head."""
    def __init__(self, journal, expected_head: str):
        self._journal = journal
        self._expected_source = "spiral-journal:" + expected_head

    def recover(self, chat_session_id: str, expected_mission_id: str, *, fact_keys=()):
        recovery = self._journal.recover(
            chat_session_id, expected_mission_id, fact_keys=fact_keys
        )
        if recovery.source_ref != self._expected_source:
            raise GatewayDenied("authenticated Spiral head changed before preflight application")
        return recovery


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--spiral-root", type=Path, required=True)
    parser.add_argument("--mission-id", required=True)
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--invocation-id", required=True)
    parser.add_argument("--expected-head", required=True)
    parser.add_argument("--prompt-sha256", required=True)
    parser.add_argument(
        "--required-fact-key", action="append", default=[], metavar="KEY",
        help="authenticated Spiral fact key required for this preflight; repeat to require multiple facts",
    )
    args = parser.parse_args()
    if not _HEX64.fullmatch(args.expected_head):
        raise ValueError("expected authenticated 64-hex Spiral head")
    if not _HEX64.fullmatch(args.prompt_sha256):
        raise ValueError("expected exact hydrated-prompt SHA-256")
    if any(not isinstance(key, str) or not key.strip() for key in args.required_fact_key):
        raise ValueError("required fact keys must be nonempty text")
    required_fact_keys = tuple(dict.fromkeys(args.required_fact_key))

    journal = _LiveAuthenticatedJournal(
        bridge=ROOT / "scripts" / "chatgpt_context_bridge.py",
        store=args.store,
        spiral_root=args.spiral_root,
        mission_id=args.mission_id,
        session_id=args.session_id,
        required_fact_keys=required_fact_keys,
        runner=subprocess.run,
    )
    journal = _ExpectedHeadJournal(journal, args.expected_head)
    checkpoint_store = GatewayCheckpointStore(
        args.store / "apex-preflight-checkpoints.db",
        mission_id=args.mission_id,
    )
    receipt = prepare_context_release(
        journal,
        store=checkpoint_store,
        mission_id=args.mission_id,
        session_id=args.session_id,
        invocation_id=args.invocation_id,
        prompt_sha256=args.prompt_sha256,
    )
    print(json.dumps(receipt, sort_keys=True, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except (GatewayDenied, ValueError, OSError, KeyError, TypeError) as exc:
        print("FAIL_CLOSED: " + str(exc), file=sys.stderr)
        sys.exit(1)
