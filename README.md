# GTM Intelligence Engine

An evidence-driven commercial intelligence system for deciding which account warrants investigation. It resolves company identities across fictional sources, qualifies accounts against an ideal customer profile (ICP), and validates buying signals before ranking an account. An approved investigation can create one note in a local SQLite CRM simulation.

Two accounts can be equally good customers on paper. In the equal-fit case, both score 2/2. Only Arc Fern Works has a current procurement request attributed to its own records. It ranks first. Remove that request and both accounts abstain, even though their fit scores stay the same.

**Verified on the fictional suite:** 10/10 labeled commercial cases matched expectations and 57 behavioral tests passed. The tests cover identity conflicts, unsupported evidence, approval binding, transaction rollback and replay after restart. [Evaluation evidence](docs/evaluation.md)

## Run the example

From the repository root, use Python 3.11 or newer with its standard library. These commands run offline.

~~~sh
python3 -B -m gtm_intelligence evaluate
python3 -B -m gtm_intelligence investigate --case equal_fit --json
python3 -B -m gtm_intelligence crm-demo
~~~

In the investigation output, follow `registry:arc` and `directory:arc-mirror` to the same account. The signal `buying-desk:arc-request` identifies its subject through the directory record and claims the account through the registry record. Both resolve to Arc Fern Works. The decision retains the source references, event and observation times, fit components and reason for priority.

## From evidence to an approved note

| Decision | Implementation |
| --- | --- |
| Which company is this? | A shared registry key links source records. Distinct keys preserve separate identities. Unresolved or conflicting identities go to review. |
| Is there evidence to investigate? | The validator checks structured output against the source records, including account attribution, freshness and the meaning of the buying signal. It reports the reason for an abstention or rejected signal. |
| What can the reviewer approve? | Approval binds the exact issued proposal and payload digest. Execution rechecks expiry, current evidence and destination before writing. |
| What happens on retry? | SQLite commits the note and scoped idempotency key together. Replaying the same still-valid approved proposal against the same database returns the original note, including after reopening the store. |

The CRM demo shows zero notes before approval, one creation, and the same note ID on replay. Run `python3 -B -m gtm_intelligence crm-demo --alter destination` to see the changed proposal rejected. [Architecture and trust boundaries](docs/architecture.md)

## Buying-signal extraction experiment

A separate evaluator compares a deterministic passage extractor with Haiku 5.5 on fictional procurement bulletins. The tested model configuration regressed on strict case accuracy. The account workflow continues to consume structured inputs. The experiment report includes the paired cases, measured usage, validation outcomes and an offline replay of the archived responses. [Method and results](docs/extraction.md#anthropic-held-out-results)

## Reproduce the checks

~~~sh
python3 -B -m tools.check_static
python3 -B -m unittest discover -s tests -v
python3 -B -m gtm_intelligence evaluate --json
~~~

The evaluation report includes the case labels, decisions, supporting evidence and a substantive hash that stays stable across run IDs. The CRM tests and demonstration use disposable local files.

## Provenance and license

This reference implementation uses original fictional companies, records and labels. The owner supplied the requirements and review boundaries. OpenAI Codex assisted with implementation, fixtures, tests and documentation. The code and fictional evaluation materials are available under the [MIT License](LICENSE).
