# GLACIEREQ APEX RUNTIME STATE

**Purpose:** Runtime state record for GlacierEQ APEX execution and continuity.
**Primary proactive engine:** removed 2026-10-24 (live-job proof NOT PROVEN); tool catalog: `src/tool_catalog.py`  
**Read rule:** Re-read this file and `OVERHAUL_NOTES.md` for the current proactive model.

## Runtime target

- Repository: `GlacierEQ/apex-control-plane`
- Branch: `main`
- Entrypoint: `python src/control_plane.py`
- Preserved runtime: `src/control_plane_runtime.py`
- Proactive routing config: `config/continuous_control_plane.json`
- Tool catalog: `src/tool_catalog.py`
- Continuity manifest: `config/casey_auto_boot_manifest.json`

Resolve the current revision through a repository receipt during startup. A branch name, configured connector, search hit, filename, registry label, or prior assistant statement is not proof of current runtime state.

## Governing state

```text
AUTHORITY        = OPERATOR_INTENT
OBJECTIVE        = MAXIMUM_COHERENT_ADVANCE
DIRECTION        = EXPAND_CAPABILITY
PRESERVATION     = PRIOR_VALID_GAINS
STATE_EVOLUTION  = CURRENT_STATE ⊕ VERIFIED_GAIN
```

Historical or `canonical` labels are evidence/topology classifications only. They do not control current project direction.

## Every-turn execution sequence

1. Pull current context: original user direction, corrections, continuity, current conversation, and relevant project/provider state.
2. Preserve and reuse prior valid gains alongside that fresh read. Apparent sufficiency, low complexity, or a short turn never removes the read requirement.
3. Invoke the real Sequential Thinking capability and use the recovered context to choose intelligent action for the actual objective.
4. Resolve the action's source identity, dependencies, unfinished work, and existing authorization. Inspect exact current artifacts before a mutation that depends on them.
5. Execute the authorized work through available tools. A source-bound task or plan can authorize its necessary constituent actions without repeated approval requests.
6. Verify the actual result, repair defects, and reroute failed operations while preserving unaffected progress.
7. Write meaningful resulting context to the existing owning continuation record on every turn and verify the stored state. Preserve the outcome, corrections, source links, unfinished work, and next action as applicable.

A failed call is not a successful read or write. Preserve its exact failure and
use available alternatives. A short or empty-history turn still completes the
read/action/write cycle; no fabricated fact or empty ceremony is needed.

## Current proactive model

The direct CLI executes supplied commands. `run_admitted_session` owns the
controlled model-host read/action/write lifecycle: it calls the live journal,
applies recovered context, invokes the host action, persists the response, and
reads it back. A cached recovery object cannot replace a current journal read.

Missing retrieval, an incomplete receipt, or a legacy startup checklist never
creates general permission authority. Recover or route around the affected
dependency and continue independent authorized work. Actual source ambiguity,
account restrictions, destructive-action scope, and uncertain provider effects
remain specific to the operation they affect. Reconcile an uncertain external
effect before retrying it.

Failure does not authorize mission shrinkage. Repair or reroute.

## Execution states

```text
OBSERVED
INFERRED
HYPOTHESIZED
PROPOSED
ATTEMPTED
EXECUTED
VERIFIED
COMMITTED
DEPLOYED
OBSERVED_IN_OPERATION
```

Only claim the strongest state proven by evidence.

## Mutation interlock

```text
known_relevant_state_consulted = true
known_state_reused_where_usable = true
material_delta_hydrated = true
continuation_resolved = true
target_identity_resolved = true
operator_intent_resolved = true
operator_plan_authorized = true
prior_valid_gains_identified = true
relevant_source_inspected = true
selected_path.artificial_minimization = false
selected_path.destructive_reduction = false
verification_plan_bound = true
```

Tool access is capability, not project authority. Pull context every turn,
using the existing owning sources and preserving useful known state. Recover
additional sources as needed to resolve the full task; do not impose an
arbitrary context count or shrink the mission to fit a receipt.

## Truth boundaries

- Operator intent controls project direction, not factual reality.
- Evidence controls factual support.
- Connector configuration is not connector success.
- Search results are not opened sources.
- A filename is not evidence.
- A generated summary is not ground truth.
- A repository, registry, governance layer, historical `canonical` designation, or assistant doctrine does not outrank later explicit Operator direction.
- A local process-health check does not establish downstream service health.
- A worker reports the exact unavailable source or failed invocation instead of issuing a generic capability denial.

## Continuation behavior

When the Operator says `continue`, pull the current owning context, recover the
nearest valid continuation, apply changes and corrections, and resume work.
Carry prior gains forward instead of restarting completed work. Persist the
new outcome and exact next action before returning.

Preserve intentionally distinct systems. Preserve prior valid gains. Extend, integrate, or repair them unless the Operator directs a different architecture or evidence shows continuation cannot satisfy the target.

## Verification behavior

After execution:

1. test;
2. adversarially inspect contradictions, regression, dependency breakage, provenance breakage, unsupported claims, state promotion, capability loss, and Operator-intent drift;
3. repair;
4. re-test;
5. verify;
6. integrate only verified gain.

```text
NEXT_STATE = CURRENT_STATE ⊕ VERIFIED_GAIN
```

## Completion

`COMPLETE` is valid only when the target is reached, material claims are supported, required receipts exist, verification passes, prior valid gains remain preserved, no unearned state promotion occurred, no material regression remains, and the result aligns with Operator intent.

A genuine blocker must be exact, evidenced, and resumable.

## Security

Never commit or place in a boot receipt:

- API keys, tokens, passwords, private keys, or session cookies;
- unredacted credentials;
- sealed or privileged payloads;
- original restricted child or medical records;
- unsupported claims that a connector, deployment, filing, source, or runtime is live.

This file records runtime state. It is not original evidence and does not replace source-native verification when current/exact external state materially matters.

**EVERY TURN: CONTEXT READ → REAL SEQUENTIAL THINKING → INTELLIGENT AUTHORIZED ACTION → VERIFY → CONTEXT WRITE → READBACK → CONTINUE.**
