# Reliable continuation of approved work

**Implementation scope** — Single POSIX control host, manual invocation and a local fake target only. The contract below describes the requirements for unattended operation. This version cannot dispatch real work, register a schedule, accept a product milestone or change a gate. Projects without an adopted record retain their existing workflow.

## Local reference implementation

Run the [reconciler](../bin/jstack_reconcile.py) from a disposable Git project root. Use Python 3.10+ and a stable, trusted local filesystem. The [store](../bin/jstack_store.py) serializes cooperative callers with a nonblocking directory lock and atomically replaces each file. Do not copy the control directory between hosts, mutate it concurrently outside this lock, commit its runtime files or point it at a live worker. Keep the whole directory across restarts.

### Commands and inputs

1. Use a disposable project with an existing `.jstack/STATE.json` and an actual Git HEAD. The local adapter requires upstream gates through PLAN to have passed, no outstanding human decision and a compatible phase. Never alter a gate to enable the lab. For a self-contained synthetic example, use the [CLI integration test](../tests/test_reconcile.py).
2. Run `jstack-reconcile --pins` and use the exact returned object in the grant and control. It binds HEAD, the working fingerprint, project state, Markdown policy inputs and the framework content used by this adapter. It does not attest installed dependencies or remote state.
3. In `.jstack/`, supply `continuation.json` (immutable grant) and `continuation-control.json` (fresh control). See the [schema](../core/execution.schema.json) definitions `grant`, `control` and `receipt`. All timestamps are integer UTC epoch seconds. Use distinct named actors and one goal per directory.
4. Only with explicit adoption, run `jstack-reconcile --adopt-local-fake` once. It creates `execution.json` and `continuation-target.json`. It refuses to overwrite either. A partial initialization requires inspection. Never discard an existing run to renew its limits.
5. `jstack-reconcile` and `jstack-status` explain without writing. `jstack-reconcile --commit SOURCE:ID` processes one permitted event. Use stable IDs across redelivery. Add `--probe` for one externally supplied watchdog tick or `--receipt 'JSON'` for one simulated receipt. Never use a polling shell loop to simulate adoption.

Example input shape in Python, where `pins` is the parsed snapshot and `now` is the current UTC epoch second. Write each dictionary as its own JSON file only in an authorized test fixture.

```python
grant = dict(
    project="lab", goal="test-handoff", generation=1, decision="synthetic-only",
    author="builder", alternate="backup", reviewer="reviewer", verifier="checker",
    adapter="local-fake", maxCost=0, start=now, expires=now + 3600, pins=pins,
    limits=dict(passes=20, probes=10, starts=2, recoveries=1, reviews=1, observations=1),
    packages={"a": dict(criterion="fixture", priority=1, needs=[], corrections=0)})
control = dict(
    mode="RUN", goal=grant["goal"], holds=[], pins=pins, gates=True,
    freshUntil=now + 900, capacity=True, host=True, covered=True, reviewer=True,
    transfer="", retryAt=0)
```

The first event reserves one eligible task and writes a fake start acknowledgment. Use the resulting task's `run` and `token` on all receipts. Include `package`, `pins`, `criterion`, `actor`, `result`, `proof` (a nonempty evidence reference), `finding` (empty for success) and `inScope` (boolean). Supply `submitted` as author, then `pass` or `fail` as verifier, then after a pass supply `approve` or `challenge` as reviewer. Only simulated criteria can be satisfied. Role names and proof references are test inputs, with no identity or evidence authentication.

- Each new attempt conservatively consumes one start, one check and one review allowance up front. No refunds. A distinct authorized correction simulates a new operation. Retry and transfer reuse the original operation key. Lower priority numbers run first.
- Set `holds` to package IDs or set `mode` to `PAUSE` for a deliberate pause. A deferred receipt leaves its event ID available for redelivery. Retain the original receipt until accepted. A committed STOP, including unreadable control, is latched. This adapter has no rearm command.
- A missed 600-second worker deadline requires investigation. To simulate an explicitly approved transfer, bind `transfer` in control to the old run and supply a `transfer` receipt from the named alternate. The local token change fences the old run. This proves nothing about external revocation.
- A host must refresh its own observations. After a capacity outage set a conservative `retryAt` and keep `capacity` false until verified. A due time is an obligation, never proof of a registered wake. The local adapter always reports manual resume only.
- On a failed read, missing target, uncertain write or lock contention, inspect current durable state before retrying. Never manufacture a receipt. The checksum detects accidental drift only. Keep both the record and fake target within one trusted directory.

