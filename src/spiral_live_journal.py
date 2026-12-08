"""Proven cross-chat Spiral recovery integrated with the ORIGINAL APEX context gate.

Import the actual pinned GlacierEQ/spiral-engine runtime, not a copied
algorithm or trust-on-first-use mock. Call only with a pre-existing authorized
journal file and an independently stored, trusted exact journal head. The host
is responsible for routing its new chat ID to the proper mission and protecting
the integrity key and independently anchored revision.

This is a callable host adapter: publishing it does NOT install a global hook
into native ChatGPT conversations.
"""
from __future__ import annotations

import importlib.util
import os
import stat
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from typing import Any

try:
    import fcntl
except ImportError:  # fail closed if safe shared file locks unavailable
    fcntl = None

try:
    from .spiral_chat_handoff import (
        ChatRecovery,
        apply_recovery_to_apex,
        recover_existing_chat_session,
    )
except ImportError:  # existing PYTHONPATH=src legacy module import
    from spiral_chat_handoff import (
        ChatRecovery,
        apply_recovery_to_apex,
        recover_existing_chat_session,
    )


# Per-kernel admission serializer, preserved verbatim from the removed
# continuity_admission_guard module (2026-10-23 eradication). It serializes
# recovery/application on one kernel without blocking unrelated kernels; the
# registry owns a strong kernel reference only while admissions are active.
_ADMISSION_REGISTRY_GUARD = RLock()
_ADMISSION_ACTIVE: dict[int, list[Any]] = {}


@contextmanager
def exclusive_kernel_admission(kernel: Any) -> Iterator[None]:
    """Hold per-kernel admission through host application and executor dispatch."""
    identity = id(kernel)
    with _ADMISSION_REGISTRY_GUARD:
        entry = _ADMISSION_ACTIVE.get(identity)
        if entry is None:
            entry = [kernel, RLock(), 0]
            _ADMISSION_ACTIVE[identity] = entry
        elif entry[0] is not kernel:
            raise RuntimeError("kernel identity changed while admitting context")
        entry[2] += 1
    try:
        with entry[1]:
            yield
    finally:
        with _ADMISSION_REGISTRY_GUARD:
            entry[2] -= 1
            if entry[2] == 0:
                del _ADMISSION_ACTIVE[identity]


class SpiralChatAdmissionError(ValueError):
    """The requested chat cannot safely inherit the named mission journal."""


