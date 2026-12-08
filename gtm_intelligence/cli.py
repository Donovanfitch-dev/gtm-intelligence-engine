"""Local command-line interface for labeled evaluation and fixture investigation."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from .contracts import ContractError, Policy, invalid, read_json, timestamp
from .decisions import APPROACHES, Context, investigate
from .evaluation import Suite, digest, envelope, evaluate

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("evaluate", help="run the pre-labeled comparison")
    analyze = commands.add_parser("investigate", help="inspect a single fictional input without grading")
    for command in (demo, analyze):
        command.add_argument("--policy", type=Path, default=FIXTURES / "policy.json")
        command.add_argument("--json", action="store_true", help="emit structured JSON to stdout")
        command.add_argument("--suite", type=Path, default=FIXTURES / "cases.json")
    source = analyze.add_mutually_exclusive_group(required=True)
    source.add_argument("--case", help="case ID from the suite")
    source.add_argument("--input", type=Path, help="standalone companies and signals JSON")
    analyze.add_argument("--as-of", help="explicit evaluation timestamp, required for --input")
    crm = commands.add_parser("crm-demo", help="run the approval-gated synthetic CRM workflow")
    crm.add_argument("--json", action="store_true", help="emit structured JSON to stdout")
    crm.add_argument("--alter", choices=("payload", "destination"), default="payload",
                     help="select the after-approval mutation to test")
    crm.set_defaults(policy=FIXTURES / "policy.json", suite=FIXTURES / "cases.json")
    return parser


def _display_details(details: dict) -> None:
    if "input_error" in details:
        error = details["input_error"]
        print(f"  Input rejected [{error['code']}] at {error['location']}: {error['detail']}")
        return
    for approach in APPROACHES:
        print(f"  {approach}")
        for row in details[approach]:
            rank = f" rank={row['rank']}" if row["rank"] is not None else ""
            print(
                f"    {row['account_id']} {row['outcome']} fit={row['score']['total']}"
                f"{rank} [{row['reason']}]"
            )
            for item in row["supporting_evidence"]:
                print(f"      evidence {item['id']} observed {item['observed_at']} event {item['event_at']}")
    for signal in details["signals"]:
        print(f"  Signal {signal['ref']} [{signal['code']}]")


def _display(report: dict) -> None:
    item = report["substantive"]
    print(f"Run {report['run_id']} | evaluated at {item['as_of']}")
    print(f"Substantive SHA-256 {report['substantive_sha256']}")
    if "cases" not in item:
        _display_details(item["details"])
        return
    for case in item["cases"]:
        result = "PASS" if case["pass"] else ", ".join(case["failure_classifications"])
        print(f"{case['case_id']} [{result}]")
        _display_details(case["details"])
    print(f"{item['passed']}/{item['total']} labeled cases passed")


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        policy = Policy.parse(read_json(args.policy))
        if args.command == "crm-demo":
            from .crm_demo import demonstrate, display

            report = demonstrate(Suite.parse(read_json(args.suite)), policy, args.alter)
            if args.json:
                print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))
            else:
                display(report)
            return 0
        if args.command == "evaluate":
            report = evaluate(Suite.parse(read_json(args.suite)), policy)
        else:
            if args.input is not None:
                if args.as_of is None:
                    raise invalid("--as-of", "required with standalone input")
                data = read_json(args.input)
                clock = args.as_of
            else:
                suite = Suite.parse(read_json(args.suite))
                data = suite.input_for(args.case)
                clock = args.as_of or suite.as_of
            configuration = asdict(policy)
            context = Context.build(data, policy, timestamp(clock, "--as-of"))
            report = envelope({
                "report_version": "1.0",
                "case_id": args.case,
                "as_of": clock,
                "policy": configuration,
                "policy_sha256": digest(configuration),
                "input_sha256": digest(data),
                "details": investigate(context),
            })
    except ContractError as exc:
        print(json.dumps({"error": exc.record()}) if args.json else str(exc), file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))
    else:
        _display(report)
    substantive = report["substantive"]
    return int(args.command == "evaluate" and substantive["passed"] != substantive["total"])
