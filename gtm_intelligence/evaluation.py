"""Versioned labeled-case evaluation and deterministic reports."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from uuid import uuid4

from .contracts import ContractError, Policy, array, fields, invalid, source_reference, timestamp, word, TOKEN
from .decisions import APPROACHES, Context, investigate


def canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def digest(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode("ascii")).hexdigest()


@dataclass(frozen=True)
class Suite:
    version: str
    as_of: str
    cases: dict[str, dict]
    sha256: str

    @classmethod
    def parse(cls, document: object) -> Suite:
        root = fields(document, "suite", {"suite_version", "as_of", "cases"})
        if root["suite_version"] != "1.0":
            raise invalid("suite.suite_version", "unsupported version")
        timestamp(root["as_of"], "suite.as_of")
        cases = {}
        for index, entry in enumerate(array(root["cases"], "suite.cases")):
            loc = f"suite.cases[{index}]"
            case = fields(entry, loc, {"id", "expected"}, {"input", "derive"})
            key = word(case["id"], f"{loc}.id", TOKEN)
            if key in cases or ("input" in case) == ("derive" in case):
                raise invalid(loc, "expected unique id and exactly one input or derivation")
            label = case["expected"]
            if isinstance(label, dict) and "input_error" in label:
                fields(label, f"{loc}.expected", {"input_error"})
            else:
                fields(label, f"{loc}.expected", {"identity", "signals", *APPROACHES})
            cases[key] = case
        if not cases:
            raise invalid("suite.cases", "expected at least one case")
        return cls("1.0", root["as_of"], cases, digest(document))

    def input_for(self, case_id: str) -> dict:
        case = self.cases.get(case_id)
        if case is None:
            raise invalid("case", f"unknown case {case_id!r}")
        if "input" in case:
            return case["input"]

        rule = fields(case["derive"], f"{case_id}.derive", {"case_id", "remove_signal"})
        base_id = word(rule["case_id"], f"{case_id}.derive.case_id", TOKEN)
        removed = source_reference(rule["remove_signal"], f"{case_id}.derive.remove_signal")
        base = self.cases.get(base_id, {})
        if "input" not in base:
            raise invalid(f"{case_id}.derive", "derivation requires a concrete base case")
        data = fields(base["input"], f"{base_id}.input", {"companies", "signals"})
        original = array(data["signals"], f"{base_id}.signals")
        retained = [item for item in original if _raw_signal_ref(item) != removed]
        if len(original) - len(retained) != 1:
            raise invalid(f"{case_id}.derive", "expected exactly one signal removal")
        return {**data, "signals": retained}


def _raw_signal_ref(item: object) -> str | None:
    if isinstance(item, dict):
        return f'{item.get("source")}:{item.get("source_id")}'
    return None


def project(result: dict) -> dict:
    projected = {
        "identity": {
            item["id"]: [record["ref"] for record in item["records"]]
            for item in result["accounts"]
        },
        "signals": {row["ref"]: row["code"] for row in result["signals"]},
    }
    for approach in APPROACHES:
        projected[approach] = {
            row["account_id"]: [
                row["outcome"], row["rank"], row["reason"],
                [item["id"] for item in row["supporting_evidence"]],
            ]
            for row in result[approach]
        }
    return projected


def evaluate(suite: Suite, policy: Policy) -> dict:
    as_of = timestamp(suite.as_of, "suite.as_of")
    results = []
    for key, case in suite.cases.items():
        data = suite.input_for(key)
        expected = case["expected"]
        try:
            context = Context.build(data, policy, as_of)
        except ContractError as exc:
            observed = {"input_error": exc.code}
            detail = {"input_error": exc.record()}
        else:
            detail = investigate(context)
            observed = project(detail)
        fields_to_check = sorted(set(expected) | set(observed))
        failures = [
            f"{field.upper()}_EXPECTATION_MISMATCH"
            for field in fields_to_check if expected.get(field) != observed.get(field)
        ]
        results.append({
            "case_id": key,
            "input_sha256": digest(data),
            "pass": not failures,
            "failure_classifications": failures,
            "expected": expected,
            "actual": observed,
            "details": detail,
        })

    configuration = asdict(policy)
    substantive = {
        "report_version": "1.0",
        "suite_version": suite.version,
        "suite_sha256": suite.sha256,
        "as_of": suite.as_of,
        "policy": configuration,
        "policy_sha256": digest(configuration),
        "passed": sum(item["pass"] for item in results),
        "total": len(results),
        "cases": results,
    }
    return envelope(substantive)


def envelope(substantive: dict) -> dict:
    return {
        "run_id": str(uuid4()),
        "substantive_sha256": digest(substantive),
        "substantive": substantive,
    }
