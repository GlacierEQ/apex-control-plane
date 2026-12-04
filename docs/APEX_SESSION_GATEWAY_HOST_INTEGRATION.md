# APEX Session Admission Gateway — Host Integration Contract

**Owner:** `GlacierEQ/apex-control-plane` (`main`)  
**Source:** `src/apex_session_gateway.py`,
`src/apex_session_gateway_store.py`, `src/sequential_thinking.py`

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
  -> source-matched ContextApplication
  -> actual pinned Sequential Thinking MCP invocation with current input
  -> transactional durable reservation, before model callback
  -> model receives the recovery and actual MCP invocation receipt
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
historical record skips only historical application, not the read, MCP invocation,
action or write.

An admitted action that raises or returns invalid structured provenance still
writes a diagnostic continuation before the original error is returned. It
records the operation identity, failure type, recovered corrections, and need
to reconcile the owning effect. Unvalidated assertions and raw exception
payloads are not copied into memory. The reservation remains claimed, so the
failed callback cannot silently replay. A failed persistence/readback is itself
an unresolved store operation, never a completed context write.

A new call whose action identity is already reserved still performs fresh context
recovery and the actual MCP invocation. It writes and reads back a separate
`mission:attempt:session:turn--uuid` continuation with the current source,
corrections, actual invocation receipt, and reconciliation outcome. It leaves
the original action record untouched and never replays its callback. The raised
`GatewayReconciliationRequired` identifies both the action and attempt checkpoint.

If the MCP dependency is missing, exits, returns an error, or times out, the
gateway saves a source-bound `mission:thinking:session:turn--uuid` recovery record
before raising `GatewayThinkingUnavailable`. Its `checkpoint` identifies the
read-back continuation, and `action_started` is false for this attempt. The
primary action identity is not claimed by this failure. Restore the dependency
or process route and retry through the gateway; previous attempts still require
reconciliation. Independent operations remain available. A failed recovery
write/readback is explicitly unresolved and requires store repair as well.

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

Provision Node.js 24 or newer and the committed dependency lock once in the owning APEX
checkout (and in CI):

```bash
npm ci --ignore-scripts
```

The gateway executes its own pinned
`@modelcontextprotocol/server-sequential-thinking@2.2.0` over MCP stdio. It does
not download packages during a turn or depend on a scratch checkout of the
connector-estate wrapper. Initialization, tool discovery, actual `tools/call`
responses, and the complete accepted sequence must succeed before the action.

The optional `current_request` and `decision_summaries` arguments add current-task
input while preserving existing host callers. Supply concise operational
summaries of decisions, observations, and next actions; do not pass private
reasoning transcripts. Any nonempty number of summaries is supported within
the process timeout. When omitted, the gateway sends two foundation summaries
with the current recovered source, cursor, corrections and facts. These are
compatibility defaults, not a two-step ceiling. The receipt binds all input
summaries and recovered context, including a fresh per-call attempt identity,
an input hash and actual response bookkeeping. A caller cannot provide a success receipt or skip the real process.

`AdmissionReceipt.sequential_thinking` is available to the action callback and
is persisted in the continuation. It proves the actual invocation and input
binding; it does not prove reasoning quality or the later action's success.
The stored receipt contains hashes and response bookkeeping, not the summary
text or a private thought transcript. Previously stored envelopes without this
optional field retain their digest and readback compatibility.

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
    current_request=current_user_request,
    decision_summaries=concise_current_task_decisions,  # optional sequence[str]
    apply_context=host_source_matched_application,   # -> ContextApplication
    invoke_model=host_actual_model_invocation,        # -> GatewayModelOutput
    resolve_source=authenticated_original_source_readback,  # -> OriginRecord
    reserve=store.reserve,
    persist=store.persist,
    readback=store.readback,
    context_store=store,
    reconcile_context_application=host_fresh_context_application_readback,
)
```

`context_store` persists a separate context identity and receipt. A new
reservation may call `apply_context`; an existing APPLIED receipt is reused
only for the identical recovered snapshot. Existing RESERVED/UNCERTAIN states
require `reconcile_context_application` to perform a fresh provider-side
readback and return a source-matched `ContextApplication`; the gateway never
blindly reapplies an ambiguous context effect. The model/action reservation
remains separate and occurs only after Sequential Thinking succeeds.

The above callbacks are obligations of the **real host**, not automatically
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

The affected GitHub workflows (`ci.yml`, `casebrain-ci.yml`, and
`spiral-real-journal.yml`) and `.buildkite/pipeline.yml` provision Node.js 24
and the pinned npm dependency before their Python suites. The gateway suites
include `tests.test_apex_session_gateway`, `tests.test_apex_session_gateway_store`,
and `tests.test_sequential_thinking_gateway`, alongside prior admission suites.
The Sequential Thinking integration tests invoke the actual local MCP server;
only isolated failure tests substitute an unavailable or failing transport.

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
separation remain enforced. Additional regressions cover real variable-length
MCP sequences, receipt binding, missing/failed/timed-out processes, restored
independent work, and fresh retry continuity without replaying an uncertain
effect.

**To establish permanent native enforcement:** provider-level ability to
intercept/require APEX on every new ChatGPT session must be proven, followed by
fresh native sessions with independently observed APEX invocation and memory
outcomes. Until then, label **NATIVE_BOOT_UNVERIFIED** and
**NATIVE_MEMORY_CONTROL_UNVERIFIED**, while preserving the verified
APEX-controlled runtime capabilities.
