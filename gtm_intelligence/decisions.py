"""Deterministic prioritization and independent validation of decision records."""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime

from .contracts import ContractError, Inputs, Policy, SCHEMA_VERSION, array, fields, integer
from .contracts import source_reference, timestamp, word
from .identity import Account, Resolution, resolve
from .signals import assess, evidence_reference, ledger

BASELINE = "baseline"
AWARE = "evidence_aware"
APPROACHES = (BASELINE, AWARE)
OUTCOMES = {"prioritize", "abstain", "human_review"}
REASONS = {
    "IDENTITY_REVIEW_REQUIRED",
    "ICP_BELOW_THRESHOLD",
    "ICP_TIE",
    "ICP_NOT_TOP",
    "ICP_TOP_FIT",
    "NO_VALID_BUYING_EVIDENCE",
    "VALID_BUYING_EVIDENCE",
}


@dataclass(frozen=True)
class Context:
    inputs: Inputs
    resolved: Resolution
    policy: Policy
    as_of: datetime

    @classmethod
    def build(cls, data: dict, policy: Policy, as_of: datetime) -> Context:
        inputs = Inputs.parse(data)
        return cls(inputs, resolve(inputs.companies, as_of), policy, as_of)


def score(account: Account, policy: Policy) -> dict:
    sector = int(account.sector in policy.sectors)
    size = int(
        account.employees is not None
        and policy.min_employees <= account.employees <= policy.max_employees
    )
    return {
        "total": sector + size,
        "components": {"sector": sector, "employees": size},
        "reasons": {
            "sector": _fit_reason("sector", account.sector, sector, account.fit_conflicts),
            "employees": _fit_reason("employees", account.employees, size, account.fit_conflicts),
        },
        "eligible": sector + size >= policy.minimum_score and not account.fit_conflicts,
    }


def _fit_reason(key: str, value: object, points: int, conflicts: tuple[str, ...]) -> str:
    if key in conflicts:
        return "CONFLICTING_VALUES"
    if value is None:
        return "MISSING_VALUE"
    return "MATCH" if points else "OUTSIDE_POLICY"


def _uncertainty(account: Account, reason: str) -> list[str]:
    if reason == "IDENTITY_REVIEW_REQUIRED":
        return list(account.reasons)
    notes = {
        "ICP_BELOW_THRESHOLD": "FIT_FIELDS_CONFLICT" if account.fit_conflicts else "FIT_THRESHOLD_UNMET",
        "ICP_TIE": "FIT_CANNOT_DISTINGUISH",
        "ICP_TOP_FIT": "BUYING_EVIDENCE_NOT_USED",
        "NO_VALID_BUYING_EVIDENCE": "BUYING_EVIDENCE_MISSING",
        "VALID_BUYING_EVIDENCE": "FIXTURE_SOURCE_ASSERTION",
    }
    return [notes[reason]] if reason in notes else []


def _pick(
    account: Account,
    scorecard: dict,
    approach: str,
    fit_counts: Counter,
    supported_ranks: dict,
) -> tuple[str, int | None, str]:
    if account.status != "resolved":
        return "human_review", None, "IDENTITY_REVIEW_REQUIRED"
    if not scorecard["eligible"]:
        return "abstain", None, "ICP_BELOW_THRESHOLD"
    if approach == AWARE:
        if account.id in supported_ranks:
            return "prioritize", supported_ranks[account.id], "VALID_BUYING_EVIDENCE"
        return "abstain", None, "NO_VALID_BUYING_EVIDENCE"
    total = scorecard["total"]
    if total < max(fit_counts):
        return "abstain", None, "ICP_NOT_TOP"
    if fit_counts[total] > 1:
        return "abstain", None, "ICP_TIE"
    return "prioritize", 1, "ICP_TOP_FIT"