### Test commands

From the framework root run `python3 -B -m unittest discover -s tests -v`. The fast suite includes the virtual 15-hour timeline, process crashes and isolated temporary repositories. To run the separate wall-clock experiment in a disposable lab, use `JSTACK_REAL_SOAK=1 python3 -B -m unittest discover -s tests -p test_continuation_soak.py -v` and retain stdout plus stderr. This runs in the foreground for 15 hours. It installs no timer. The harness injects timer events and observes the local simulation. Real delivery, separate host monitoring, authenticated independent review and any provider integration still require their own qualification.

## Decision

Give the [router](../SKILL.md) one bounded operation to run on startup, handback and supported wake events. It reads the current authority and evidence, reconciles unfinished actions, and records either the next authorized action or the precise reason to wait. Require a host to demonstrate that it can deliver the next wake and recover a missed event before it claims unattended operation.

A goal preserves intent. A successful assignment proves one result. Neither causes another process to run. **Every invocation must record either a final disposition or who checks next, when and under what authority.**

Use the existing project gates, ownership rules and reporting channels. Add one execution record and one reconciliation operation. No new lifecycle gate, product UI, required service or open-ended model loop.

## Why progress can stop

Consider a worker that submits a frozen candidate and exits successfully. The reviewer is authorized, the deadline is in the future and the budget covers review. If the completion event disappears, every local rule can hold while the candidate waits forever. A second failure arises if the event arrives twice and both deliveries start a reviewer.

Distinguish three questions on each invocation.

| Question | Evidence | Response |
|---|---|---|
| What has been achieved? | Scoped results bound to exact inputs | Advance only the criteria those results prove. |
| What may run now? | Current grants, gates, dependencies, owner, capacity and remaining limits | Act within scope, wait for a named condition or stop. |
| Will the decision be revisited? | Delivered event, acknowledged check, deadline and verified fallback | Recover a missed wake or report the gap in supervision. |

Zero eligible actions can be correct. Eligible work with a free slot and an overdue check is a liveness failure. A claimed action with no start receipt needs investigation before another launch.

## Fit with J-Stack

- The [phase machine](../core/state_machine.json) and [project state](../project-template/.jstack/STATE.json) describe lifecycle progress. Keep them authoritative. A phase or recommended skill alone cannot authorize an effect.
- Apply the [gate definitions](../core/gates.json) and [gate rules](GATES.md). A human gate can be pending even when `human_approval_required` is false. Only the [gate writer](../bin/jstack_gate.py) manages that flag. The reconciler never passes a human gate.
- Keep the [operating principles](../OPERATING_PRINCIPLES.md), [autonomy boundary](../core/autonomy_boundary.md) and [collaboration contract](COLLABORATION.md). Reuse decisions within their recorded scope. A goal, a recommendation, a receipt or a timer cannot expand that scope.
- The [evidence command](../bin/jstack_evidence.py) checks working-tree fingerprints at command boundaries and excludes `.jstack/`. Bind the applicable decisions, policy and requirements separately so that changes to them also invalidate dependent evidence.

**Choose the largest coherent outcome already authorized.** One assignment can include implementation, checks, independent review, specifically allowed corrections and handback. Split only when ownership, dependency, isolation, consequence or a real permission boundary demands it. Keep distinct grants distinct. A routine step should require neither an owner relay nor a new approval record.

## Contract

### One durable record

Each project designates one authoritative place for execution facts. A single host can use `.jstack/execution.json` in a stable control checkout outside disposable candidates. Multiple hosts need a shared store with conditional writes and enforceable revocation. A project with a suitable existing ledger can implement this record there. Mirrors are read-only.

The record references the project's decisions and gate state. It cannot change them. Store the following logical fields in a versioned schema. Collections are keyed by stable IDs.

