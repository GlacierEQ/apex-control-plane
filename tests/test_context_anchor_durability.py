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
    def test_secure_dir_rejects_symlinked_ancestor_without_creating_outside(self):
        with tempfile.TemporaryDirectory() as root:
            parent = Path(root)
            outside = parent / "outside"
            outside.mkdir(mode=0o700)
            link = parent / "redirect"
            link.symlink_to(outside, target_is_directory=True)
            redirected_store = link / "store"
            with self.assertRaises(OSError):
                bridge.secure_dir(redirected_store, create=True)
            self.assertFalse((outside / "store").exists())

    def test_secure_dir_accepts_private_store_without_symlinked_ancestors(self):
        with tempfile.TemporaryDirectory() as root:
            store = Path(root) / "private"
            store.mkdir(mode=0o700)
            bridge.secure_dir(store)
            self.assertEqual(store.stat().st_mode & 0o777, 0o700)

    def test_secure_dir_closes_child_descriptor_when_fstat_fails(self):
        with tempfile.TemporaryDirectory() as root:
            store = Path(root) / "private"
            store.mkdir(mode=0o700)
            real_open = os.open
            opened = []

            def capture_open(*args, **kwargs):
                fd = real_open(*args, **kwargs)
                opened.append(fd)
                return fd

            with patch.object(bridge.os, "open", side_effect=capture_open), \\
                 patch.object(bridge.os, "fstat", side_effect=OSError("fstat failed")):
                with self.assertRaisesRegex(OSError, "fstat failed"):
                    bridge.secure_dir(store)

            # The parent descriptor and the just-opened child must both be closed.
            self.assertGreaterEqual(len(opened), 2)
            for fd in opened:
                with self.assertRaises(OSError):
                    os.fstat(fd)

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

    def test_fdopen_failure_closes_descriptor_and_removes_temporary_file(self):
        with tempfile.TemporaryDirectory() as root:
            parent = Path(root)
            anchor = parent / "mission.json"
            real_mkstemp = tempfile.mkstemp
            opened = {}

            def capture_mkstemp(*args, **kwargs):
                fd, name = real_mkstemp(*args, **kwargs)
                opened["fd"] = fd
                opened["name"] = name
                return fd, name

            with patch.object(bridge.tempfile, "mkstemp", side_effect=capture_mkstemp), patch.object(bridge.os, "fdopen", side_effect=OSError("fdopen failed")):
                with self.assertRaisesRegex(OSError, "fdopen failed"):
                    bridge.replace_anchor(anchor, {"mission_id": "mission-A", "head": "b" * 64})

            with self.assertRaises(OSError):
                os.fstat(opened["fd"])
            self.assertFalse(Path(opened["name"]).exists())
            self.assertFalse(anchor.exists())

    def test_cleanup_does_not_use_racy_existence_check(self):
        with tempfile.TemporaryDirectory() as root:
            anchor = Path(root) / "mission.json"
            with patch.object(bridge.os.path, "exists", side_effect=AssertionError("TOCTOU existence check")):
                bridge.replace_anchor(anchor, {"mission_id": "mission-A", "head": "d" * 64})
            self.assertEqual(
                json.loads(anchor.read_text()),
                {"head": "d" * 64, "mission_id": "mission-A"},
            )
            self.assertEqual(anchor.stat().st_mode & 0o777, 0o600)

    def test_fchmod_failure_closes_descriptor_and_removes_temporary_file(self):
        with tempfile.TemporaryDirectory() as root:
            parent = Path(root)
            anchor = parent / "mission.json"
            real_mkstemp = tempfile.mkstemp
            opened = {}

            def capture_mkstemp(*args, **kwargs):
                fd, name = real_mkstemp(*args, **kwargs)
                opened["fd"] = fd
                opened["name"] = name
                return fd, name

            with patch.object(bridge.tempfile, "mkstemp", side_effect=capture_mkstemp), \
                 patch.object(bridge.os, "fchmod", side_effect=OSError("fchmod failed")):
                with self.assertRaisesRegex(OSError, "fchmod failed"):
                    bridge.replace_anchor(anchor, {"mission_id": "mission-A", "head": "c" * 64})

            with self.assertRaises(OSError):
                os.fstat(opened["fd"])
            self.assertFalse(Path(opened["name"]).exists())
            self.assertFalse(anchor.exists())


if __name__ == "__main__":
    unittest.main()
