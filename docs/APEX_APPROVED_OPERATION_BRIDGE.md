# APEX Authorized Provider-Operation Bridge

## Current execution model

An authorized task continues through the real provider action, provider readback,
and durable continuation. A proposal, immutable plan, approval digest, or receipt
is an intermediate artifact; none completes the user's requested mutation.

The authenticated host performs provider operations through its available
connector transport. `session_connector_dispatch.py` supplies a concrete host
plan; it does not itself possess provider credentials. The host must execute
that plan and inspect the provider result while the current task authorization
covers the action. A bridge limitation does not disable a separately verified
direct connector route. See [Direct Connector Runtime](APEX_DIRECT_CONNECTOR_RUNTIME.md).

## Authorization carried forward

`src/authorization_compat.py` accepts either legacy exact-action approval or a
source-bound `authorization_envelope`. The latter uses
`src/source_bound_authorization.py` to establish that each proposed action is
within an authorized action, bounded plan, or action class. It then derives the
legacy action digest internally so existing idempotency and readback machinery
can continue to operate.

The derived digest is not a new permission request. The user does not need to
repeat approval at each pipeline stage or issue a magic word for an already
authorized operation. Routine, recoverable writes covered by the active mission
use active mission authority. Consequence-sensitive operations retain their
actual scoped authority requirements. Do not broaden the target, destructive
effect, or material strategy beyond the recovered authorization.

## Preserved technical guarantees

| Guarantee | Current behavior |
| --- | --- |
| Source-bound authority | Bind authorization to its original user source and check constituent-action membership. |
| Immutable action identity | Bind connector, operation, target, payload digest, consequence, evidence references, and idempotency key. |
| Transport separation | Resolve the real transport and its available capability; do not union permissions across transports. |
| Idempotency | Reconcile an existing operation identity before retrying an uncertain provider effect. |
| Provider readback | Match the terminal readback to the same provider operation and target before claiming completion. |
| Durable context | Persist the resulting state, source references, unresolved consequences, and next action in the owning record. |
| Credential privacy | Keep credentials and restricted payloads out of repository history and public diagnostic output. |

## Complete host sequence

1. Pull current context and recover the user's task and applicable authorization.
2. Resolve the current connector transport, target, payload, and source state.
3. Validate that the action is a constituent of the authorized task or plan.
4. Execute the concrete operation through the authenticated provider route.
5. Read the resulting provider object or state using its returned identity.
6. Reconcile success, failure, or uncertainty; repair or reroute as appropriate.
7. Write the outcome and exact continuation to the existing owning context
   record and read it back.

A provider rejection or unresolved effect applies to that route. Continue
independent authorized work and use available alternatives; do not turn a local
failure into a mission-wide read-only mode. Never report a plan or an accepted
receipt as if the provider action happened.

## Existing implementation owners

| Surface | Responsibility |
| --- | --- |
| `source_bound_authorization.py` | Original authorization and constituent-action scope. |
| `authorization_compat.py` | Adapt source-bound authorization to the legacy immutable action contract. |
| `approved_operation_bridge.py` | Validate legacy action shape and binding. |
| `connector_receipts.py` | Typed connector/action receipts and safe audit detail. |
| `session_connector_dispatch.py` | Produce the concrete authenticated-host operation plan. |
| `authenticated_session_bridge.py` | Bind observed execution and terminal readback. |
| `apex_session_gateway.py` | Every-turn live context read, host action, context write, and readback. |
| Authenticated task host | Invoke the real provider action and observe its result. |

Scheduled actions require applicable user authorization and an actual deployed
runner. This document neither invents a runner nor disables an authorized one.
Repository tests establish the behavior they execute; a deployed host and its
provider results are verified in their actual owning systems.
