"""A local approval boundary for one fictional investigation-note effect."""

from dataclasses import asdict
from datetime import datetime
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from .contracts import ContractError, Policy, timestamp, word
from .decisions import AWARE, Context, investigate, validate_decisions
from .evaluation import canonical_json, digest
from .signals import assess, evidence_reference

OPERATION = "create_investigation_note"
DESTINATION = "fixture-crm"
REVIEWER = "fixture-revops-reviewer"
RATIONALE = "Investigate an account with eligible fit and validated buying evidence."

_SCHEMA = """
CREATE TABLE IF NOT EXISTS proposals (
    proposal_id TEXT PRIMARY KEY NOT NULL,
    proposal_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reviews (
    proposal_id TEXT PRIMARY KEY NOT NULL REFERENCES proposals(proposal_id),
    approved_digest TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('approved', 'rejected')),
    reviewer TEXT NOT NULL,
    decided_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notes (
    note_id INTEGER PRIMARY KEY,
    proposal_id TEXT NOT NULL UNIQUE REFERENCES reviews(proposal_id),
    proposal_digest TEXT NOT NULL,
    destination TEXT NOT NULL,
    operation TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    executed_at TEXT NOT NULL,
    UNIQUE (destination, operation, idempotency_key)
);
"""


def proposal_digest(proposal: dict) -> str:
    return digest({key: value for key, value in proposal.items() if key != "proposal_sha256"})


