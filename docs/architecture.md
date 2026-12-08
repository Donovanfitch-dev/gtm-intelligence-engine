# Architecture and contracts

The account workflow takes structured company and signal records through identity resolution, fit scoring and evidence validation. It emits versioned JSON with the source records behind each decision. A separate local SQLite adapter implements the approved investigation-note effect.

| Component | Responsibility |
| --- | --- |
| [contracts.py](../gtm_intelligence/contracts.py) | Decode strict JSON, validate records and policy, normalize company fields, preserve source identifiers and observation timestamps, and isolate malformed signals. |
| [identity.py](../gtm_intelligence/identity.py) | Resolve asserted fixture registry keys, record candidate relationships and conflicts, and preserve a source-record crosswalk. Weak similarities only inform human review. |
| [signals.py](../gtm_intelligence/signals.py) | Check attribution, freshness, source eligibility, chronology, and semantic relevance. Emit a finding for every input signal. |
| [decisions.py](../gtm_intelligence/decisions.py) | Score ICP, generate the two decision sets, and check serialized schema and semantic invariants before returning decisions. |
| [evaluation.py](../gtm_intelligence/evaluation.py) and [cli.py](../gtm_intelligence/cli.py) | Pair approaches on the same inputs, compare with pinned expectations, and emit readable and structured reports. |

## Input

A standalone input object has `companies` and `signals` arrays. Source and record IDs are lowercase ASCII alphanumerics and hyphens. Their combination forms the source reference `source:source_id`. Timestamp strings require seconds and an explicit known offset. Calculations use UTC and reports preserve the original offset string. Unexpected fields, duplicate JSON keys, and duplicate company or signal references fail visibly. Invalid company rows reject the input because removing a row could change identity or fit. A malformed signal is quarantined with its recoverable reference or input index and error location. Duplicate signal references reject the input, including a valid record colliding with a quarantined one.

| Record | Required fields | Nullable or optional |
| --- | --- | --- |
| Company | `source`, `source_id`, `observed_at`, `name` | `registry_id`, `domain`, `kind` (`organization` or `subsidiary`), `parent_registry_id`, `sector`, `employees` |
| Signal | `source`, `source_id`, `subject`, `claimed_account`, `observed_at`, `event_at`, `type`, `status`, `category` | None |

`sector`, signal `type`, `status`, and `category` use ASCII tokens with underscores. `employees` is a positive integer. `subject` is the source record cited by the fictional observation. `claimed_account` is the source record it was assigned to. Both must resolve to the same account for the signal to support a decision. The [case fixtures](../fixtures/cases.json) include complete examples.

## Identity and fit

A registry key is the sole identity anchor in the fixture namespace. Company names use Unicode normalization and whitespace collapse. Registry keys, domains and categorical fields use normalized casing. Each normalized record retains its source, source identifier, original registry assertions, timestamp and an explicit list of missing fields. Known duplicates can share an asserted fixture registry key across sources. Incompatible entity kinds or parent assertions, future observations, or unconfirmed required parent links route an account group to review. Repeated claims for a conflicting registry group remain visible and unresolved.

A supported subsidiary relation requires a separate resolved organization with the asserted parent registry identifier. A missing registry identifier yields an unresolved source-scoped identity. Domain equality, family-name token containment and an asserted parent link can suggest candidates for review, without joining the records. Confirmed identities with distinct registry keys stay separate. Conflicting sector or employee counts remain visible and exclude the account from fit eligibility.

The default [policy](../fixtures/policy.json) awards one point for an allowed sector and one for an employee count in the inclusive range 100–500. Two points are required. Known out-of-policy values, missing values and conflicting values receive zero for their component with distinct reasons. The baseline prioritizes a unique top eligible account and abstains on a top tie. Human review takes precedence over scoring outcomes.

## Evidence and output validation

A current signal must have an event age at or below the configured window of 30 elapsed days, an observation at or before the evaluation time, and an event at or before its observation. The fictional source must be allowlisted. To support the buying inference, the facts must describe an open procurement request for the revenue-workflow category. Other observed events can be valid records while providing no buying support.

An evidence-aware priority needs resolved identity, eligible fit, and at least one accepted signal. Supported accounts are ranked by descending ICP score, with shared dense ranks for equal scores. Signal volume does not improve rank. Otherwise the engine abstains or requests human review. Signal rejections retain the first applicable reason under the order documented in [signals.py](../gtm_intelligence/signals.py). Signals with no identifiable target remain visible in the case ledger.