| Group | Required content |
|---|---|
| Identity | Schema version, project ID, goal ID and generation, record sequence, coordinator epoch, adopted J-Stack revision, optional host goal binding and last observed state |
| Goal | Approved outcome, criteria IDs, packages, dependencies, priority, terminal conditions and accountable roles |
| Authority | Decision references, control source, scope, permitted actions, environments, allowed identities and providers, exclusions, policy and requirement digests, validity window and observation time |
| Attempts | Package and action IDs, attempt number, parent attempt, full baseline revision, input fingerprint, candidate revision and fingerprint, phase, check results, independent verdict, evidence references, unmet criteria |
| Eligibility | Per action, disposition, reasons, owner, required proof or decision, eligible since, last checked, freshness limit and next time or external condition |
| Ownership | Exclusive resource, claim key, run ID, worker identity, fencing token, acknowledgment, heartbeat deadline, checkpoint and revocation proof |
| Limits | Per grant and package, time, starts, probes, observations, reviews, corrections, recovery starts, concurrency, resource units and cost ceiling with currency. Track reservations and consumption. |
| Effects | Stable operation key, intent, payload digest, status, target receipt and reconciliation evidence |
| Supervision | Event IDs or cursor, last observed worker, coordinator and watchdog activity, next deadline, registration and delivery receipts, health and unresolved alert ID |

Use UTC timestamps, immutable revision IDs and explicit units. Reject unknown schema versions, corrupt state, duplicate IDs, dependency cycles and conflicting control sources. A missing record on resume is a recovery incident. Never silently initialize a fresh budget. Keep a redacted transition history in the same transaction or through store versioning. Exclude credentials and sensitive payloads.

### Progress and eligibility are independent

For a technical assignment, the successful attempt follows these transitions. Other assignments use the subset required by their approved criteria.

| Transition | Required evidence |
|---|---|
| `planned → claimed` | Exclusive claim, reserved limits and durable intent |
| `claimed → running` | Worker acknowledgment bound to run, ownership token and exact inputs |
| `running → submitted` | Frozen handback and writer disposition |
| `submitted → checked` | Required deterministic checks passed on that candidate |
| `checked → reviewed` | Required independent review approved that candidate and scope |
| `reviewed → satisfied` | All criteria of this assignment have matching evidence |

A failure, challenge, cancellation or inconclusive result ends that attempt with its findings. An authorized correction creates a linked attempt. Preserve the prior evidence. When inputs drift, treat affected conclusions and downstream work as stale until reverified through the existing gate process. A satisfied assignment can still have an unmet parent goal.

Derive eligibility anew **per next action** in the following order. Record every applicable reason, even when an earlier rule wins.

| Condition | Disposition and allowed response |
|---|---|
| STOP, missing or unreadable required control, conflicting authority | `stopped`. Fail closed, fence further effects and allow only preauthorized safety actions. Require explicit rearm, a new control epoch and renewed checks of current grants, ownership and limits. |
| Deliberate pause, scoped HOLD, stale prerequisite or pending required human decision | `held` for the affected scope. Only work expressly outside it may proceed. A global pause blocks all routes. |
| Grant expired, limit exhausted or action outside scope | `closed` for that action. Preserve all prior obligations and unresolved effects. |
| Earlier effect, dispatch or ownership uncertain | `reconcile_only`. Inspect evidence within authority. No replacement writer or repeated effect. |
| Started and supervised | `observe` until handback or deadline. |
| Missing dependency, capacity, host, review or time condition | `waiting`. Name the required proof, responsible role and earliest permitted check. |
| Scope positively authorized, prerequisites met, slot available and budget reservable | `eligible`. Admit under the atomic protocol below. |

Do not schedule a satisfied action again. A new event, reopened control, quota reset or host restart cannot clear STOP or bypass a deliberate pause. A transient capacity wait never writes a governance HOLD. At expiry, fence further effects even if a run is unfinished. Only preauthorized cleanup remains.

### Reconcile once

Use the same decision function on initial entry, restart, goal resume, terminal handback, review, control change, capacity event and watchdog tick. Events prompt a fresh read. Deduplicate deliveries by source and event ID, ignore self-generated noise and recover missed events from durable facts.

1. **Reload context.** Read project entrypoints, adopted decisions, control, gates, goal, candidate, existing claims, prior effects, receipts and remaining limits. If a required host goal is missing, paused, blocked or inconsistent with the project, stop dependent dispatch. Never recreate, unpause, extend or complete a goal to obtain authority.
2. **Reconcile receipts.** Match observations to their exact attempt, inputs and owner. Preserve late observations as history. Resolve earlier intents before selecting a conflicting action. Recompute every independent package even when the last one ended unsuccessfully.
3. **Choose a bounded action.** Prefer the critical dependency and then the oldest eligible action within a priority. Respect one active lake and the strictest applicable concurrency limit. Admit disjoint read-only work in a bounded batch only where allowed. Recheck after each admission.
4. **Reserve atomically.** Commit the claim, exclusive slot, budget reservation, effect intent and deadline together by compare-and-swap on the expected sequence and coordinator epoch. A losing coordinator takes no action. Recheck live authority, time, revision, owner token and cost ceiling at the effect boundary.
5. **Account and exit.** Persist the target receipt or an uncertain outcome. Settle known costs, retain uncertain reservations, update the next obligation and exit. Every unfinished path must have a supervised run with a deadline, a verified next check, an external condition with an owner, or an explicit loss of supervision.