def _utc(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _error(code: str, detail: str) -> ContractError:
    return ContractError(code, "fixture CRM", detail)


def _payload(context: Context, decisions: list[dict], account_id: str) -> dict:
    for row in decisions:
        if row["account_id"] == account_id and row["outcome"] == "prioritize":
            return {
                "account_id": account_id,
                "rationale": RATIONALE,
                "evidence": [
                    {**ref, "record_sha256": digest(asdict(context.inputs.signals[ref["id"]]))}
                    for ref in row["supporting_evidence"]
                ],
            }
    raise _error("RECOMMENDATION_NOT_PRIORITIZED", "requires a supported evidence-aware priority")


def _revalidate(proposal: dict, data: dict, policy: Policy, now: datetime) -> None:
    if digest(asdict(policy)) != proposal["policy_sha256"]:
        raise _error("POLICY_REVISION_CHANGED", "current policy differs from the proposed policy")
    context = Context.build(data, policy, now)
    account = proposal["account_id"]
    for citation in proposal["payload"]["evidence"]:
        ref = citation["id"]
        signal = context.inputs.signals.get(ref)
        if signal is None:
            code = "MALFORMED_SIGNAL" if ref in context.inputs.malformed_signals else "EVIDENCE_NOT_FOUND"
            raise _error(code, ref)
        finding = assess(signal, context.resolved, policy, now)
        if finding.code != "ACCEPTED":
            raise _error(finding.code, ref)
        if finding.subject_account_id != account or finding.claimed_account_id != account:
            raise _error("WRONG_ACCOUNT", ref)
        current = {**evidence_reference(signal), "record_sha256": digest(asdict(signal))}
        if current != citation:
            raise _error("EVIDENCE_CHANGED", ref)
    if digest(data) != proposal["input_sha256"]:
        raise _error("INPUT_REVISION_CHANGED", "current input differs from the proposed input")
    decisions = investigate(context)[AWARE]
    if _payload(context, decisions, account) != proposal["payload"]:
        raise _error("RECOMMENDATION_CHANGED", "validated recommendation no longer yields this note")


class FixtureCRM:
    """Use a dedicated disposable SQLite file, or reopen that same file for replay."""

    def __init__(self, path: Path):
        self._db = sqlite3.connect(path, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        try:
            self._db.execute("PRAGMA foreign_keys = ON")
            self._db.execute("PRAGMA synchronous = FULL")
            self._db.executescript(_SCHEMA)
        except sqlite3.Error:
            self._db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._db.close()

    def propose(
        self, data: dict, policy: Policy, decisions: list[dict], *, account_id: str,
        idempotency_key: str, created_at: str, expires_at: str,
    ) -> dict:
        created = timestamp(created_at, "proposal.created_at")
        expires = timestamp(expires_at, "proposal.expires_at")
        if expires <= created:
            raise _error("INVALID_PROPOSAL_WINDOW", "expiry must be later than creation")
        word(idempotency_key, "proposal.idempotency_key")
        context = Context.build(data, policy, created)
        validate_decisions(decisions, context, AWARE)
        body = {
            "version": "1.0",
            "proposal_id": str(uuid4()),
            "account_id": account_id,
            "operation": OPERATION,
            "destination": DESTINATION,
            "payload": _payload(context, decisions, account_id),
            "input_sha256": digest(data),
            "policy_sha256": digest(asdict(policy)),
            "created_at": _utc(created),
            "expires_at": _utc(expires),
            "idempotency_key": idempotency_key,
        }
        proposal = {**body, "proposal_sha256": proposal_digest(body)}
        self._db.execute("INSERT INTO proposals VALUES (?, ?)", (body["proposal_id"], canonical_json(proposal)))
        return proposal

    def review(
        self, proposal: dict, *, approved_digest: str, outcome: str, reviewer: str, decided_at: str,
    ) -> dict:
        issued = self._issued(proposal)
        if reviewer != REVIEWER:
            raise _error("UNAUTHORIZED_REVIEWER", "use the fictional fixture reviewer")
        if outcome not in ("approved", "rejected"):
            raise _error("INVALID_REVIEW_OUTCOME", "expected approved or rejected")
        if approved_digest != issued["proposal_sha256"]:
            raise _error("APPROVAL_DIGEST_MISMATCH", "review must bind the exact issued proposal digest")
        decided = timestamp(decided_at, "review.decided_at")
        if not self._created(issued) <= decided < self._expires(issued):
            raise _error("INVALID_REVIEW_TIME", "decision must be inside the proposal lifetime")
        review = {
            "proposal_id": issued["proposal_id"],
            "approved_digest": approved_digest,
            "outcome": outcome,
            "reviewer": reviewer,
            "decided_at": _utc(decided),
        }
        inserted = self._db.execute(
            """INSERT INTO reviews (proposal_id, approved_digest, outcome, reviewer, decided_at)
            VALUES (:proposal_id, :approved_digest, :outcome, :reviewer, :decided_at)
            ON CONFLICT(proposal_id) DO NOTHING""", review,
        )
        if inserted.rowcount != 1:
            raise _error("REVIEW_ALREADY_RECORDED", "a stored review is final for this proposal")
        return review

    def execute(self, proposal: dict, data: dict, policy: Policy, *, now: str) -> dict:
        clock = timestamp(now, "execution.now")
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            issued = self._issued(proposal)
            self._authorize(issued, clock)
            _revalidate(issued, data, policy, clock)
            scope = (issued["destination"], issued["operation"], issued["idempotency_key"])
            existing = self._db.execute(
                """SELECT note_id, proposal_digest FROM notes
                WHERE destination = ? AND operation = ? AND idempotency_key = ?""", scope,
            ).fetchone()
            if existing is not None:
                if existing["proposal_digest"] != issued["proposal_sha256"]:
                    raise _error("IDEMPOTENCY_CONFLICT", "scope already consumed by a different proposal")
                return {"status": "REPLAYED", "note_id": existing["note_id"]}

            inserted = self._db.execute(
                """INSERT INTO notes (
                    proposal_id, proposal_digest, destination, operation, idempotency_key,
                    payload_json, executed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (issued["proposal_id"], issued["proposal_sha256"], *scope,
                 canonical_json(issued["payload"]), _utc(clock)),
            )
            return {"status": "CREATED", "note_id": inserted.lastrowid}

    def notes(self) -> list[dict]:
        notes = []
        for row in self._db.execute("SELECT * FROM notes ORDER BY note_id"):
            note = dict(row)
            note["payload"] = json.loads(note.pop("payload_json"))
            notes.append(note)
        return notes

    def _issued(self, proposal: dict) -> dict:
        if not isinstance(proposal, dict) or not isinstance(proposal.get("proposal_id"), str):
            raise _error("INVALID_PROPOSAL", "proposal requires a string proposal_id")
        stored = self._db.execute(
            "SELECT proposal_json FROM proposals WHERE proposal_id = ?", (proposal["proposal_id"],),
        ).fetchone()
        if stored is None:
            raise _error("PROPOSAL_NOT_FOUND", "proposal must be issued in this local store")
        try:
            exact = canonical_json(proposal) == stored["proposal_json"]
        except (ValueError, TypeError):
            exact = False
        if not exact or proposal_digest(proposal) != proposal.get("proposal_sha256"):
            raise _error("PROPOSAL_CHANGED", "proposal differs from the immutable issued record")
        issued = json.loads(stored["proposal_json"])
        if issued["destination"] != DESTINATION or issued["operation"] != OPERATION:
            raise _error("INVALID_EFFECT_SCOPE", "unexpected destination or operation")
        return issued

    def _authorize(self, proposal: dict, now: datetime) -> None:
        if now >= self._expires(proposal):
            raise _error("PROPOSAL_EXPIRED", "execution at or after expiration is blocked")
        row = self._db.execute(
            "SELECT * FROM reviews WHERE proposal_id = ?", (proposal["proposal_id"],),
        ).fetchone()
        if row is None:
            raise _error("APPROVAL_REQUIRED", "no simulated approval is recorded")
        if row["outcome"] != "approved":
            raise _error("APPROVAL_REJECTED", "the reviewer rejected the proposal")
        if row["reviewer"] != REVIEWER or row["approved_digest"] != proposal["proposal_sha256"]:
            raise _error("APPROVAL_DIGEST_MISMATCH", "stored review does not authorize this proposal")
        decided = timestamp(row["decided_at"], "review.decided_at")
        if not self._created(proposal) <= decided <= now:
            raise _error("INVALID_EXECUTION_TIME", "execution clock must be at or after valid approval")

    @staticmethod
    def _created(proposal: dict) -> datetime:
        return timestamp(proposal["created_at"], "proposal.created_at")

    @staticmethod
    def _expires(proposal: dict) -> datetime:
        return timestamp(proposal["expires_at"], "proposal.expires_at")