def generate(context: Context, findings: list[dict], approach: str) -> list[dict]:
    accounts = context.resolved.accounts
    scores = {key: score(account, context.policy) for key, account in accounts.items()}
    eligible_scores = {
        key: result["total"] for key, result in scores.items()
        if accounts[key].status == "resolved" and result["eligible"]
    }
    fit_counts = Counter(eligible_scores.values())
    accepted: dict[str, list[dict]] = {key: [] for key in accounts}
    rejected: dict[str, list[dict]] = {key: [] for key in accounts}
    if approach == AWARE:
        for finding in findings:
            key = finding["claimed_account_id"]
            if key is None:
                continue
            ref = finding["ref"]
            if finding["code"] == "ACCEPTED":
                accepted[key].append(evidence_reference(context.inputs.signals[ref]))
            else:
                rejected[key].append({"id": ref, "code": finding["code"]})

    distinct = sorted({total for key, total in eligible_scores.items() if accepted[key]}, reverse=True)
    ranks = {total: index for index, total in enumerate(distinct, 1)}
    supported_ranks = {key: ranks[total] for key, total in eligible_scores.items() if accepted[key]}
    decisions = []
    for key, account in accounts.items():
        outcome, rank, reason = _pick(account, scores[key], approach, fit_counts, supported_ranks)
        decisions.append({
            "schema_version": SCHEMA_VERSION,
            "policy_version": context.policy.policy_version,
            "approach": approach,
            "account_id": key,
            "identity_status": account.status,
            "outcome": outcome,
            "rank": rank,
            "score": scores[key],
            "reason": reason,
            "supporting_evidence": accepted[key] if outcome == "prioritize" else [],
            "rejected_evidence": rejected[key],
            "uncertainty": _uncertainty(account, reason),
            "review_required": outcome == "human_review",
        })
    return decisions


def validate_structure(decisions: object) -> None:
    """Validate serialized shape before consulting input evidence."""
    required = {
        "schema_version", "policy_version", "approach", "account_id", "identity_status",
        "outcome", "rank", "score", "reason", "supporting_evidence", "rejected_evidence",
        "uncertainty", "review_required",
    }
    try:
        for index, value in enumerate(array(decisions, "decisions")):
            loc = f"decisions[{index}]"
            row = fields(value, loc, required)
            for field, choices in (
                ("schema_version", {SCHEMA_VERSION}),
                ("policy_version", {"1.0"}),
                ("approach", set(APPROACHES)),
                ("identity_status", {"resolved", "human_review"}),
                ("outcome", OUTCOMES),
                ("reason", REASONS),
            ):
                if not isinstance(row[field], str) or row[field] not in choices:
                    raise ContractError("OUTPUT_SCHEMA", loc, f"invalid {field}")
            _nonempty(row["account_id"], loc)
            if row["rank"] is not None:
                integer(row["rank"], f"{loc}.rank", 1, 10**9)
            scorecard = fields(row["score"], f"{loc}.score", {"total", "components", "reasons", "eligible"})
            _boolean(scorecard["eligible"], loc)
            fields(scorecard["components"], loc, {"sector", "employees"})
            fields(scorecard["reasons"], loc, {"sector", "employees"})
            integer(scorecard["total"], f"{loc}.score.total", 0, 2)
            for field in ("sector", "employees"):
                integer(scorecard["components"][field], loc, 0, 1)
                _nonempty(scorecard["reasons"][field], loc)
            _boolean(row["review_required"], loc)
            for note in array(row["uncertainty"], loc):
                _nonempty(note, loc)
            for citation in array(row["supporting_evidence"], loc):
                ref = fields(citation, loc, {"id", "source", "source_id", "observed_at", "event_at"})
                source_reference(ref["id"], loc)
                word(ref["source"], loc)
                word(ref["source_id"], loc)
                timestamp(ref["observed_at"], loc)
                timestamp(ref["event_at"], loc)
            for rejection in array(row["rejected_evidence"], loc):
                item = fields(rejection, loc, {"id", "code"})
                _nonempty(item["id"], loc)
                _nonempty(item["code"], loc)
    except ContractError as exc:
        if exc.code == "OUTPUT_SCHEMA":
            raise
        raise ContractError("OUTPUT_SCHEMA", exc.location, exc.detail) from exc