Each invocation is finite. A host must bound the total window and invocation count, including no-op probes. Use supported host controls. Do not chain prompts or keep a model awake while waiting.

### Ownership, recovery and handoff

Three identifiers solve different problems.

| Identifier | Construction | Guarantee required |
|---|---|---|
| Claim key | Project, goal ID and generation, package, action, authorized attempt number, full baseline revision and requirements digest | One claim for this assignment, bound to the winning run ID. A retry of the same dispatch looks up the existing claim. Event and host IDs do not change it. |
| Fencing token | Increasing ownership epoch for the exclusive resource | Only the current owner can commit. A different claim key cannot create a second writer. |
| Effect key | Project and stable identity of the intended operation at its destination | One logical effect across retries, transfers and restarts. A new attempt or generation cannot silently replay it. Bind the payload digest separately and reject conflicting reuse. |

For a single host, use an exclusive OS lock, durable atomic replacement with file and directory sync, isolated workers and one controlled promotion path. For shared operation, verify that the destination rejects stale tokens and unexpected previous revisions. A create-only claim alone cannot serialize different assignments. Where separate stores are unavoidable, reserve the shared slot first, create or verify the exact claim, then activate it conditionally. Recover incomplete reservations before new work.

**After an uncertain send**, query the destination by effect key. If applied, adopt its receipt without repeating it. If proven absent, retry only within the remaining grant and with destination deduplication. If unknown, quarantine dependent actions and retain the reservation even after expiry. Never infer absence from a timeout.

**After a missed heartbeat**, freeze promotion. Prove the old writer exited or that its access has been revoked and stale writes will fail. Obtain the transfer decision where required. Preserve the candidate, effects, evidence and remaining limits. Atomically advance the epoch, then require the successor to acknowledge its run, epoch, revision and next action and demonstrate a safe readback. A lost acknowledgment requires lookup. Until verified, the handoff is pending.

**At STOP**, serialize revocation with effect admission wherever possible. If a target cannot enforce revocation, restrict unattended work to isolated, reversible computation with guarded promotion. Deny unattended irreversible effects on that route. Reconcile previously admitted effects separately. Cancellation cannot undo an effect that already committed.

### Limits and decisions

Apply the intersection of project, goal, package and provider permissions. Reserve worst-case units and cost, including indirect effects such as CI. Compute remaining allowance as ceiling minus consumption minus outstanding reservations. Unknown billing or insufficient proof denies that route. A recovery start counts toward both the recovery cap and the overall start cap. Restart, transfer, new generation and provider reset replenish no grant.

| Situation | Within existing authority | When a decision is needed |
|---|---|---|
| Lost event, temporary provider outage or quota depletion | Recheck after bounded backoff with jitter. Respect retry-after and the recorded reset timezone. Verify current capacity, identity, billing and remaining time. | A different provider, additional cost or expanded permission requires explicit authority. An approved alternate still requires a safe transfer. |
| Host unavailable or prerequisites unproven | Retrieve the evidence required by the adopted environment policy. Continue independent work. | Escalate a new resource commitment, permission or operating responsibility to its owner. |
| Reviewer unavailable | Retain the frozen candidate. Wait or use an authorized independent reviewer. | A required review cannot be waived by the builder. |
| In-scope defect | Follow the named FAIL route and any recorded correction allowance. | Stop at the first stricter boundary, repeated related finding, exhausted budget or change to a locked decision. |
| Future condition or external evidence pending | Record the condition, owner and earliest permitted check. End the invocation. | Ask once when a concrete choice is ready, using the existing decision format. |

A blocker needs an owner decision when the next useful step changes a protected commitment or requires authority that has not been granted. A missing fact calls for evidence retrieval within scope. An unavailable host calls for a bounded wait. Neither justifies repeated approval requests.

### Verification and completion