def load_spiral_engine(spiral_source_root: str | Path) -> Any:
    """Load actual upstream Spiral in separate namespace, preserving both packages.

    APEX has its own package called src. Direct import of src.continuity
    would select the wrong repository. Require a trusted upstream checkout.
    """
    try:
        package_path = (Path(spiral_source_root) / "src" / "__init__.py").resolve(strict=True)
    except (TypeError, ValueError, OSError) as exc:
        raise SpiralChatAdmissionError("a trusted upstream Spiral checkout is required") from exc
    if not package_path.is_file():
        raise SpiralChatAdmissionError("upstream Spiral Python package is absent")
    name = "glaciereq_verified_spiral_upstream"
    existing = sys.modules.get(name)
    if existing is not None:
        if Path(existing.__file__).resolve() != package_path:
            raise SpiralChatAdmissionError("upstream Spiral package identity changed")
        return existing
    spec = importlib.util.spec_from_file_location(
        name, str(package_path),
        submodule_search_locations=[str(package_path.parent)],
    )
    if spec is None or spec.loader is None:
        raise SpiralChatAdmissionError("could not load the original Spiral package")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def open_authenticated_chat(
    journal_path: str | Path,
    *,
    spiral_source_root: str | Path,
    chat_session_id: str,
    mission_id: str,
    objective: str,
    terminal_outcome: str,
    integrity_key: bytes,
    expected_head: str,
    fact_keys: Sequence[str] = (),
) -> tuple[Any, ChatRecovery]:
    """Recover only an EXISTING HMAC-validated journal at a trusted head.

    expected_head must be independently preserved by the owning host or
    durable ledger; a head copied from the untrusted journal provides no
    rollback protection. No new journal is created on a missing file.
    """
    if not isinstance(integrity_key, bytes) or len(integrity_key) < 16:
        raise SpiralChatAdmissionError("a protected independent HMAC key is required")
    if (not isinstance(expected_head, str) or len(expected_head) != 64
            or any(ch not in "0123456789abcdef" for ch in expected_head)):
        raise SpiralChatAdmissionError("an independently anchored 64-hex journal head is required")
    if (not isinstance(chat_session_id, str) or not chat_session_id.strip()
            or not isinstance(mission_id, str) or not mission_id.strip()
            or not isinstance(objective, str) or not objective.strip()
            or not isinstance(terminal_outcome, str) or not terminal_outcome.strip()):
        raise SpiralChatAdmissionError("exact chat and mission identity are required")
    try:
        path = Path(journal_path)
    except (TypeError, ValueError) as exc:
        raise SpiralChatAdmissionError("existing provider journal path is required") from exc
    if (fcntl is None or not hasattr(os, "O_NOFOLLOW")):
        raise SpiralChatAdmissionError("safe journal locking and no-follow open not supported on host")
    if path.is_symlink():
        raise SpiralChatAdmissionError("symbolic-link journal rejected")
    # Open first with O_NOFOLLOW and hold a shared lock for the entire validated
    # read. Spiral's writer takes exclusive locks, so cooperative appends wait.
    # Recheck device/inode/mtime/length after loading to detect path swaps.
    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        fcntl.flock(fd, fcntl.LOCK_SH)
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size == 0:
            raise SpiralChatAdmissionError("existing journal is not a nonempty regular file")
        name_before = os.stat(path, follow_symlinks=False)
        if (name_before.st_dev, name_before.st_ino) != (before.st_dev, before.st_ino):
            raise SpiralChatAdmissionError("journal replaced during source admission")

        # The original Spiral implementation owns event-chain and HMAC validation.
        upstream = load_spiral_engine(spiral_source_root)
        journal = upstream.ContinuityJournal(
            path, mission_id, objective,
            terminal_outcome=terminal_outcome, integrity_key=integrity_key,
            require_existing=True,
        )
        events = journal.events
        if not events:
            raise SpiralChatAdmissionError("empty journal must never be recreated")
        after = os.stat(path, follow_symlinks=False)
        if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != (
                before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns):
            raise SpiralChatAdmissionError("journal changed during authenticated recovery")
        head = events[-1]["sha256"]
        if head != expected_head:
            raise SpiralChatAdmissionError(
                "journal head differs from independently anchored revision: "
                "refuse stale, truncated, diverged or unanchored continuation"
            )
        recovery = recover_existing_chat_session(
            journal, chat_session_id, fact_keys=fact_keys,
        )
        if recovery.source_ref != "spiral-journal:" + expected_head:
            raise SpiralChatAdmissionError("recovered source differs from protected journal")
        return journal, recovery
    except (FileNotFoundError, NotADirectoryError, PermissionError, IsADirectoryError) as exc:
        raise SpiralChatAdmissionError("pre-existing authorized journal is unavailable") from exc
    finally:
        if fd is not None:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


def resume_authenticated_chat_in_apex(
    kernel: Any,
    recovery: ChatRecovery,
    *,
    task_instruction: str,
    target_state: str,
    operation_class: str,
    applied_to_action: bool,
    expected_mission_id: str | None = None,
    mode: str = "observation",
    action_scope: str = "none",
    operator_authorization_ref: str | None = None,
    prior_state_ref: str | None = None,
) -> Any:
    """Bind a REAL APEX kernel task and causally apply authenticated continuity.

    Caller must have built this kernel via APEX's verified/strong-boot factory.
    The binding does not perform an external provider mutation or confer any
    additional privileges. The APEX kernel validates execution mode, action
    scope and scoped authority for consequence-sensitive operations. A recovering host must actually apply the returned
    corrections, established facts and cursor in its action selection.
    """
    with exclusive_kernel_admission(kernel):
        return _bind_recovery_under_exclusive_admission(
            kernel, recovery, task_instruction=task_instruction,
            target_state=target_state, operation_class=operation_class,
            applied_to_action=applied_to_action,
            expected_mission_id=expected_mission_id,
            mode=mode, action_scope=action_scope,
            operator_authorization_ref=operator_authorization_ref,
            prior_state_ref=prior_state_ref,
        )


