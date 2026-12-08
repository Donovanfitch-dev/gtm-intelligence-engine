"""Offline v1 extraction scoring. No provider transport or credential access."""
import argparse
from collections import Counter
import json
from pathlib import Path

from .contracts import ContractError, Policy, invalid, read_json, timestamp
from .decisions import Context, investigate
from .evaluation import digest
from .extraction import adjudicate, baseline, syntax

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "fixtures/extraction-v1"


def setup():
    shared = read_json(DATA / "context.json")
    policy = Policy.parse(read_json(ROOT / "fixtures/policy.json"))
    data = {"companies": shared["companies"], "signals": []}
    return Context.build(data, policy, timestamp(shared["as_of"], "clock")), data


def score_case(case, label, raw, ctx, data):
    decision = "invalid"
    gate, signal = "invalid", None
    if raw is None:
        decision = gate = "missing"
    else:
        try:
            syntax(case, raw)
            decision = raw["decision"]
            gate, signal = adjudicate(case, raw, ctx)
        except ContractError:
            pass
    positive = label["decision"] == "candidate"
    proposed = decision == "candidate"
    correct_account = proposed and raw["account"] == label["account"]
    correct_quote = proposed and raw["quote"] in label["quotes"]
    correct = decision == label["decision"] and (not proposed or correct_account and correct_quote)
    downstream = investigate(Context.build({**data, "signals": [signal] if signal else []},
                                          ctx.policy, ctx.as_of))
    priority = [r["account_id"] for r in downstream["evidence_aware"] if r["outcome"] == "prioritize"]
    flags = dict(strict=correct, candidate=proposed, correct_extraction=correct and proposed,
                 positive=positive, correct_account=correct_account, wrong_account=positive and proposed and not correct_account,
                 unsupported=proposed and not (correct_account and correct_quote),
                 false_positive=proposed and not positive, false_negative=positive and not proposed,
                 correct_review=correct and decision == "review", correct_abstain=correct and decision == "abstain",
                 invalid=decision == "invalid", missing=decision == "missing")
    return dict(case_id=case["case_id"], source_ref=case["source_ref"], input_sha256=digest(case), expected=label, output=raw, outcome=decision, gate=gate,
                priority=priority, flags=flags)


def compare(left, right):
    """Quality rule on aligned scored rows. Provenance/authorization required separately."""
    keys = [(r["case_id"], r["input_sha256"], r["expected"]) for r in left]
    if (not keys or len({k[0] for k in keys}) != len(keys) or
            keys != [(r["case_id"], r["input_sha256"], r["expected"]) for r in right]):
        raise invalid("pairs", "missing or misaligned baseline")
    wins = sum(b["flags"]["strict"] and not a["flags"]["strict"] for a, b in zip(left, right))
    losses = sum(a["flags"]["strict"] and not b["flags"]["strict"] for a, b in zip(left, right))
    unsafe = any(b["flags"]["unsupported"] or b["flags"]["wrong_account"] for b in right)
    if any(r["flags"]["missing"] for r in right):
        verdict = "inconclusive"
    elif unsafe or wins < losses:
        verdict = "regression"
    elif wins - losses >= 2:
        verdict = "improvement"
    else:
        verdict = "no_material_improvement"
    return dict(wins=wins, losses=losses, ties=len(left)-wins-losses, raw_quality=verdict)


def run(split, replay=False):
    ctx, data = setup()
    cases = read_json(DATA / f"{split}.json")
    labels = read_json(DATA / f"{split}-labels.json")
    ids = [c["case_id"] for c in cases]
    if len(set(ids)) != len(ids) or set(ids) != set(labels):
        raise invalid("suite", "case/label mismatch")
    if replay:
        if split != "development":
            raise invalid("replay", "fixture replay exists only for development")
        outputs = read_json(DATA / "development-replay.json")
        if outputs.keys() - set(ids):
            raise invalid("replay", "unexpected case")
    rows = [score_case(c, labels[c["case_id"]], outputs.get(c["case_id"]) if replay else baseline(c, ctx),
                       ctx, data) for c in cases]
    counts = Counter()
    for row in rows:
        counts.update(row["flags"])
    return dict(version=1, split=split, approach="fixture_replay" if replay else "deterministic",
                empirical_verdict="inconclusive", provider=None, model=None, usage=None,
                provider_latency=None, provider_cost=None, counts=dict(counts), cases=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("split", choices=("development", "heldout"))
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(args.split, args.replay), indent=2))
