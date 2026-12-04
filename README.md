# APEX Control Plane — Central Orchestration & Gateway Control

The repository contains local control-plane and audit mechanisms for:

> **Host Boundary (VillAIge L6 Domain Project):** Live Mac host supervision, LaunchAgents, and `HEARTBEAT.md` stay in root [`ops/OPERATING-PLANE.md`](../../ops/OPERATING-PLANE.md) and [`ops/remote-fortress/ORG-FIT.md`](../../ops/remote-fortress/ORG-FIT.md). Do not install parallel host-controller daemons from this project.

- immutable SHA-256 transport envelopes and idempotency keys;
- explicit separation of facts, allegations, inferences, hypotheses, proposals, and recommendations;
- deterministic timeline/deadline projections;
- analytical threat signals with required alternative explanations;
- source-bound recommendations and authorized host execution with provider readback;
- connector retries, circuit breakers, dead-letter capture, and audit receipts;
- repository census/registry checks;
- **context READ → intelligent authorized ACTION → context WRITE on every turn**;
- current journal reads, preservation of prior gains, and durable continuation readback;
- explicit source and result provenance;
- **mission-outcome fidelity that rejects assistant activity as mission progress**;
- AKOS federation/adoption metadata and secret-reference-only configuration.

The controlled host composes these mechanisms with its actual authenticated
tools. Repository code and tests alone do not establish provider access or a
deployed host; the host carries authorized work through execution and readback.

## APEX execution foundation

Project direction is controlled by explicit Operator intent.

```text
AUTHORITY        = OPERATOR_INTENT
OBJECTIVE        = MAXIMUM_COHERENT_ADVANCE
PRESERVATION     = PRIOR_VALID_GAINS
STATE_EVOLUTION  = CURRENT_STATE ⊕ VERIFIED_GAIN
```

Repository labels, registries, historical `canonical` classifications, governance files, summaries, or assistant-generated doctrine are evidence and topology metadata. They do not become project-direction authority.

The proactive engine (`src/apex_proactive.py`) was removed 2026-10-24 after its live-job proof returned NOT PROVEN; the tool catalog survives as [`src/tool_catalog.py`](src/tool_catalog.py). The overhaul note is [`OVERHAUL_NOTES.md`](OVERHAUL_NOTES.md). Enforced-startup references in older sections are superseded by the 2026-10-24 overhaul.

## Source-bound session gateway

An APEX-controlled model host can enforce the source-bound session lifecycle
through [`src/apex_session_gateway.py`](src/apex_session_gateway.py) and
the owner-private, cross-process
[`src/apex_session_gateway_store.py`](src/apex_session_gateway_store.py).
See [APEX Session Gateway Host Integration](docs/APEX_SESSION_GATEWAY_HOST_INTEGRATION.md)
for invocation requirements, original-speaker integrity, memory-candidate
quarantine, reservation-before-model semantics, and the durable readback gate.

The gateway calls `journal.recover` on every turn and persists every completed
output. Short turns, empty history, or reused state do not skip either operation.
The context router likewise refuses cached-state exemption from the current
pull. Capture meaningful source-backed facts and preferences proactively;
assistant classification never becomes new user authority by itself.

The normal gateway directly invokes the real Sequential Thinking MCP after
fresh context and before the action. With Node.js 24 or newer, run
`npm ci --ignore-scripts` in this checkout to provision its pinned local dependency. Optional task-specific
`decision_summaries` support variable-length sequences; compatible defaults
remain available. The action and durable continuation receive a source-bound
receipt from the actual process. This proves invocation, not reasoning quality.
Missing or failed tooling leaves a recoverable attempt record without claiming
the action identity. Repeated reserved actions also write fresh attempt
continuity and require reconciliation without replaying the effect.

**Proof boundary:** passing gateway and SQLite tests does not install a native
ChatGPT automatic-session hook or control ChatGPT account-level memory
consolidation. A real host must invoke the gateway before every model call.
Native ChatGPT startup/memory control remains unverified.

## Execution and startup proof — current paths

**Executable behavior is the authority, not a historical gate description.**
The current `src/control_plane.py` CLI accepts explicit work and reports its native result. The older proof-bound startup and associated strict-mode docs remain historical/reference surfaces; they must not be interpreted as a new universal permission requirement or as proof that the CLI launched a worker.

- `python src/control_plane.py` reports `status=idle`, `executed=false` when no command was supplied. **Idle is not success or completion.** It identifies the missing executable request; a runner with a real mission should select an available authorized route rather than citing this result as work done.
- `python src/control_plane.py --exec PROGRAM [ARG ...]` invokes one explicit local process and reports the exit code. A process exit of zero proves only that process succeeded; it does **not** prove a provider mutation or mission completion.
- `python src/control_plane.py --run-next-local STORE CAPABILITY [--verify-file PATH] -- PROGRAM [ARG ...]` executes one queued work item with receipts. Local file readback (when used) proves the file state, not an external provider outcome.
- `src/apex_session_gateway.py` and related continuity contracts apply only where a host actually invokes them. They do not install a native ChatGPT hook.

**Repair-forward operating rule:** Attempt context recovery on every turn.
When a retrieval route, legacy startup proof, validation, or connector route is
unavailable, preserve the exact mission and prior gains, record the concrete
failure, try available alternatives, and execute independent authorized work.
Write the resulting context and recovery state through an available owning
store. Provider/account and destructive-action boundaries remain scoped to
their actual affected operations; a missing receipt is not a global veto.