def _nonempty(value: object, loc: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ContractError("OUTPUT_SCHEMA", loc, "expected nonblank string")


def _boolean(value: object, loc: str) -> None:
    if type(value) is not bool:
        raise ContractError("OUTPUT_SCHEMA", loc, "expected Boolean")


def validate_decisions(decisions: list[dict], context: Context, approach: str) -> None:
    """Check schema and decision invariants from source inputs without calling generate."""
    validate_structure(decisions)
    if approach not in APPROACHES:
        raise ContractError("OUTPUT_APPROACH", "decisions", "unknown approach")
    accounts = context.resolved.accounts
    ids = [row["account_id"] for row in decisions]
    if set(ids) != set(accounts) or len(ids) != len(accounts):
        raise ContractError("OUTPUT_ACCOUNT_COVERAGE", "decisions", "expected one row per account")

    scores = {key: score(account, context.policy) for key, account in accounts.items()}
    eligible = {
        key: scorecard["total"] for key, scorecard in scores.items()
        if accounts[key].status == "resolved" and scorecard["eligible"]
    }
    current = ledger(context.inputs, context.resolved, context.policy, context.as_of) if approach == AWARE else []
    supporting = {key: [] for key in accounts}
    rejections = {key: [] for key in accounts}
    by_ref = {item["ref"]: item for item in current}
    for item in current:
        target = item["claimed_account_id"]
        if target is not None:
            if item["code"] == "ACCEPTED":
                supporting[target].append(item["ref"])
            else:
                rejections[target].append({"id": item["ref"], "code": item["code"]})

    supported_totals = {total for key, total in eligible.items() if supporting[key]}
    top = max(eligible.values(), default=None)
    contenders = {key for key, total in eligible.items() if total == top}
    for row in decisions:
        key = row["account_id"]
        account = accounts[key]
        if row["approach"] != approach or row["policy_version"] != context.policy.policy_version:
            raise ContractError("OUTPUT_APPROACH", key, "approach or policy provenance mismatch")
        if row["identity_status"] != account.status or row["score"] != scores[key]:
            raise ContractError("OUTPUT_ACCOUNT_FACTS", key, "identity or score disagrees with inputs")
        citations = row["supporting_evidence"]
        if approach == BASELINE and citations:
            raise ContractError("BASELINE_CITES_EVIDENCE", key, "baseline must use ICP only")
        for citation in citations:
            ref = citation["id"]
            signal = context.inputs.signals.get(ref)
            if signal is None:
                code = "MALFORMED_SIGNAL" if ref in context.inputs.malformed_signals else "EVIDENCE_NOT_FOUND"
                raise ContractError(code, key, ref)
            finding = by_ref[ref]
            if finding["claimed_account_id"] != key or finding["subject_account_id"] != key:
                raise ContractError("WRONG_ACCOUNT", key, ref)
            if finding["code"] != "ACCEPTED":
                raise ContractError(finding["code"], key, ref)
            if citation != evidence_reference(signal):
                raise ContractError("EVIDENCE_PROVENANCE_MISMATCH", key, ref)

        rank = None
        expected_refs = []
        if account.status == "human_review":
            outcome, reason = "human_review", "IDENTITY_REVIEW_REQUIRED"
        elif key not in eligible:
            outcome, reason = "abstain", "ICP_BELOW_THRESHOLD"
        elif approach == BASELINE:
            if key not in contenders:
                outcome, reason = "abstain", "ICP_NOT_TOP"
            elif len(contenders) != 1:
                outcome, reason = "abstain", "ICP_TIE"
            else:
                outcome, reason, rank = "prioritize", "ICP_TOP_FIT", 1
        elif supporting[key]:
            outcome, reason = "prioritize", "VALID_BUYING_EVIDENCE"
            rank = 1 + sum(total > eligible[key] for total in supported_totals)
            expected_refs = supporting[key]
        else:
            outcome, reason = "abstain", "NO_VALID_BUYING_EVIDENCE"

        if [item["id"] for item in citations] != expected_refs:
            raise ContractError("OUTPUT_EVIDENCE_SET", key, "support differs from eligible evidence")
        if (row["outcome"], row["rank"], row["reason"]) != (outcome, rank, reason):
            raise ContractError("OUTPUT_DECISION_POLICY", key, "outcome, rank or reason is unsupported")
        if row["rejected_evidence"] != rejections[key]:
            raise ContractError("OUTPUT_REJECTIONS", key, "rejection ledger disagrees with inputs")
        if row["uncertainty"] != _uncertainty(account, reason) or row["review_required"] != (outcome == "human_review"):
            raise ContractError("OUTPUT_UNCERTAINTY", key, "incorrect uncertainty or review requirement")


def investigate(context: Context) -> dict:
    findings = ledger(context.inputs, context.resolved, context.policy, context.as_of)
    approaches = {}
    for approach in APPROACHES:
        decisions = generate(context, findings, approach)
        validate_decisions(decisions, context, approach)
        approaches[approach] = decisions
    accounts = []
    for item in context.resolved.accounts.values():
        record = asdict(item)
        record["records"] = [{"ref": company.ref, **asdict(company)} for company in item.records]
        accounts.append(record)
    return {"accounts": accounts, "signals": findings, **approaches}