Each decision carries schema and policy versions, approach, account and identity status, outcome, nullable rank, fit components and reasons, supporting references with original timestamps, rejected references with reason codes, uncertainty and review status. The case ledger holds the underlying signal assertions, resolved subject and claimed account. The account ledger preserves record membership, missing identifiers, matching reasons, and candidate or confirmed relationships.

The decision validator first checks structural shape and types. It then checks every cited record's existence, attribution, freshness, chronology, semantics, and unchanged provenance against the inputs and explicit clock. It also checks account coverage, score, outcome, rank, support completeness, rejected evidence and review state. This validation does not call recommendation generation. Both paths share the same normalized data and policy predicates.

## Synthetic CRM note lifecycle

[crm.py](../gtm_intelligence/crm.py) implements one operation, `create_investigation_note`, for destination `fixture-crm`. [crm_demo.py](../gtm_intelligence/crm_demo.py) exercises it using the existing equal-fit case.

1. **Propose.** The account decision batch must pass the original evidence-aware semantic validator at the explicit creation time. The selected account must have a supported priority. The proposal stores a bounded account ID, fixed investigation rationale, cited signal references and their record digests. The immutable record also binds the proposal ID, schema version, resolved account, operation, logical destination, policy and input digests, creation, expiry, and idempotency key.
2. **Review.** A separate call records approval or rejection by the configured fictional reviewer. It binds the issued proposal ID and exact digest. The review clock must be at or after issuance and before expiry. One final review is stored per proposal. A different proposal requires its own review.
3. **Execute.** The submitted proposal must match the stored canonical record byte for byte after encoding. The store requires an approved review of its exact digest and an execution clock at or after approval and before expiry. The caller supplies the current fictional input and policy snapshot for every invocation. Execution rebuilds identity and validity at that clock, checks the cited records, and compares the regenerated validated note payload. Withdrawn, stale, reassigned, or changed evidence blocks the effect. The full input and policy pins are conservative. An unrelated input change also requires a new proposal and review.
4. **Replay.** The key identifies an effect within one database, scoped by logical destination and operation. The same still-valid approved proposal returns the original note ID. Another proposal using a consumed scope returns `IDEMPOTENCY_CONFLICT`. The application revalidates even on replay, so a later expired or invalid submission is blocked and leaves any committed note intact.

Canonical encoding uses sorted JSON object keys, ordered arrays, compact separators, ASCII escapes, finite numbers, and SHA-256 over the ASCII bytes. Proposal time fields are converted to UTC. Evidence retains its original source timestamp strings. The proposal digest excludes its own digest field. The digest binds content for this fixture protocol. It supplies no authentication or proof of human identity.

The SQLite store tracks the issued proposal, final review, and note separately. The note row also records the idempotency key and approved digest. A uniqueness constraint protects the scoped key and another protects the proposal ID. Execution uses `BEGIN IMMEDIATE` and one transaction for approval lookup, evidence revalidation, key lookup, and note insertion. Commit includes the note and key together. A database failure rolls back the attempted effect. After an uncertain outcome, retry the same still-valid proposal against the same store. A previous commit returns the original note. A rolled-back attempt may create it on retry. Separate SQLite connections were tested against the same local file.

The guarantee applies to one healthy database on a local filesystem under normal SQLite durability assumptions. The store and caller-supplied fixture inputs and clocks are trusted for the simulation. The configured reviewer label is a simulation of a decision boundary. Any actor able to change application code, write the database directly or substitute the authoritative fixture snapshot is outside that boundary. Use a disposable local database to reproduce the effect.

## Operating scope

- Registry keys, source trust and parent relationship assertions are premises of the fictional dataset. Real sources can be wrong or conflict in ways this single-namespace model cannot resolve. It does not do fuzzy merges, historical entity resolution or external identity checks.
- The buying predicate models one structured signal. It cannot verify an external event, corroborate sources, interpret unstructured text, or infer a sale. The report explains policy decisions on the supplied fixtures.
- JSON processing holds each input and its results in memory. Account workflow measurements cover small local cases.
- The main CLI consumes structured records. The separate [passage evaluator](extraction.md) compares a deterministic extractor and archived model outputs on fictional text. Its accepted evidence can change an isolated investigation priority. Only the synthetic CRM workflow can record a reviewed note in its local database.
