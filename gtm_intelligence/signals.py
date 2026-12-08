"""Validate a fixture observation against identity and buying policy."""

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from .contracts import Inputs, Policy, Signal, timestamp
from .identity import Resolution


@dataclass(frozen=True)
class Finding:
    ref: str
    code: str
    claimed_account_id: str | None
    subject_account_id: str | None


def assess(signal: Signal, resolved: Resolution, policy: Policy, as_of: datetime) -> Finding:
    subject = resolved.by_record.get(signal.subject)
    claimed = resolved.by_record.get(signal.claimed_account)
    observed = timestamp(signal.observed_at, signal.ref)
    event = timestamp(signal.event_at, signal.ref)

    if subject is None or claimed is None:
        code = "UNKNOWN_ACCOUNT_REFERENCE"
    elif any(resolved.accounts[item].status != "resolved" for item in (subject, claimed)):
        code = "UNRESOLVED_ACCOUNT"
    elif subject != claimed:
        code = "WRONG_ACCOUNT"
    elif observed > as_of or event > as_of:
        code = "FUTURE_SIGNAL"
    elif event > observed:
        code = "INVALID_SIGNAL_CHRONOLOGY"
    elif as_of - event > timedelta(days=policy.freshness_days):
        code = "STALE_SIGNAL"
    elif signal.source not in policy.reliable_sources:
        code = "UNRELIABLE_SOURCE"
    elif (signal.type, signal.status, signal.category) != (
        "procurement_request", "open", "revenue_workflow",
    ):
        code = "UNSUPPORTED_BUYING_INFERENCE"
    else:
        code = "ACCEPTED"
    return Finding(signal.ref, code, claimed, subject)


def evidence_reference(signal: Signal) -> dict:
    return {
        "id": signal.ref,
        "source": signal.source,
        "source_id": signal.source_id,
        "observed_at": signal.observed_at,
        "event_at": signal.event_at,
    }


def ledger(inputs: Inputs, resolved: Resolution, policy: Policy, as_of: datetime) -> list[dict]:
    valid = [
        {**asdict(assess(signal, resolved, policy, as_of)), "record": asdict(signal)}
        for signal in inputs.signals.values()
    ]
    malformed = [
        {
            "ref": item.ref,
            "code": "MALFORMED_SIGNAL",
            "claimed_account_id": resolved.by_record.get(item.claimed_account),
            "subject_account_id": None,
            "error": item.error.record(),
        }
        for item in inputs.malformed_signals.values()
    ]
    return sorted([*valid, *malformed], key=lambda item: item["ref"])
