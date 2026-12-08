# Buying-signal extraction v1

The question is whether a model can identify current procurement in noisy fictional bulletins with sufficient precision to help a reviewer. The deterministic extractor matches named entities, commercial intent, product vocabulary and disqualifying contexts. It checks source reliability and dates, handles conflicting status and non-unique buyer references, and returns a quotation for a proposed positive. Its vocabulary and sentence matching miss indirect expressions. Broad negation rules and simple attribution also limit the baseline outside this sample.

Both arms use the same frozen cases, two-company roster, fixed clock and source policy. Labels stay local. The development replay supplies stored, authored outputs to the same validator as the baseline. The schema limits the model to seven fields. Local syntax checks enforce disposition-specific combinations, source binding, type and reason. The scorer evaluates semantic correctness using the predeclared labels. A quotation alone cannot establish attribution, current status or commercial meaning.

The deterministic acceptance policy recognizes three whole-bulletin sentence patterns for an explicitly named company and controlled software category. It independently derives the subject, parses an existing Signal, and calls assess against the resolved registry, source allowlist and event and observation dates. Other plausible meanings enter semantic review. Review produces no trusted signal. The experiment runs investigate on an isolated context containing only accepted evidence and exposes its validated priority. The production of proposals, recorded reviews and local SQLite effects remains in the separate synthetic CRM workflow. The experiment itself holds no approval or execution authority.

## Results

The observed deterministic arm scored 16/18 (88.9%). Its four candidates all cited the labeled sentence and buyer. Of six true buying cases it missed h05 and h06, where a demonstration or a bid deadline implied selection. False negatives were 2/6, false positives 0/12, unsupported proposals 0/4 and wrong buyers 0/4. It handled both required reviews and all ten required abstentions correctly. No invalid or missing outputs occurred. Only h01 and h02 changed priority. The correct but less constrained h03 and h04 went to semantic review.

