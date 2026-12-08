# Evaluation evidence

The ten case labels, input records, policy and evaluation time were set before running the implementation. The suite evaluates both approaches at 2026-05-01 00:00 UTC with policy 1.0. The material-removal case derives its input from the equal-fit case by removing exactly one signal. Each case checks source-record membership, signal dispositions, and per-account outcome, rank, reason and support for both approaches. The malformed company case checks an explicit input error instead.

Run `python3 -B -m gtm_intelligence evaluate --json` for complete account records, findings and expected-versus-actual decisions. This run should reproduce the substantive hash below. The run UUID changes on each invocation. The compact [observed receipt](../evidence/evaluation.json) records actual case-level projections with input hashes. Labeled expectations are in [fixtures/cases.json](../fixtures/cases.json).

| Case | ICP baseline expected and observed | Evidence-aware expected and observed |
| --- | --- | --- |
| Equal fit | Both tie at 2 and abstain. | Arc Fern Works ranks first with the current request; Fieldworks abstains. |
| Subsidiary misattribution | Both tie and abstain. | Both abstain. The subsidiary signal assigned to the parent is `WRONG_ACCOUNT`. |
| Stale evidence | Both tie and abstain. | Both abstain. The signal is `STALE_SIGNAL`. |
| Material removal | Both tie and abstain, unchanged. | Both abstain after removal of the only supporting signal. |
| Ambiguous identity | Resolved accounts tie. Unanchored account requires review. | Resolved accounts abstain. Unanchored account requires review and its signal receives `UNRESOLVED_ACCOUNT`. |
| Unrelated evidence | Both tie and abstain. | Both abstain. The office opening receives `UNSUPPORTED_BUYING_INFERENCE`. |
| Unreliable evidence | Both tie and abstain. | Both abstain. The signal receives `UNRELIABLE_SOURCE`. |
| Malformed signal | Both tie and abstain. | Both abstain. The invalid timestamp receives `MALFORMED_SIGNAL`. |
| Malformed company | Input rejected with `INVALID_FIELD`. | Same rejection before scoring. |
| Conflicting identity | Parent has unique eligible top fit. Conflicting group requires review. | Parent abstains without evidence. Conflicting group requires review. |

The observed human-readable run was `706ce99c-0ef2-4233-a162-1e1b69632777`. The observed JSON run was `c44ee41f-6351-4730-989d-5aadba3a37c2`. Both runs had substantive SHA-256 `360436faaac71153669a7fded1e7141d0ad7a00baf6f7cf142afed5cb1ed1b07`. In the distinguishing case the accepted `buying-desk:arc-request` signal recorded an event at `2026-04-26T10:00:00Z` and observation at `2026-04-27T12:30:00-05:00`.

## Behavioral checks

Run the following commands from the checkout root with Python 3.11 or newer. The suite uses disposable local storage for SQLite and receipt-file tests.

```sh
python3 -B -m tools.check_static
python3 -B -m unittest discover -s tests -v
python3 -B -m gtm_intelligence crm-demo --json
```

All 57 behavioral tests passed. For account decisions, the tests reject nonexistent citations and evidence assigned to another account even when the output is structurally valid. Removing material evidence invalidates the earlier priority. With the freshness window reduced from 30 days to four, the equal-fit case retains both fit scores of 2, marks the procurement request `STALE_SIGNAL`, and returns two abstentions.

## Transactional replay

The synthetic CRM demo starts with zero notes. Exact approval creates note 1. Replaying the same proposal before and after reopening the database returns note 1. Changing the payload or executing after expiry rejects the proposal and leaves the count at one. The JSON report includes the proposal, approval, note and their digest bindings. Run and proposal IDs vary. [Recorded CRM demonstration](../evidence/synthetic-crm.json)

The file-backed tests exercise failures the successful demo alone would miss. An injected insertion failure rolls back both the note and its idempotency key, so a retry can commit once. Two concurrent connections produce one creation and one replay. A fresh Python process can reopen the same database and recover the original note. These checks cover one local SQLite store.

The separate [passage extraction study](extraction.md#anthropic-held-out-results) reports paired model and baseline outcomes on unstructured fictional bulletins.