def _bind_recovery_under_exclusive_admission(
    kernel: Any,
    recovery: ChatRecovery,
    *,
    task_instruction: str,
    target_state: str,
    operation_class: str,
    applied_to_action: bool,
    expected_mission_id: str | None,
    mode: str,
    action_scope: str,
    operator_authorization_ref: str | None,
    prior_state_ref: str | None,
) -> Any:
    if recovery.material_context_found and expected_mission_id is None:
        raise SpiralChatAdmissionError("existing mission requires explicit host mission identity")
    if expected_mission_id is not None and (
        not isinstance(expected_mission_id, str)
        or not expected_mission_id.strip()
        or expected_mission_id != recovery.mission_id
    ):
        raise SpiralChatAdmissionError("recovered journal is not the requested mission")
    if recovery.material_context_found and applied_to_action is not True:
        raise ValueError("cannot falsely attest that recovered corrections affected action choice")
    phase = getattr(getattr(kernel, "phase", None), "value", None)
    if phase != "bootstrapped":
        raise ValueError("APEX task binding requires a fresh bootstrapped kernel")
    if not all(isinstance(v, str) and v.strip()
               for v in (task_instruction, target_state, operation_class)):
        raise ValueError("task instruction, exact target state and operation class required")
    kernel.bind_task(
        literal_instruction=task_instruction,
        target_state=target_state,
        operation_class=operation_class,
        mode=mode,
        action_scope=action_scope,
        operator_authorization_ref=operator_authorization_ref,
        prior_state_ref=prior_state_ref,
        source_refs=(recovery.source_ref,),
        verification_plan=(
            "recover previously verified source state, corrections and cursor",
            "reconcile current provider facts and unresolved external attempts",
            "verify action selection applied corrections and source authority",
            "read back the persistent journal before an external operation",
        ),
    )
    return apply_recovery_to_apex(
        kernel, recovery, applied_to_action=applied_to_action,
    )


