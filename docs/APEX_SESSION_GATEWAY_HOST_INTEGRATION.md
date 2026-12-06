# APEX Session Admission Gateway — Host Integration Contract

**Owner:** `GlacierEQ/apex-control-plane` (`main`)  
**Source:** `src/apex_session_gateway.py`,
`src/apex_session_gateway_store.py`

## Enforcement boundary

An APEX-controlled **host must call** `run_admitted_session()` around **every
model invocation**, including short turns and first turns with empty history.
This controls the APEX-hosted execution path only. It does
not install a native ChatGPT startup hook, intercept ChatGPT account memory,
or override OpenAI's internal memory consolidation.

The tested lifecycle is:

```text
host independently identifies current mission
  -> call the authenticated journal's recover method on this turn
  -> APEX recovering kernel + source-matched ContextApplication
  -> transactional durable reservation, before model callback
  -> model receives the admitted recovery receipt
  -> reject unsupported source attribution and memory classification
  -> persist response as ASSISTANT-AUTHORED
  -> persist proposals as SOURCE_CANDIDATE_ONLY
  -> independent SQLite readback and digest check
  -> response can be returned
```

`journal` must implement a callable `recover(session, mission)` and identify
the consulted source in the returned `Recovery.source_ref`, even when no prior
records exist. A bare `Recovery` or a cached `journal.recovery` attribute is not
a live read. Reuse remains valuable inside a current recovery; it is never an
exception to it. Every completed output is persisted and read back. A missing
historical record skips only historical application, not the read or write.

An admitted action that raises or returns invalid structured provenance still
writes a diagnostic continuation before the original error is returned. It
records the operation identity, failure type, recovered corrections, and need
to reconcile the owning effect. Unvalidated assertions and raw exception
payloads are not copied into memory. The reservation remains claimed, so the
failed callback cannot silently replay. A failed persistence/readback is itself
an unresolved store operation, never a completed context write.

The connector path follows the same rule. `dispatch_once` supplies a
`ContinuationRecord` with `outcome_state=VERIFIED` or `UNRESOLVED`; the owning
persist callback must handle both. `MissionCheckpointStore` stores unresolved
attempts in the existing reservation row without inventing a native receipt or
advancing the cursor. They remain in `pending_connector_effects` after restart.
`reconcile_connector_checkpoint` requires a current native receipt and fresh
provider readback, preserves the prior failure context, and advances that same
record without reexecuting the provider action.

A provider model may produce incorrect free-form prose despite these controls.
The `corrections_applied` field is a model-reported claim, **not independent
semantic proof** that the model interpreted every correction correctly.
The gateway enforces provenance of structured assertions and quarantines memory
candidates; it does not certify the truth of arbitrary free-form model text.

## Concrete host wiring

Host supplies original source bytes from a separately authenticated store
(`resolve_source`); the returned `OriginRecord.speaker` must reflect
provider-original authorship, **not a model-derived guess**.

```python
from src.apex_session_gateway import run_admitted_session
from src.apex_session_gateway_store import GatewayCheckpointStore

# Caller must independently select the mission from the current user intent,
# authenticate the original Spiral journal, and create the APEX recovering kernel.
store = GatewayCheckpointStore(
    "/owner-private/apex/model-continuations.sqlite",
    mission_id=expected_mission_id,
)
output = run_admitted_session(
    journal=authenticated_spiral_journal,
    chat_session_id=host_supplied_session_id,
    kernel=apex_kernel_in_context_recovering_phase,
    expected_mission_id=expected_mission_id,
    invocation_id=host_supplied_turn_id,
    apply_context=host_source_matched_application,   # -> ContextApplication
    invoke_model=host_actual_model_invocation,        # -> GatewayModelOutput
    resolve_source=authenticated_original_source_readback,  # -> OriginRecord
    reserve=store.reserve,
    persist=store.persist,
    readback=store.readback,
)
```

The above placeholders are obligations of the **real host**, not automatically
resolved by GitHub code. The host must avoid sending messages before
`run_admitted_session` returns successfully. A host that invokes its model
outside this gateway bypasses enforcement.

## Memory rule

`MemoryProposal` is **not** a persisted instruction, profile fact, or accepted
memory. An exact user quote — including a negated correction — does not give
a model authority to relabel the quote as the opposite user instruction.
The gateway captures `user_fact` and `user_preference` proposals proactively
when original user authorship and exact source bytes are independently verified.
This requires no repeated remember command or approval. These classifications
remain source candidates, never new governing instructions or independently
verified factual conclusions. A model's `user_instruction` label is normalized
to `source_quote` and the full original user statement is retained. Current
direct instructions already carry their user-channel authority; capture does
not require repeated approval. This preserves negated corrections without
promoting an assistant classification into the opposite instruction. The durable record explicitly
marks `response_author=assistant` and
`memory_authority=SOURCE_CANDIDATE_ONLY`.

Original messages and correction source spans stay in the owning original
store. SQLite copies are only the execution proof lane, not the new source
of truth or a global cross-platform memory service.

## Security / deployment

- SQLite file and parent must be owner-private; symlinks are refused.
- All participating workers must share **the same** durable database path.
- Distributed workers require a shared transactional provider; distinct local
  SQLite copies do **not** provide cross-machine idempotency.
- Failed/ambiguous attempts retain their reservation and require provider
  reconciliation; do not silently rerun a possibly effectful model callback.
- An authenticated journal, independent source resolver and host invocation
  are non-optional; test fixtures or a model assertion cannot stand in for them.
- No real OpenAI API call, production host, native ChatGPT startup event or
  ChatGPT memory-consolidation interception has been demonstrated by CI.

## Verification

`.github/workflows/connector-mission-admission.yml` compiles the gateway and
executes `tests.test_apex_session_gateway` plus
`tests.test_apex_session_gateway_store`, alongside prior admission suites.

Historical baseline: as of 2026-10-15, Actions run
[38722354181](https://github.com/GlacierEQ/apex-control-plane/actions/runs/38722354181)
passed 54 tests, including cross-process SQLite readback, identical-session
replay denial, concurrent reservation, and source-authority regressions.
This verifies **repository behavior**, not automatic native ChatGPT integration.

Current regression coverage also exercises two consecutive turns through
filesystem context reads, a requested local artifact update, durable SQLite
context writes, and reopened-store readbacks. The second turn observes changed
source context and preserves the first result. Empty-history turns also write
real SQLite context. Source-bound facts/preferences are captured without an
approval ritual, while original-speaker checks and instruction-authority
separation remain enforced.

**To establish permanent native enforcement:** provider-level ability to
intercept/require APEX on every new ChatGPT session must be proven, followed by
fresh native sessions with independently observed APEX invocation and memory
outcomes. Until then, label **NATIVE_BOOT_UNVERIFIED** and
**NATIVE_MEMORY_CONTROL_UNVERIFIED**, while preserving the verified
APEX-controlled runtime capabilities.
