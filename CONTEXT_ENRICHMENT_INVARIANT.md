# Context Enrichment Invariant

## Controlling law

Context-first is an execution invariant and an enrichment transition. It is **not** a permission gate, promotion ladder, or sovereign authority.

For every Operator-directed turn, action, run, bundle, or agent transition:

1. Pull current source-bearing context on every turn before discretionary action selection. Reused context supplements this read; it never exempts a turn. Record an actual failed attempt or unavailable route honestly and continue recovery through available alternatives.
2. Apply recovered context when material; retrieval that does not causally affect cognition is incomplete enrichment.
3. Bind the recovery attempt, packet, source references, and recovery debt to the work lineage.
4. Continue coherent execution even when retrieval is partial or unavailable.
5. Record missing or degraded context as durable recovery debt with `mission_stop=false`.
6. Retry or route to alternate context sources without converting the context subsystem into authority over the mission.
7. Preserve exact Operator source, provider-native receipts, contradictions, supersession, and provenance.
8. Treat semantic-memory providers as retrieval/index projections. They do not confer truth authority.
9. Allow context to be recovered in flight and applied to the next discretionary transition without rewinding already verified gain.
10. Only actual route-local constraints—provider rejection, missing credentials, destructive-operation authority requirements, or comparable concrete boundaries—may stop the affected route.
11. Perform intelligent authorized action and write its resulting context on every turn to the existing owning continuation record. Preserve outcomes, corrections, changed state, source references, unresolved work, and the next executable action as applicable.
12. Verify the write through the owning store. An empty history result still requires a context read and result write; a receipt or checklist alone cannot stand in for either operation.
13. Proactively capture meaningful long-term facts and preferences with original-source attribution. Do not require a separate remember command or truncate meaning to satisfy a brevity quota.

## State model

```text
hydrated
degraded
recovery_pending
```

These are enrichment states, not authorization states.
The turn itself is never `not_applicable`; the recovered source may honestly
contain no relevant prior records. That is an observed read result, not a skip.

Forbidden reinterpretations include:

```text
context missing -> mission blocked
context packet -> permission granted
memory provider -> truth authority
context compiler -> Operator authority
recovery debt -> erase prior verified gain
```

## Estate propagation

The invariant must be inherited by:

- APEX runtime and boot
- Operator Administration and Agent Genomes
- continuity and cognition runtimes
- connector orchestration and Everything MCP runs
- action outboxes and execution-awareness surfaces
- memory and retrieval providers
- case, email, telecom, drafting, engineering, research, and other domain agents
- projections into Notion, Google Drive, OneDrive/SharePoint, and other Operator-facing knowledge surfaces

Projection copies are navigation and continuity aids. GitHub/Supabase provider-native contracts and source-bearing records remain authoritative according to their existing stewardship boundaries.

## Runtime receipt semantics

A successful context recovery emits `context_recovery`.

If work must continue before recovery completes, emit `context_recovery_debt` with at minimum:

```json
{
  "state": "recovery_pending",
  "mission_stop": false,
  "route_effect": "enrich_and_continue"
}
```

Either receipt records what happened during enrichment. Only `context_recovery`
claims an actual successful read. Neither receipt replaces the live operation
or the end-of-turn context write and readback.

## Execution formula

```text
OPERATOR MISSION
    ↓
CONTEXT ATTEMPT
    ├─ hydrated ─────→ apply → continue
    └─ partial/fail ─→ record debt → alternate retrieval → continue
                                      ↓
                                  VERIFY / READBACK
```

Context increases coherence. It does not own the mission.
