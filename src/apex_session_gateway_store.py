"""Durable SQLite callbacks for the existing source-bound APEX session gateway.

This adapter is part of the APEX execution boundary, not a replacement memory
system. It stores model-authored output and source-only, non-authoritative
memory candidates with explicit speaker and correction lineage. The host must
still authenticate Spiral and original source bytes independently.

SQLite proves durability only for hosts sharing the same owner-private file;
distributed/remote workers require a shared transactional provider backend.
"""
from __future__ import annotations

import json
import os
import sqlite3
import stat
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from typing import Any

from .apex_session_gateway import (
    ContextApplication,
    ContinuationEnvelope,
    GatewayDenied,
    MemoryProposal,
    Recovery,
    SourceAssertion,
    _envelope_digest,
    _snapshot,
)


class GatewayStoreDenied(GatewayDenied):
    """Storage integrity, ownership, mission isolation or proof failed."""


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class GatewayCheckpointStore:
    """Atomic reservation, checkpoint and independent process readback.

    Callable interfaces: `reserve`, `persist`, and `readback` can be bound
    directly into run_admitted_session. An unknown or failed model effect stays
    reserved; no automatic retry converts uncertainty into duplicate effects.
    """

    def __init__(self, path: str | Path, *, mission_id: str):
        if (not isinstance(mission_id, str) or not mission_id.strip()
                or ":" in mission_id):
            raise GatewayStoreDenied("explicit unambiguous mission identity required")
        if not isinstance(path, (str, Path)) or not str(path).strip():
            raise GatewayStoreDenied("owner-private SQLite path required")
        self.path = Path(path).expanduser()
        self.mission_id = mission_id
        self._check_private_path(create=True)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS apex_session_gateway_continuations (
                    operation_key TEXT PRIMARY KEY,
                    mission_id TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'RESERVED'
                        CHECK (state IN ('RESERVED','CHECKPOINTED')),
                    envelope_json TEXT,
                    envelope_digest TEXT,
                    reserved_at TEXT NOT NULL DEFAULT (datetime('now'))
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS apex_context_applications (
                    context_key TEXT PRIMARY KEY,
                    mission_id TEXT NOT NULL,
                    snapshot_digest TEXT NOT NULL,
                    state TEXT NOT NULL CHECK (state IN ('RESERVED','APPLIED','UNCERTAIN')),
                    application_json TEXT,
                    application_digest TEXT,
                    reserved_at TEXT NOT NULL DEFAULT (datetime('now')),
                    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
                )
            """)
            context_columns = {
                row["name"] for row in db.execute(
                    "PRAGMA table_info(apex_context_applications)"
                ).fetchall()
            }
            if "application_digest" not in context_columns:
                db.execute(
                    "ALTER TABLE apex_context_applications ADD COLUMN application_digest TEXT"
                )

    def _check_private_path(self, *, create: bool = False) -> None:
        parent = self.path.parent
        try:
            directory = os.lstat(parent)
        except OSError as exc:
            raise GatewayStoreDenied("owner-private store directory unavailable") from exc
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid()
                or directory.st_mode & 0o077):
            raise GatewayStoreDenied("store directory must be owner-private")
        try:
            f = os.lstat(self.path)
        except FileNotFoundError:
            if not create:
                raise GatewayStoreDenied("checkpoint database missing; no implicit recreation")
            flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            try:
                fd = os.open(self.path, flags, 0o600)
            except FileExistsError:
                pass  # Another authorized process won creation; validate below.
            except OSError as exc:
                raise GatewayStoreDenied("cannot initialize private checkpoint store") from exc
            else:
                os.close(fd)
            f = os.lstat(self.path)
        if (not stat.S_ISREG(f.st_mode) or f.st_uid != os.getuid()
                or f.st_mode & 0o077):
            raise GatewayStoreDenied("checkpoint database must be owner-private regular file; symlink refused")

    @contextmanager
    def _connect(self):
        self._check_private_path()
        db = sqlite3.connect(str(self.path), timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout = 30000")
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def _validate_operation_key(self, key: str) -> None:
        if not isinstance(key, str):
            raise GatewayStoreDenied("operation key must be text")
        parts = key.split(":")
        if (len(parts) != 4 or any(not part.strip() for part in parts)
                or parts[0] != self.mission_id):
            raise GatewayStoreDenied("operation mission mismatch or ambiguous key")
        if parts[1] != "model":
            raise GatewayStoreDenied("only a model invocation can be reserved by this store")

    def reserve(self, operation_key: str) -> bool:
        """Atomically insert-if-absent BEFORE the model callback."""
        self._validate_operation_key(operation_key)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            result = db.execute(
                "INSERT OR IGNORE INTO apex_session_gateway_continuations "
                "(operation_key,mission_id) VALUES (?,?)",
                (operation_key, self.mission_id),
            )
            return result.rowcount == 1

    @staticmethod
    def _context_snapshot(recovery: Recovery) -> dict[str, Any]:
        if type(recovery) is not Recovery:
            raise GatewayStoreDenied("exact recovered context required for application reservation")
        if (
            type(recovery.mission_id) is not str
            or type(recovery.source_ref) is not str
            or type(recovery.cursor) is not str
            or type(recovery.material_context_found) is not bool
            or type(recovery.corrections) is not tuple
            or type(recovery.facts) is not tuple
            or any(type(item) is not str for item in (*recovery.corrections, *recovery.facts))
        ):
            raise GatewayStoreDenied("context reservation requires immutable built-in source fields")
        if not recovery.mission_id.strip() or not recovery.source_ref.strip():
            raise GatewayStoreDenied("context reservation requires mission and source identity")
        return {
            "mission_id": recovery.mission_id,
            "source_ref": recovery.source_ref,
            "cursor": recovery.cursor,
            "corrections": list(recovery.corrections),
            "facts": list(recovery.facts),
            "material_context_found": recovery.material_context_found,
        }

    def context_key_for(
        self, recovery: Recovery, *, chat_session_id: str, invocation_id: str
    ) -> str:
        """Return the deterministic per-turn identity for one exact source snapshot."""
        payload = self._context_snapshot(recovery)
        if payload["mission_id"] != self.mission_id:
            raise GatewayStoreDenied("context snapshot mission mismatch")
        for label, value in (
            ("chat session", chat_session_id), ("invocation", invocation_id)
        ):
            if type(value) is not str or not value.strip() or ":" in value:
                raise GatewayStoreDenied(f"{label} identity must be exact, nonempty and unambiguous")
        digest = sha256(_canonical(payload).encode("utf-8")).hexdigest()
        return f"{self.mission_id}:context:{chat_session_id}:{invocation_id}--{digest}"

    def _validate_context_key(self, key: str) -> str:
        if type(key) is not str:
            raise GatewayStoreDenied("context application identity must be exact text")
        parts = key.split(":")
        if (
            len(parts) != 4
            or any(not part.strip() for part in parts)
            or parts[0] != self.mission_id
            or parts[1] != "context"
        ):
            raise GatewayStoreDenied("context application identity or mission mismatch")
        invocation, separator, digest = parts[3].rpartition("--")
        if (
            not separator
            or not invocation
            or len(digest) != 64
            or any(char not in "0123456789abcdef" for char in digest)
        ):
            raise GatewayStoreDenied("context key must contain an invocation and full SHA-256 source digest")
        return digest

    @staticmethod
    def _validate_context_application(
        recovery: Recovery, application: ContextApplication
    ) -> None:
        if type(application) is not ContextApplication:
            raise GatewayStoreDenied("exact ContextApplication receipt required")
        if (
            type(application.mission_id) is not str
            or type(application.source_ref) is not str
            or type(application.cursor) is not str
            or type(application.application_ref) is not str
            or type(application.corrections) is not tuple
            or type(application.facts) is not tuple
            or any(type(item) is not str for item in (*application.corrections, *application.facts))
            or not application.application_ref.strip()
        ):
            raise GatewayStoreDenied("context application receipt contains noncanonical fields")
        if (
            application.mission_id,
            application.source_ref,
            application.cursor,
            application.corrections,
            application.facts,
        ) != (
            recovery.mission_id,
            recovery.source_ref,
            recovery.cursor,
            recovery.corrections,
            recovery.facts,
        ):
            raise GatewayStoreDenied("context application receipt does not match reserved source snapshot")

    def reserve_context_application(self, context_key: str, recovery: Recovery) -> bool:
        """Atomically reserve one context application, independent of model action."""
        key_digest = self._validate_context_key(context_key)
        payload = self._context_snapshot(recovery)
        if payload["mission_id"] != self.mission_id:
            raise GatewayStoreDenied("context reservation mission mismatch")
        digest = "sha256:" + sha256(_canonical(payload).encode("utf-8")).hexdigest()
        if key_digest != digest.split(":", 1)[1]:
            raise GatewayStoreDenied("context key does not bind the recovered source snapshot")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            result = db.execute(
                "INSERT OR IGNORE INTO apex_context_applications "
                "(context_key,mission_id,snapshot_digest,state) VALUES (?,?,?,'RESERVED')",
                (context_key, self.mission_id, digest),
            )
            row = db.execute(
                "SELECT mission_id,snapshot_digest FROM apex_context_applications WHERE context_key=?",
                (context_key,),
            ).fetchone()
            if (
                row is None
                or row["mission_id"] != self.mission_id
                or row["snapshot_digest"] != digest
            ):
                raise GatewayStoreDenied("context reservation conflicts with a different source snapshot")
            return result.rowcount == 1

    def read_context_application(self, context_key: str) -> dict[str, Any]:
        """Independently read back context state and authenticate its APPLIED receipt."""
        key_digest = self._validate_context_key(context_key)
        with self._connect() as db:
            row = db.execute(
                "SELECT mission_id,snapshot_digest,state,application_json,application_digest "
                "FROM apex_context_applications WHERE context_key=?",
                (context_key,),
            ).fetchone()
        if row is None or row["mission_id"] != self.mission_id:
            raise GatewayStoreDenied("context application reservation not found for mission")
        if row["state"] not in {"RESERVED", "APPLIED", "UNCERTAIN"}:
            raise GatewayStoreDenied("context application state is invalid")
        if row["snapshot_digest"] != "sha256:" + key_digest:
            raise GatewayStoreDenied("context key and reserved source digest differ")
        application = None
        if row["application_json"]:
            try:
                data = json.loads(row["application_json"])
                application = ContextApplication(
                    mission_id=data["mission_id"],
                    source_ref=data["source_ref"],
                    cursor=data["cursor"],
                    corrections=tuple(data["corrections"]),
                    facts=tuple(data["facts"]),
                    application_ref=data["application_ref"],
                )
            except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
                raise GatewayStoreDenied("context application receipt is corrupt") from exc
        if row["state"] == "APPLIED" and application is None:
            raise GatewayStoreDenied("APPLIED context reservation lacks its durable receipt")
        if row["state"] == "APPLIED":
            expected = "sha256:" + sha256(row["application_json"].encode("utf-8")).hexdigest()
            if row["application_digest"] != expected:
                raise GatewayStoreDenied("context application receipt digest mismatch")
        elif application is not None or row["application_digest"] is not None:
            raise GatewayStoreDenied("unapplied context reservation contains an application receipt")
        return {
            "context_key": context_key,
            "mission_id": row["mission_id"],
            "snapshot_digest": row["snapshot_digest"],
            "state": row["state"],
            "application": application,
        }

    def complete_context_application(
        self, context_key: str, recovery: Recovery, application: ContextApplication
    ) -> str:
        """Persist an application receipt only for its matching durable reservation."""
        key_digest = self._validate_context_key(context_key)
        payload = self._context_snapshot(recovery)
        self._validate_context_application(recovery, application)
        digest = "sha256:" + sha256(_canonical(payload).encode("utf-8")).hexdigest()
        if key_digest != digest.split(":", 1)[1]:
            raise GatewayStoreDenied("context key does not bind the recovered source snapshot")
        encoded = _canonical(asdict(application))
        application_digest = "sha256:" + sha256(encoded.encode("utf-8")).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT mission_id,snapshot_digest,state,application_json,application_digest "
                "FROM apex_context_applications WHERE context_key=?",
                (context_key,),
            ).fetchone()
            if (
                row is None
                or row["mission_id"] != self.mission_id
                or row["snapshot_digest"] != digest
            ):
                raise GatewayStoreDenied("context receipt has no matching durable source reservation")
            if row["state"] == "APPLIED":
                if (
                    row["application_json"] != encoded
                    or row["application_digest"] != application_digest
                ):
                    raise GatewayStoreDenied("APPLIED context receipt cannot be replaced")
                return context_key
            if row["state"] not in {"RESERVED", "UNCERTAIN"}:
                raise GatewayStoreDenied("context application state cannot be completed")
            changed = db.execute(
                "UPDATE apex_context_applications "
                "SET state='APPLIED',application_json=?,application_digest=?,updated_at=datetime('now') "
                "WHERE context_key=? AND mission_id=? AND snapshot_digest=? "
                "AND state IN ('RESERVED','UNCERTAIN')",
                (encoded, application_digest, context_key, self.mission_id, digest),
            )
            if changed.rowcount != 1:
                raise GatewayStoreDenied("context application state changed during receipt persistence")
        return context_key

    def mark_context_application_uncertain(self, context_key: str) -> None:
        self._validate_context_key(context_key)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute(
                "UPDATE apex_context_applications SET state='UNCERTAIN',updated_at=datetime('now') "
                "WHERE context_key=? AND mission_id=? AND state='RESERVED'",
                (context_key, self.mission_id),
            )
            if changed.rowcount != 1:
                raise GatewayStoreDenied("only a RESERVED context application can become UNCERTAIN")

    def apply_context_once(
        self,
        context_key: str,
        recovery: Recovery,
        apply_context: Callable[[Recovery], ContextApplication],
        reconcile_context: Callable[[Recovery, dict[str, Any]], ContextApplication | None] | None = None,
    ) -> ContextApplication:
        """Apply once, reuse APPLIED, or require fresh reconciliation after uncertainty."""
        if not callable(apply_context):
            raise GatewayStoreDenied("context application callback required")
        created = self.reserve_context_application(context_key, recovery)
        if created:
            try:
                application = apply_context(recovery)
                self._validate_context_application(recovery, application)
            except Exception:
                self.mark_context_application_uncertain(context_key)
                raise
            try:
                self.complete_context_application(context_key, recovery, application)
            except Exception:
                try:
                    self.mark_context_application_uncertain(context_key)
                except GatewayStoreDenied:
                    # Preserve an APPLIED row if persistence committed before the error.
                    pass
                raise
        else:
            existing = self.read_context_application(context_key)
            if existing["state"] == "APPLIED":
                self._validate_context_application(recovery, existing["application"])
                return existing["application"]
            if not callable(reconcile_context):
                raise GatewayStoreDenied(
                    "prior context application is RESERVED or UNCERTAIN; fresh provider reconciliation required"
                )
            application = reconcile_context(recovery, existing)
            if application is None:
                raise GatewayStoreDenied("context application remains uncertain after provider reconciliation")
            self._validate_context_application(recovery, application)
            self.complete_context_application(context_key, recovery, application)
        verified = self.read_context_application(context_key)
        if verified["state"] != "APPLIED" or verified["application"] != application:
            raise GatewayStoreDenied("context application receipt failed independent readback")
        return verified["application"]

    def persist(self, envelope: ContinuationEnvelope) -> str:
        """Write only a validated, already-reserved envelope; never auto-promote memory."""
        if not isinstance(envelope, ContinuationEnvelope):
            raise GatewayStoreDenied("typed continuation envelope required")
        self._validate_operation_key(envelope.operation_key)
        if envelope.mission_id != self.mission_id:
            raise GatewayStoreDenied("checkpoint mission mismatch")
        if envelope.response_author != "assistant":
            raise GatewayStoreDenied("model response cannot impersonate user authorship")
        if envelope.memory_authority != "SOURCE_CANDIDATE_ONLY":
            raise GatewayStoreDenied("proposals cannot be promoted to governing memory")
        if envelope.digest != _envelope_digest(envelope):
            raise GatewayStoreDenied("checkpoint digest missing or invalid")
        if not envelope.source_ref or not envelope.chat_session_id:
            raise GatewayStoreDenied("source-bound session identity required")
        data = _snapshot(envelope)
        data["digest"] = envelope.digest
        encoded = _canonical(data)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(
                "SELECT state,mission_id FROM apex_session_gateway_continuations "
                "WHERE operation_key=?",
                (envelope.operation_key,),
            ).fetchone()
            if current is None or current["mission_id"] != self.mission_id:
                raise GatewayStoreDenied("no matching durable reservation for checkpoint")
            if current["state"] != "RESERVED":
                raise GatewayStoreDenied("checkpoint already stored; replay denied")
            result = db.execute(
                "UPDATE apex_session_gateway_continuations "
                "SET state='CHECKPOINTED',envelope_json=?,envelope_digest=? "
                "WHERE operation_key=? AND mission_id=? AND state='RESERVED'",
                (encoded, envelope.digest, envelope.operation_key, self.mission_id),
            )
            if result.rowcount != 1:
                raise GatewayStoreDenied("checkpoint state changed during persistence")
        return envelope.operation_key

    def readback(self, operation_key: str) -> ContinuationEnvelope:
        """Reopen and authenticate stored checksum + typed source/role metadata."""
        self._validate_operation_key(operation_key)
        with self._connect() as db:
            row = db.execute(
                "SELECT state,mission_id,envelope_json,envelope_digest "
                "FROM apex_session_gateway_continuations WHERE operation_key=?",
                (operation_key,),
            ).fetchone()
        if row is None or row["mission_id"] != self.mission_id:
            raise GatewayStoreDenied("checkpoint not found for selected mission")
        if row["state"] != "CHECKPOINTED" or not row["envelope_json"]:
            raise GatewayStoreDenied("checkpoint not committed; reservation remains uncertain")
        try:
            payload = json.loads(row["envelope_json"])
            attributions = tuple(SourceAssertion(**s) for s in payload["attributions"])
            proposals = tuple(
                MemoryProposal(kind=p["kind"], source=SourceAssertion(**p["source"]))
                for p in payload["memory_proposals"]
            )
            envelope = ContinuationEnvelope(
                operation_key=payload["operation_key"],
                chat_session_id=payload["chat_session_id"],
                mission_id=payload["mission_id"],
                source_ref=payload["source_ref"],
                cursor=payload["cursor"],
                corrections=tuple(payload["corrections"]),
                response_text=payload["response_text"],
                attributions=attributions,
                memory_proposals=proposals,
                digest=payload["digest"],
                response_author=payload["response_author"],
                memory_authority=payload["memory_authority"],
            )
            if (_snapshot(envelope) != {k: v for k, v in payload.items() if k != "digest"}
                    or envelope.response_author != "assistant"
                    or envelope.memory_authority != "SOURCE_CANDIDATE_ONLY"
                    or envelope.digest != row["envelope_digest"]
                    or envelope.digest != _envelope_digest(envelope)
                    or envelope.operation_key != operation_key
                    or envelope.mission_id != self.mission_id):
                raise GatewayStoreDenied("checkpoint readback digest or authority mismatch")
            return envelope
        except GatewayStoreDenied:
            raise
        except (KeyError, TypeError, ValueError, AttributeError, json.JSONDecodeError) as exc:
            raise GatewayStoreDenied("checkpoint readback invalid or corrupted") from exc