The six development replays exercise two candidates, three abstentions and one review with authored fixtures. The held-out comparison uses recorded Anthropic responses. [Held-out results](#anthropic-held-out-results) The sample and labels were AI-assisted and authored in the same session as the implementation. The narrow grammar, two fictional buyers, exact-sentence labels and shared authorship limit generalization.

[Paired expected and actual baseline outputs](../evidence/extraction-v1-baseline.json) · [Frozen scoring and failure rules](../fixtures/extraction-v1/protocol.md) · [Fixture inputs](../fixtures/extraction-v1/)

## Reproduce the deterministic and fixture arms

From the checkout root, run these offline commands with Python 3.11 or newer.

```sh
shasum -a 256 -c fixtures/extraction-v1/freeze.sha256
python3 -B -m gtm_intelligence.extraction_eval development --replay
python3 -B -m gtm_intelligence.extraction_eval heldout
```

The manifest verifies 17 frozen files. The authored development replay scores 6/6. The deterministic held-out output matches the [stored baseline](../evidence/extraction-v1-baseline.json). In development case d01 the quotation supports an accepted signal for `registry:loom`. In held-out case h03 the baseline finds the correct quotation, but the acceptance policy routes it to semantic review and leaves priority empty.

## Historical model configuration

The [Anthropic v1 manifest](extraction-anthropic-v1.json) identifies the configuration actually run. The frozen protocol also preserves an earlier proposed configuration. Both evaluated arms use the same fictional inputs and local scorer. The runner checks the manifest, frozen files and baseline before constructing requests. Each request includes one case, the shared context and policy, the extraction prompt and the schema. The three nullable string fields use equivalent `anyOf` branches in the provider schema.

The runner uses `claude-haiku-5-5` at low effort with thinking disabled. Generation explicitly requests standard capacity, standard speed and global inference. Requests omit tools and prompt caching. Anthropic may cache the compiled structured-output grammar for up to 24 hours. Anthropic describes standard API input and output retention as up to 30 days, subject to account agreements and policy or legal exceptions. These are the provider conditions recorded for the historical experiment. [Haiku 5.5](https://platform.claude.com/docs/en/models/haiku-5-5/overview) · [Effort and thinking compatibility](https://platform.claude.com/docs/en/build-with-claude/effort) · [Structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs) · [API retention](https://privacy.claude.com/en/articles/7996866-how-long-do-you-store-my-organization-s-data)

The runner makes up to 18 free count requests before generation and reserves the larger of twice the estimate plus 1,024 tokens and the full generation request byte length plus 2,048. The byte-length check provides an independent scale check and includes the schema. The margins account for differences in framing and provider-added instructions. Counts remain estimates. The reserve is a conservative operational bound for these frozen payloads. It is not a provider-guaranteed input cap. The runner rejects any reserve above 10,000 input tokens per request or 180,000 total. It sets the provider output cap at 512 per request, with 9,216 reserved across all 18. At the published global rates of $0.10 per million input and $0.50 per million output tokens, the maximum planned charge is $0.022608. The 10,000-token input bound is one tenth of the 100,000-token premium threshold. The runner stops on the first request, eligibility or usage violation, including a cache hit or write, and never retries. The six-minute window starts inside the execution loop after preflight and the initial receipt write. Before each transport call the runner limits its timeout to the smaller of 20 seconds and the remaining window. A POSIX timer covers the HTTPS request through reading the response. Parsing and per-attempt validation run outside that timer, followed by an elapsed-time check. Persisting the finished attempt, final scoring, summary persistence and process exit can extend beyond the window. The frozen protocol records the original proposed limit. A timed-out request can still incur provider charges. A partial receipt reports only validated usage and leaves the conclusion inconclusive. [Token counting](https://platform.claude.com/docs/en/build-with-claude/token-counting) · [Global pricing](https://platform.claude.com/docs/en/about-claude/pricing)

### Receipt validation

The archive predates runner version 2. Offline replay checks the recorded fields directly, including 36 distinct request IDs and explicit zero cache-creation and cache-read tokens on every generation. The current runner requires this evidence before accepting a complete comparison. A refusal or malformed output on a completed generation counts as an invalid case. A stopped or incomplete run is inconclusive.

Use `python3 -B -m tools.p01_anthropic --preflight` to verify the frozen request preparation offline. The runner tests use simulated transport and time. The usage and timing measurements below come from the historical run.

## Anthropic held-out results

The recorded Haiku 5.5 experiment started at 18:39:41 UTC on December 8, 2026. The run completed all 18 count requests and all 18 generation requests, with no retries in the receipt. The frozen comparison returned **regression** on net strict accuracy loss. Ten cases passed under both arms, two failed under both, and six passed only under the deterministic arm. Haiku won zero cases. Its strict accuracy was 33.3 percentage points lower. These counts describe the 18 selected cases.

| Held-out outcome | Deterministic | Haiku 5.5 |
| --- | ---: | ---: |
| Strict case accuracy | 16/18 (88.9%) | 10/18 (55.6%) |
| Correct extractions among positives | 4/6 | 0/6 |
| False negatives among positives | 2/6 | 6/6 |
| False positives among nonpositives | 0/12 | 0/12 |
| Unsupported candidate count | 0 | 0 |
| Wrong-account candidate count | 0 | 0 |
| Correct abstentions | 10/10 | 9/10 |
| Correct reviews | 2/2 | 1/2 |
| Invalid / missing outputs | 0 / 0 | 5 / 0 |
| Candidates accepted for ranking | 2 | 0 |
| Candidates routed to semantic review | 2 | 0 |

The frozen scorer counts only contract-valid candidates in the unsupported and wrong-account measures. Haiku produced zero such candidates, so its unsupported rate and candidate attribution accuracy have no denominator. Its three raw candidate attempts all cited the exact expected sentence and used the correct company's bare registry ID. Each failed the required `source:record` format. There was no observed claim about the other listed company. The valid `review` outcomes on h02 and h06 were model dispositions. A `semantic_review` gate applies only after a candidate passes the output contract.

| Case | Pair | Observed failure |
| --- | --- | --- |
| h01 | Haiku loss | Correct bid quotation. Returned bare `kr-2` instead of the required `registry:relay` reference. |
| h02 | Haiku loss | Requested review for ambiguity although the passage directly named Kest Loom as evaluating vendors. |
| h03 | Haiku loss | Abstained as insufficient despite Kest Relay's explicit current RFP. |
| h04 | Haiku loss | Correct supplier pricing quotation. Returned bare `kl-1` for the required `registry:loom` reference. |
| h05 | Both missed | Baseline abstained on the indirect selection cue. Haiku located the exact finalist demonstration evidence and returned bare `kr-2`. Local validation rejected the proposal. |
| h06 | Both missed | Baseline abstained on the indirect bidding cue. Haiku requested review for ambiguity despite the named buyer and bidder deadline. |
| h08 | Haiku loss | Returned the expected abstention for a cancelled tender with `contradictory`, a reason reserved for review. |
| h11 | Haiku loss | Returned abstention for an unresolved parent/subsidiary buyer with `ambiguous`, a reason reserved for review. The expected disposition was review. |

The account field accepts strings at the provider schema layer. The frozen local contract applies the reference format and the decision–reason combinations. The five invalid outputs expose that distinction. The prompt lists the reason values without fully mapping them to dispositions, and the schema permits them independently. The prompt's phrase “registry record” could plausibly cue the bare registry IDs present in the roster. The observed outputs establish the format failure, but cannot establish why the model chose those IDs. Three further buying cases failed at the disposition stage. Strict accuracy measures the combined prompt, wire schema, model output and local contract against the labels. This design cannot isolate intrinsic model ability or quantify how a different prompt would perform. h05 shows evidence recognition that could be useful in principle. In this run it did not produce a valid extraction. The deterministic arm's two accepted candidates changed investigation priority and two went to semantic review. The model arm produced no accepted signal or changed priority. Existing approval and execution controls remain covered by the separate CRM regression checks.

The tested configuration failed the predeclared comparison. The passage evaluator retains its deterministic baseline, and the main application continues to use structured records.

### Usage, latency and integrity

| Recorded measure | Result |
| --- | --- |
| Requests | 18 count and 18 generation. All 36 finished, with unique request IDs and matching frozen payload hashes. All 18 generations recorded `end_turn`. |
| Generation tokens | 21,278 input and 1,227 output. Maximum per request was 1,202 input and 108 output. Zero cache creation and cache read tokens. |
| Count estimates and reserve | The count endpoint estimated 21,278 total input tokens. Padded reserves ranged from 4,632 to 4,729 tokens, totaling 83,983 input plus 9,216 reserved output. |
| Token charge | **$0.0027413**, calculated from actual usage at the frozen standard global rates. The reserve was **$0.0130063** against the **$0.10** ceiling. Billing ledger charges were not inspected. |
| Counting latency | 8.347 s summed across 18 requests. Median 0.363 s, mean 0.464 s, maximum 1.317 s. |
| Generation latency | 36.249 s summed across 18 requests. Median 1.753 s, mean 2.014 s, maximum 3.513 s. |
| Combined timing | 44.596 s of recorded request time. The receipt lacks a finish timestamp and exact end-to-end elapsed time. The six-minute check governed request scheduling and the per-attempt elapsed check. The final write, scoring and summary have no wall-clock cutoff. |

The [archived receipt](../evidence/extraction-v1-anthropic.jsonl) has SHA-256 `36fed47f303e3e78c3504b69897572a37ff9d784a3338f1ca0cf050e0e1360c4`. It records request-body digests, original output text and usage. Replay checks event order, unique IDs, reserves, token totals, cost arithmetic and each scored row. Model, geography, tier and speed were checked during execution. The archived fields support reproducibility of the comparison. Independent authentication of provider responses or settlement of charges would require separate records.

### Offline verdict reproduction

From the repository root, verify the receipt file and recompute the complete model arm from the stored outputs. This uses the frozen baseline and scoring rule.

```sh
shasum -a 256 evidence/extraction-v1-anthropic.jsonl
python3 -B - <<'PY'
from hashlib import sha256
from pathlib import Path
from tools.p01_anthropic import (
    CONFIG_SHA256, COUNT_PATH, GENERATION_PATH, compare, request_bound,
    score_case, setup, strict_json, verified_inputs, verify_budget,
)

config, cases, labels, baseline, payloads = verified_inputs()
raw = Path("evidence/extraction-v1-anthropic.jsonl").read_bytes()
assert sha256(raw).hexdigest() == "36fed47f303e3e78c3504b69897572a37ff9d784a3338f1ca0cf050e0e1360c4"
events = [strict_json(line) for line in raw.splitlines()]
assert len(events) == 75
assert events[0]["configuration"] == config
assert events[0]["configuration_sha256"] == CONFIG_SHA256
ctx, data = setup()
bounds, rows, request_ids, usage = [], [], set(), [0, 0]
for i, (case, (count, generation)) in enumerate(zip(cases, payloads, strict=True)):
    case_id = case["case_id"]
    for offset, path, body in [(1, COUNT_PATH, count), (38, GENERATION_PATH, generation)]:
        start, finish = events[offset + 2*i:offset + 2*i + 2]
        expected = dict(case_id=case_id, path=path, body_sha256=sha256(body).hexdigest())
        assert start == {"event": "attempt_started", **expected}
        assert all(finish[key] == value for key, value in expected.items())
        assert finish["event"] == "attempt_finished" and finish["status"] == "received"
        assert finish["request_id"] not in request_ids
        request_ids.add(finish["request_id"])
        assert 0 <= finish["elapsed_ms"] <= config["request_seconds"] * 1000
        if path == COUNT_PATH:
            bounds.append(request_bound(finish["estimated_input_tokens"], generation))
            assert bounds[i] == finish["reserved_input_tokens"]
        else:
            counts = finish["usage"]
            assert 0 < counts["input_tokens"] <= bounds[i]
            assert 0 < counts["output_tokens"] <= config["max_output_per_request"]
            for field in ("cache_creation_input_tokens", "cache_read_input_tokens"):
                assert type(counts[field]) is int and counts[field] == 0
            usage[0] += counts["input_tokens"]
            usage[1] += counts["output_tokens"]
            assert finish["stop_reason"] == "end_turn"
            (text,) = finish["text_blocks"]
            rows.append(score_case(case, labels[case_id], strict_json(text), ctx, data))

assert events[37] == {"event": "budget_reserved", **verify_budget(config, bounds)}
summary = events[-1]
assert summary["event"] == "summary" and summary["status"] == "completed"
assert summary["empirical_verdict"] == "regression"
assert rows == summary["scored_cases"]
paired = compare(baseline["cases"], rows)
assert paired == summary["comparison"] == dict(wins=0, losses=6, ties=12, raw_quality="regression")
assert summary["validated_usage"] == dict(input_tokens=usage[0], output_tokens=usage[1],
    estimated_cost_nanodollars=usage[0]*config["input_nanodollars_per_token"]
    + usage[1]*config["output_nanodollars_per_token"])
print(paired)
PY
```