def execute_recovered_capture_in_apex(
    kernel: Any,
    recovery: ChatRecovery,
    capture: dict[str, Any],
    *,
    authorize: Any,
    ingest_rpc: Any,
    find_tasks: Any,
    create_task: Any,
    read_task: Any,
    persist_result: Any,
    read_persisted_result: Any,
) -> dict[str, Any]:
    """One executable recovered-context -> native provider -> APEX receipt path.

    A host supplies authenticated native connectors plus a durable continuation
    writer/readback. A bounded handoff may finish without declaring the
    underlying human mission complete. No global ChatGPT hook is implied.
    """
    try:
        from .mem_capture_action_bridge import (
            build_capture,
            execute_authorized_capture,
            verify_ticktick_readback,
        )
    except ImportError:
        from mem_capture_action_bridge import (
            build_capture,
            execute_authorized_capture,
            verify_ticktick_readback,
        )
    item = build_capture(capture)
    if not recovery.mission_id or not recovery.source_ref:
        raise SpiralChatAdmissionError("authenticated existing mission required")
    resume_authenticated_chat_in_apex(
        kernel, recovery,
        task_instruction=(
            f"Continue mission {recovery.mission_id} at cursor "
            f"{recovery.cursor!r}; execute source-bound Mem capture {item.source_id}"
        ),
        target_state="APEX ingest and native owner task independently read back and persisted",
        operation_class="mem_capture_native_handoff",
        applied_to_action=True,
        expected_mission_id=recovery.mission_id,
        mode="mutation",
        action_scope="external",
        prior_state_ref=recovery.source_ref,
    )
    kernel.begin()
    try:
        result = execute_authorized_capture(
            capture, authorize=authorize, ingest_rpc=ingest_rpc,
            find_tasks=find_tasks, create_task=create_task, read_task=read_task,
        )
        ingest = result["ingest_receipt"]
        ingest_inner = ingest.get("ingest") if isinstance(ingest.get("ingest"), dict) else ingest
        ingest_id = str(
            ingest_inner.get("ingest_id") or ingest_inner.get("id")
            or ingest_inner.get("receipt_id") or ""
        )
        if not ingest_id:
            raise SpiralChatAdmissionError("native APEX ingest identity missing")

        owner_status = result.get("owner_status")
        if owner_status in {"NO_DATE_ONLY_TASK", "TASK_AUTHORITY_REQUIRED"}:
            # APEX really ingested this source. An inapplicable or unavailable
            # downstream task must not erase the executed work, and it must
            # not claim the task or the mission has completed.
            kernel.record_execution(
                "apex-ingest:" + ingest_id,
                details={"source_ref": recovery.source_ref, "owner_status": owner_status},
            )
            partial = {
                "mission_id": recovery.mission_id,
                "cursor": recovery.cursor,
                "source_id": item.source_id,
                "source_version": item.source_version,
                "ingest_id": ingest_id,
                "owner_status": owner_status,
                "idempotency_key": item.idempotency_key,
                "mission_complete": False,
            }
            saved = persist_result(partial)
            if not isinstance(saved, dict) or not saved.get("id"):
                raise SpiralChatAdmissionError("partial native ingest lacks durable continuation receipt")
            saved_id = str(saved["id"])
            reread = read_persisted_result(saved_id)
            if not isinstance(reread, dict) or not all(
                reread.get(field) == value for field, value in partial.items()
            ):
                raise SpiralChatAdmissionError("partial native ingest continuation readback mismatch")
            return {
                "status": "BOUND_PARTIAL_HANDOFF_PERSISTED",
                "source_id": item.source_id,
                "ingest_id": ingest_id,
                "owner_status": owner_status,
                "continuation_ref": saved_id,
                "apex_phase": kernel.phase.value,
                "mission_complete": False,
            }
        if owner_status != "OWNER_NATIVE_READBACK_VERIFIED":
            raise SpiralChatAdmissionError("owner-native task has not been verified")
        owner = result["task_receipt"]
        task_id = str(owner["provider_ref"])
        if not task_id:
            raise SpiralChatAdmissionError("native owner task identity missing")
        kernel.record_execution(
            "apex-ingest:" + ingest_id,
            details={"owner_ref": task_id, "source_ref": recovery.source_ref},
        )
        kernel.record_test(
            "native-action-contract:" + item.idempotency_key,
            passed=(owner["source_id"] == item.source_id
                    and owner["source_version"] == item.source_version
                    and result["mission_complete"] is False),
        )
        # A second owner-native read is required after execution, distinct from
        # the one that validated the optimistic provider outcome.
        second = verify_ticktick_readback(item, read_task(task_id))
        kernel.record_adversarial_test(
            "native-owner-second-read:" + task_id,
            passed=(second["provider_ref"] == task_id
                    and second["idempotency_key"] == item.idempotency_key),
        )
        kernel.record_verification(
            "native-correlation:" + item.source_id,
            passed=True,
            verified_gain_refs=("apex-ingest:" + ingest_id, "ticktick-task:" + task_id),
        )
        bounded = {
            "mission_id": recovery.mission_id,
            "cursor": recovery.cursor,
            "source_id": item.source_id,
            "source_version": item.source_version,
            "ingest_id": ingest_id,
            "task_id": task_id,
            "idempotency_key": item.idempotency_key,
            "mission_complete": False,
        }
        kernel.begin_persistence()
        saved = persist_result(bounded)
        if not isinstance(saved, dict) or not saved.get("id"):
            raise SpiralChatAdmissionError("durable continuation lacks provider receipt")
        saved_id = str(saved["id"])
        kernel.record_persistence("continuation:" + saved_id)
        reread = read_persisted_result(saved_id)
        matched = isinstance(reread, dict) and all(
            reread.get(field) == value for field, value in bounded.items()
        )
        final = kernel.record_readback(
            "continuation-readback:" + saved_id,
            matches_expected_state=matched,
            target_reached=matched,
            details={"source_id": item.source_id, "owner_ref": task_id},
        )
        if final.phase != "complete":
            raise SpiralChatAdmissionError("APEX bounded handoff did not complete")
        return {
            "status": "BOUND_NATIVE_HANDOFF_COMPLETE",
            "source_id": item.source_id,
            "ingest_id": ingest_id,
            "task_id": task_id,
            "continuation_ref": saved_id,
            "apex_phase": final.phase,
            "mission_complete": False,
        }
    except Exception:
        if kernel.phase.value not in {"blocked", "complete"}:
            kernel.block(
                "native capture route requires reconciliation",
                reference="capture-route:" + item.source_id,
            )
        raise
