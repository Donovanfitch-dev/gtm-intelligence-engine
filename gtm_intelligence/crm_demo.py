"""Exercise the synthetic CRM boundary on the existing equal-fit fixture."""

from copy import deepcopy
from datetime import timedelta
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from .contracts import ContractError, Policy, timestamp
from .crm import FixtureCRM, REVIEWER, proposal_digest
from .decisions import AWARE, BASELINE, Context, investigate
from .evaluation import Suite, envelope


def _expect_block(store: FixtureCRM, proposal: dict, data: dict, policy: Policy, now: str, code: str) -> dict:
    try:
        store.execute(proposal, data, policy, now=now)
    except ContractError as exc:
        if exc.code == code:
            return {"status": "BLOCKED", **exc.record()}
        raise
    raise ContractError("DEMO_CONTROL_FAILED", "fixture CRM", f"expected {code}")


def demonstrate(suite: Suite, policy: Policy, alter: str) -> dict:
    data = suite.input_for("equal_fit")
    clock = timestamp(suite.as_of, "suite.as_of")
    result = investigate(Context.build(data, policy, clock))
    account = next((row["account_id"] for row in result[AWARE] if row["outcome"] == "prioritize"), None)
    if account is None:
        raise ContractError("DEMO_CONTROL_FAILED", "fixture CRM", "expected an evidence-backed priority")
    expiry = (clock + timedelta(hours=2)).isoformat()
    reviewed_at = (clock + timedelta(minutes=5)).isoformat()
    now = (clock + timedelta(minutes=10)).isoformat()

    try:
        with TemporaryDirectory(prefix="gtm-fixture-crm-") as folder:
            path = Path(folder) / "crm.sqlite3"
            with FixtureCRM(path) as store:
                proposal = store.propose(
                    data, policy, result[AWARE], account_id=account,
                    idempotency_key="equal-fit-investigation", created_at=suite.as_of, expires_at=expiry,
                )
                without = _expect_block(store, proposal, data, policy, now, "APPROVAL_REQUIRED")
                before = len(store.notes())
                review = store.review(
                    proposal, approved_digest=proposal["proposal_sha256"], outcome="approved",
                    reviewer=REVIEWER, decided_at=reviewed_at,
                )
                first = store.execute(proposal, data, policy, now=now)
                replay = store.execute(proposal, data, policy, now=now)
            with FixtureCRM(path) as reopened:
                recovered = reopened.execute(proposal, data, policy, now=now)
                changed = deepcopy(proposal)
                if alter == "destination":
                    changed["destination"] = "different-fixture"
                else:
                    changed["payload"]["rationale"] = "Changed after the simulated review."
                changed["proposal_sha256"] = proposal_digest(changed)
                rejection = _expect_block(reopened, changed, data, policy, now, "PROPOSAL_CHANGED")
                expired = _expect_block(reopened, proposal, data, policy, expiry, "PROPOSAL_EXPIRED")
                notes = reopened.notes()
    except (OSError, sqlite3.Error) as exc:
        raise ContractError("CRM_STORE_ERROR", "fixture CRM", "temporary store operation failed") from exc

    if before or len(notes) != 1 or not (
        first["status"] == "CREATED"
        and replay == recovered == {"status": "REPLAYED", "note_id": first["note_id"]}
        and notes[0]["proposal_digest"] == proposal["proposal_sha256"]
    ):
        raise ContractError("DEMO_RESULT_MISMATCH", "fixture CRM", "expected one matching committed note")
    return envelope({
        "case_id": "equal_fit",
        "as_of": suite.as_of,
        "baseline": result[BASELINE],
        "evidence_aware": result[AWARE],
        "proposal": proposal,
        "executed_as_of": _utc_string(now),
        "without_approval": without,
        "notes_before_approval": before,
        "review": review,
        "first_execution": first,
        "same_store_replay": replay,
        "reopened_store_replay": recovered,
        "altered_field": alter,
        "altered_proposal": rejection,
        "expired_proposal": expired,
        "notes": notes,
        "note_count": len(notes),
    })


def _utc_string(clock: str) -> str:
    return clock.replace("+00:00", "Z")


def display(report: dict) -> None:
    item = report["substantive"]
    proposal = item["proposal"]
    print(f"Run {report['run_id']} | {item['case_id']} | {item['as_of']}")
    for row in item["baseline"]:
        print(f"ICP-only: {row['account_id']} {row['outcome']} [{row['reason']}]")
    print(f"Evidence-aware: {proposal['account_id']} prioritized")
    for ref in proposal["payload"]["evidence"]:
        print(f"  Evidence {ref['id']} observed {ref['observed_at']} (event {ref['event_at']})")
    print(f"Proposal {proposal['proposal_id']} | {proposal['operation']} | {proposal['destination']}")
    print(f"Exact digest {proposal['proposal_sha256']} | expires {proposal['expires_at']}")
    print(f"Before review: {item['without_approval']['code']} | {item['notes_before_approval']} notes")
    print(f"Simulated review: {item['review']['outcome']} by {item['review']['reviewer']}")
    for label, key in (
        ("First execution", "first_execution"), ("Same-store replay", "same_store_replay"),
        ("Reopened-store replay", "reopened_store_replay"),
    ):
        event = item[key]
        print(f"{label}: {event['status']} | note {event['note_id']}")
    print(f"Altered {item['altered_field']}: {item['altered_proposal']['code']}")
    print(f"Expired proposal: {item['expired_proposal']['code']}")
    print(f"Final durable note count: {item['note_count']}")