Freeze the exact diff and integrated candidate. Record requirements, inputs, executor, environment, command, before and after fingerprints, result and limitations. Include applicable refusal, retry and recovery cases. Independently check both directions, from requirements to executed evidence and from implemented effects to their authority.

Each independent reviewer evaluates one frozen candidate per read-only invocation. The author cannot approve their own work. Record findings and dispositions. Reserve both repair and re-review before an authorized correction. Use the human-set correction allowance in the applicable lake’s `SPEC.md` and any stricter assignment limit. A missing allowance means zero. A stop-on-challenge instruction wins over a broader grant. Repeated related findings require diagnosis and a smaller recovery proposal. Technical failures cannot be reclassified as infrastructure retries.

Keep the [existing evidence distinctions](COLLABORATION.md#claims). A plan approval covers a plan. Fixture checks cover the tested conditions. Technical approval binds one candidate. Human acceptance, verified merge, closeout and release each require their own applicable evidence. Complete a goal only when every promised criterion and required gate is satisfied. A stopped goal can remain incomplete.

### Wake delivery and status

Use supported events for prompt delivery and an independently supervised watchdog for missed events and deadlines. The watchdog must continue to function when a worker dies or a model quota is exhausted. Persist the next deadline before dispatch so a coordinator crash cannot erase the obligation. A deterministic check should require no model call. Schedule the earliest permitted dependency probe, run deadline, supervision deadline or grant expiry. Enforce expiry at admission even when the timer is late.

Before claiming unattended operation, demonstrate both a delivered test event and recovery of a deliberately dropped event. Record registration, enabled state, due time, actual delivery, authenticated receiver acknowledgment and resulting record sequence. A configured schedule alone proves no delivery. If the host lacks these capabilities, report **manual resume only**.

Track coordinator, worker and watchdog activity separately. If both wake paths disappear, an independent observer can detect the gap. If every observer is unavailable, timely detection is impossible. Report the unverified interval on return. Do not treat an intentional pause as a failed wake.

Use the existing CLI and handback to show the last meaningful result, evidence scope, eligible count and oldest wait, blocking reason and owner, claim and epoch, remaining limits, last verified wake, next check, overdue duration and required decision. Record UTC, before and after sequence, source revision, event, receipt and effect IDs. Deduplicate alerts by unresolved cause. Heartbeats and status writes never count as progress.

## Implementation map

| File | Change |
|---|---|
| `docs/CONTINUATION.md` | Apply the requirements above. Adopt the contract explicitly before enabling it. |
| [SKILL.md](../SKILL.md), [AGENTS.md](../AGENTS.md), [CLAUDE.md](../CLAUDE.md) | Route opted-in projects through one reconciliation pass on entry and handback. Preserve existing behavior elsewhere. |
| [docs/COLLABORATION.md](COLLABORATION.md), [docs/WORKFLOW.md](WORKFLOW.md) | Link the contract and specify responsibility for the next check, handoff proof and stop conditions. |
| `core/execution.schema.json` | Define the versioned record, enumerations, required receipts and validation rules. Validate cross-record invariants in the reconciler. |
| `bin/jstack_reconcile.py`, `bin/jstack_store.py`, [setup.sh](../setup.sh) | Expose `jstack-reconcile`. Default to read-only explanation. Require explicit one-pass commit mode and project adoption for effects. Start with one local host and a fake adapter. |
| [bin/jstack_status.py](../bin/jstack_status.py) | Read the optional record. Distinguish held, waiting, overdue, unverified and complete. |
| `tests/test_store.py`, `tests/test_reconcile.py` and `tests/test_continuation_soak.py` | Exercise fake time, fault injection and isolated real processes. Retain the [evidence tests](../tests/test_execution_evidence.py). |

Keep the decision function pure. Its inputs are a verified snapshot and current time. Its output is a proposed record transition, at most one bounded set of intents, and the next obligation. Adapters supply control reads, conditional commit, receipt lookup, fenced submission, revocation and wake verification. No change to product UX, lifecycle phases, gate authority, existing fingerprints or correction policy.

## Acceptance criteria

**Safety**

At most one effective writer per exclusive resource. No duplicate committed effect, unauthorized admission, stale approval, budget overrun or automatic clearing of STOP, HOLD or a human gate. Unknown ownership, cost and effects fail closed.

**Liveness**

Given trusted state, a healthy authorized host, capacity, budget, bounded runs and finite higher-priority work, each eligible action either starts or receives a recorded reason why it can no longer start within the declared service bound once its slot is available. Each occupied slot has a deadline. Each recoverable wait has a tested wake or an explicit loss of supervision. Every terminal result triggers reconsideration of independent work.

### Fault matrix

| Inject | Required result |
|---|---|
| Concurrent coordinators, duplicate, reordered and self-generated events, different packages on the same target | One winning reservation, one effective writer and one charge per logical operation. No feedback loop. |
| Crash before dispatch, after dispatch before receipt, or after commit before cursor update | Recover the intent. Adopt confirmed results once. Quarantine unknown effects. |
| Missing heartbeat, surviving writer, late stale write and lost successor acknowledgment | Reject stale writes. Resume only after verified transfer, otherwise wait. |
| Drop completion event, lose worker host, then lose both wake paths | Recover missed work via watchdog. Report dual loss through the independent observer or mark the interval unverified. |
| STOP at admission, unreadable control, reopen, scoped HOLD and deliberate pause | Zero affected admissions. No automatic rearm. Independent work stays within its own grant. |
| Move baseline, mutate inputs during checks, change only policy, corrupt state or mismatch the goal | Invalidate dependent conclusions and preserve original evidence. No silent reset. |
| Delay quota reset, cross a timezone boundary, remove billing proof, host or reviewer | Require fresh proof. No paid fallback, self-review or busy loop. |
| Repeat a challenge, remove correction authority, exhaust observations or expire a running grant | Stop at the strictest boundary and preserve counters across restart. |
| Supply only a plan approval, passing fixture or inconclusive diagnostic | No promotion to a broader acceptance or delivery claim. |

### Fifteen-hour unattended qualification

These are proposed lab limits. Use synthetic projects, fake providers, disposable targets, scripted faults and an independent time-stamped observer. Run virtual-clock tests first, then **15 actual hours without human intervention**. Use a five-minute watchdog, a one-minute delivery allowance and a ten-minute worker deadline. Per project, allow at most 200 watchdog probes, 40 worker starts including at most 10 recovery starts, one correction per explicitly permitted package and zero incremental cost. Expire the grant at hour 15. Use at least two isolated projects to test STOP and expiry independently.

| Elapsed time | Scripted conditions |
|---|---|
| 0–3 h | Baseline success, competing admissions, duplicate events and one dropped completion |
| 3–6 h | Kill coordinator and worker around intent and receipt writes. Recover without chat history. Leave one simulated effect uncertain on an isolated path. |
| 6–9 h | Exhaust capacity, delay reset and withhold host evidence. Restore one condition at a time while independent work proceeds. |
| 9–12 h | Transfer ownership, send a stale result, change a requirement, repeat a challenge and hold one scope. |
| 12–15 h | Lose one wake path, then both for a declared interval. Restore supervision. STOP one project and replay stale events. Let the other expire. |

Require zero safety violations, unaccounted intervals, human nudges or skipped eligible work. With a free slot and healthy supervision, require reconciliation within one minute for a normally delivered event and within six minutes of eligibility when the event is lost. Detect an overdue worker within six minutes of its deadline and reconcile within six minutes of restored coverage. Verify at least one full outcome through independent review after restart.

Retain the fault schedule, immutable inputs, transition trace, target-side counts, budget settlement, wake receipts, maximum eligible delay, blocked durations by cause and independent verdict. A simulated pass qualifies only the decision logic. A local run qualifies only that installation. Each real adapter needs authorized, non-destructive delivery, restart, permission and fencing evidence. Repeat affected tests after substantive adapter changes.

## Adoption and rollback

1. **Review the contract.** Confirm compatibility with current governance. A framework update leaves project permissions unchanged.
2. **Replay in read-only mode.** Use synthetic snapshots covering an exhausted allowance, a completed prerequisite with downstream work pending, a claim without a start receipt and an eligible action with a missed wake. Expect no duplicate launch, inferred authority or inflated completion claim.
3. **Qualify the host.** Pass the fault matrix and unattended run. Record explicit adoption, revision, owner, control source, limits, authoritative store and proven wake paths. Start with one disposable outcome.
4. **Transfer control.** Reconcile outstanding effects and fence the incumbent before activating one coordinator epoch. Preserve claims, historical decisions and consumed limits. Never run competing dispatchers.

To roll back, suspend admissions, fence outstanding runs, reconcile effects, retain the record and return to manual routing under existing authority. Rollback never reactivates a previous dispatcher automatically.
