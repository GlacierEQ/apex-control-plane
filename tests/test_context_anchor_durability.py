"""Crash-durability contract for authenticated anchor replacement."""
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from scripts import chatgpt_context_bridge as bridge


class AnchorDurabilityTests(unittest.TestCase):
    def test_anchor_file_and_parent_directory_are_fsynced_in_order(self):
        with tempfile.TemporaryDirectory() as root:
            parent = Path(root)
            anchor = parent / "mission.json"
            events = []
            real_fsync = os.fsync
            real_replace = os.replace

            def observed_fsync(fd):
                is_directory = stat.S_ISDIR(os.fstat(fd).st_mode)
                events.append("directory_fsync" if is_directory else "file_fsync")
                return real_fsync(fd)

            def observed_replace(source, destination):
                result = real_replace(source, destination)
                events.append("replace")
                return result

            with patch.object(bridge.os, "fsync", side_effect=observed_fsync), \
                 patch.object(bridge.os, "replace", side_effect=observed_replace):
                bridge.replace_anchor(anchor, {"mission_id": "mission-A", "head": "a" * 64})

            self.assertEqual(events, ["file_fsync", "replace", "directory_fsync"])
            self.assertEqual(
                json.loads(anchor.read_text()),
                {"head": "a" * 64, "mission_id": "mission-A"},
            )
            self.assertEqual(anchor.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