Never reward or report a diagnosis, gate pass, checklist, plan, queued run, test, or self-created receipt as the requested external outcome. Verify the actual postcondition before claiming completion.

**Existing in-flight work:** [PR #220](https://github.com/GlacierEQ/apex-control-plane/pull/220) proposes broader repair-forward runtime changes but is not assumed merged. Review its current state and relevant code before changing runtime policy or duplicating its implementation.

### Executable smoke checks

```bash
python src/control_plane.py
python src/control_plane.py --exec python -c 'print("executed")'
python -m pytest -q tests/test_apex_session_gateway.py
```

The second command tests local process invocation only, and the third tests a specific gateway surface. None proves cross-provider execution by itself.

### Context read and write on every turn

Use the existing source-bearing journal's live `recover(session, mission)`
method. Return the consulted source reference even for an empty result. Reuse
prior gains together with the current read, apply current corrections, and
execute the requested work. The gateway then writes the resulting continuation
through `persist` and independently checks `readback` before returning.

No substantive-work, complexity, apparent-sufficiency, or cached-context
exception applies. Context scope follows the user's full objective; do not
impose fixed item counts or a smallest-sufficient-context ceiling. Legacy
receipts are historical evidence, not a substitute for current operations.

### State integrity

APEX distinguishes:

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

Material state promotion requires the corresponding evidence. For example, attempted work does not become executed without an execution receipt, and committed work does not become deployed without deployment proof.

### No-command status (not an execution request)

```bash
python src/control_plane.py
```

Returns an idle status; this does not generate a connector request or perform work.

### Run repository tests

```bash
npm ci --ignore-scripts
python -m pytest -q tests/
```

### Historical boot configuration

Older `CASEY_BOOT_PROFILE`, `CASEY_BOOT_RECEIPT_PATH`, and
`CASEY_AUTO_BOOT_MODE` startup descriptions are historical. The current CLI
does not require those receipts to run an explicitly supplied command.
`src/sitecustomize.py` has `_should_boot()` return `False`; it does not install
startup interception. See `OVERHAUL_NOTES.md` for the preserved history.

See:

- [`docs/CASEY_AUTO_BOOT.md`](docs/CASEY_AUTO_BOOT.md)
- [`docs/APEX_CONNECTOR_BRIDGE.md`](docs/APEX_CONNECTOR_BRIDGE.md)
- [`config/continuous_control_plane.json`](config/continuous_control_plane.json)
- [`config/casey_auto_boot_manifest.json`](config/casey_auto_boot_manifest.json)
- [`config/notion_continuity_policy.json`](config/notion_continuity_policy.json)

## Native proof

Repository CI exercises startup, Operator fidelity, mission-outcome fidelity, registry, and audit-hardening surfaces on the exact source head for pull requests and pushes. A successful workflow is evidence only for the exact Git head it executed.

Core proof commands include:

```bash
python -m pytest -q tests/test_notion_continuity_gate.py
python -m pytest -q tests/test_scan_repos.py
python -m pytest -q tests/test_apex_session_gateway.py
```

CI also runs static/style/security checks where configured.

## Local smoke test

```bash
python src/control_plane.py --exec python -c 'print("executed")'
```

This smoke test performs a local process action. The context gateway integration
tests exercise current source reads, requested artifact changes, and durable
context writes/readback; neither test establishes deployment by itself.

## Federation and architecture references

- Project-direction authority: **Operator intent**
- Tool catalog: `src/tool_catalog.py` (whole inventory visible; per-turn loading by the agent)
- AKOS relationship: architecture/federation reference and dependency, not superior project authority
- Adoption metadata: `AKOS_ADOPTION.yaml`
- Runtime design: `docs/UNIFIED_CASEBRAIN.md`
- Default external-action policy: **deny unless authorized**

## Fleet operations boundary

External action remains receipt-bound and authorization-bound. Tool availability does not authorize filing, sending, deleting, publishing, deploying, or other external mutation by itself.

## For Recruiters & Hiring Managers

This repository implements the **APEX Control Plane**, a resilient orchestrator for routing, state handling, inter-agent coordination, continuity, proof-bound execution, and failure-aware automation. It demonstrates:

- centralized RPC routing and service discovery;
- relational/transactional state patterns;
- cluster state and worker-health management;
- gateway control;
- immutable receipts and provenance;
- route-scoped failure recovery;
- per-turn context read/action/write with preserved continuation;
- execution-state integrity;
- mission-outcome fidelity;
- adversarial verification and regression repair.

## For Engineers & Technical Reviewers

### Core Components

| Component | Purpose |
|---|---|
| `src/control_plane.py` | Explicit local command and queued-work execution |
| `src/apex_session_gateway.py` | Per-turn context read, applied action, context write and readback |
| `src/tool_catalog.py` | Whole skill/connector inventory, visible; per-turn selection and hot swap |
| `src/notion_continuity_gate.py` | Continuity and existing-work topology proof |
| `src/control_plane_runtime.py` | Preserved runtime |
| `migrations/` | Relational state migrations |
| `tests/` | Execution, continuity, proof, and regression tests |

## ML/AI & Programmatic Mesh Integration

- **MCP Tool:** `query_control_plane()` for status inspection where available
- **Mastermind Sidecar:** APEX mesh telemetry integration
- **SHA-256 Integrity:** tracked via `.integrity/file_hashes.json`
- **APEX State Model:** evidence-bound promotion from observation through runtime verification

## Quick Start

```bash
python3 src/control_plane.py --exec python3 -c 'print("executed")'
python3 -m pytest -q tests/
```

