from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from gtm_intelligence.contracts import ContractError, Policy, read_json, timestamp
from gtm_intelligence.crm import DESTINATION, OPERATION, REVIEWER, FixtureCRM, proposal_digest
from gtm_intelligence.decisions import AWARE, BASELINE, Context, investigate
from gtm_intelligence.evaluation import Suite

ROOT = Path(__file__).resolve().parent.parent
ACCOUNT = "account:rf-101"
KEY = "one-investigation"
EXPIRY = "2026-05-02T00:00:00Z"
REVIEW_TIME = "2026-05-01T00:05:00Z"
NOW = "2026-05-01T00:10:00Z"


class FixtureCRMTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.policy = Policy.parse(read_json(ROOT / "fixtures/policy.json"))
        cls.suite = Suite.parse(read_json(ROOT / "fixtures/cases.json"))

    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.path = Path(folder) / "crm.sqlite3"
        self.crm = self.enterContext(FixtureCRM(self.path))
        self.data = self.suite.input_for("equal_fit")
        self.result = investigate(Context.build(self.data, self.policy, timestamp(self.suite.as_of, "test")))

    def issue(self, *, expiry=EXPIRY, account=ACCOUNT, decisions=None):
        return self.crm.propose(
            self.data, self.policy, self.result[AWARE] if decisions is None else decisions,
            account_id=account, idempotency_key=KEY, created_at=self.suite.as_of, expires_at=expiry,
        )

    def review(self, proposal, **overrides):
        review = {
            "approved_digest": proposal["proposal_sha256"],
            "outcome": "approved", "reviewer": REVIEWER, "decided_at": REVIEW_TIME,
        }
        return self.crm.review(proposal, **{**review, **overrides})

    def execute(self, proposal, *, data=None, policy=None, now=NOW):
        return self.crm.execute(
            proposal, self.data if data is None else data, self.policy if policy is None else policy, now=now,
        )

    def blocked(self, code, operation, *, count=0):
        with self.assertRaises(ContractError) as raised:
            operation()
        self.assertEqual(raised.exception.code, code)
        self.assertEqual(len(self.crm.notes()), count)

    def test_exact_approval_creates_one_note_with_proposal_and_evidence_binding(self):
        proposal = self.issue()
        self.assertEqual(proposal["proposal_sha256"], proposal_digest(proposal))
        self.assertEqual(proposal["destination"], DESTINATION)
        self.assertEqual(proposal["operation"], OPERATION)
        self.assertEqual(proposal["account_id"], ACCOUNT)
        self.assertEqual(proposal["payload"]["account_id"], ACCOUNT)
        self.assertEqual(proposal["payload"]["evidence"][0]["id"], "buying-desk:arc-request")
        approval = self.review(proposal)
        self.assertEqual(approval["approved_digest"], proposal["proposal_sha256"])
        result = self.execute(proposal)
        self.assertEqual(result, {"status": "CREATED", "note_id": 1})
        note, = self.crm.notes()
        self.assertEqual(note["proposal_id"], proposal["proposal_id"])
        self.assertEqual(note["proposal_digest"], proposal["proposal_sha256"])
        self.assertEqual(note["payload"], proposal["payload"])

    def test_rank_is_not_approval(self):
        proposal = self.issue()
        self.blocked("APPROVAL_REQUIRED", lambda: self.execute(proposal))

    def test_final_rejection_cannot_be_replaced_and_creates_no_note(self):
        proposal = self.issue()
        self.review(proposal, outcome="rejected")
        self.blocked("APPROVAL_REJECTED", lambda: self.execute(proposal))
        self.blocked("REVIEW_ALREADY_RECORDED", lambda: self.review(proposal))
        self.blocked("APPROVAL_REJECTED", lambda: self.execute(proposal))

    def test_wrong_reviewer_or_digest_cannot_record_approval(self):
        proposal = self.issue()
        self.blocked("UNAUTHORIZED_REVIEWER", lambda: self.review(proposal, reviewer="fixture-other"))
        self.blocked("APPROVAL_DIGEST_MISMATCH", lambda: self.review(proposal, approved_digest="0" * 64))
        self.blocked("APPROVAL_REQUIRED", lambda: self.execute(proposal))

    def test_expiration_and_approval_time_boundaries(self):
        proposal = self.issue()
        self.blocked("INVALID_REVIEW_TIME", lambda: self.review(proposal, decided_at=EXPIRY))
        self.blocked("INVALID_REVIEW_TIME", lambda: self.review(proposal, decided_at="2026-04-30T23:59:59Z"))
        self.review(proposal)
        self.blocked("INVALID_EXECUTION_TIME", lambda: self.execute(proposal, now=self.suite.as_of))
        self.blocked("PROPOSAL_EXPIRED", lambda: self.execute(proposal, now=EXPIRY))

    def test_altered_material_fields_fail_even_with_recomputed_digest(self):
        proposal = self.issue()
        self.review(proposal)
        variants = (
            {"payload": {**proposal["payload"], "rationale": "Modified text"}},
            {"payload": {**proposal["payload"], "evidence": []}},
            {"account_id": "account:rf-202"},
            {"destination": "other-fixture"},
            {"operation": "update_investigation_note"},
            {"idempotency_key": "another-intent"},
            {"expires_at": "2026-06-01T00:00:00Z"},
            {"policy_sha256": "0" * 64},
            {"input_sha256": "0" * 64},
        )
        for variant in variants:
            with self.subTest(variant=variant):
                changed = {**proposal, **variant}
                changed["proposal_sha256"] = proposal_digest(changed)
                self.blocked("PROPOSAL_CHANGED", lambda: self.execute(changed))
                self.blocked("PROPOSAL_CHANGED", lambda: self.review(changed))

    def test_other_proposals_review_does_not_authorize_an_exact_duplicate_payload(self):
        first = self.issue()
        self.review(first)
        second = self.issue()
        self.assertEqual(first["payload"], second["payload"])
        self.assertNotEqual(first["proposal_sha256"], second["proposal_sha256"])
        self.blocked("APPROVAL_REQUIRED", lambda: self.execute(second))

    def test_unprioritized_baseline_forged_and_unissued_recommendations_fail(self):
        self.blocked("RECOMMENDATION_NOT_PRIORITIZED", lambda: self.issue(account="account:rf-202"))
        self.blocked("OUTPUT_APPROACH", lambda: self.issue(decisions=self.result[BASELINE]))
        forged = deepcopy(self.result[AWARE])
        forged[0]["supporting_evidence"][0].update(id="buying-desk:missing", source_id="missing")
        self.blocked("EVIDENCE_NOT_FOUND", lambda: self.issue(decisions=forged))
        proposal = self.issue()
        invented = {**proposal, "proposal_id": "unissued", "account_id": "account:rf-202"}
        invented["proposal_sha256"] = proposal_digest(invented)
        self.blocked("PROPOSAL_NOT_FOUND", lambda: self.review(invented))
        self.blocked("PROPOSAL_NOT_FOUND", lambda: self.execute(invented))
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM proposals").fetchone()[0], 1)

    def test_withdrawn_stale_reassigned_or_changed_evidence_blocks_approved_effect(self):
        proposal = self.issue(expiry="2026-06-01T00:00:00Z")
        self.review(proposal)
        self.blocked("EVIDENCE_NOT_FOUND", lambda: self.execute(proposal, data=self.suite.input_for("material_removal")))
        self.blocked("STALE_SIGNAL", lambda: self.execute(proposal, now="2026-05-27T00:00:00Z"))
        wrong = deepcopy(self.data)
        wrong["signals"][0]["claimed_account"] = "registry:arc-field"
        self.blocked("WRONG_ACCOUNT", lambda: self.execute(proposal, data=wrong))
        both = deepcopy(wrong)
        both["signals"][0]["subject"] = "registry:arc-field"
        self.blocked("WRONG_ACCOUNT", lambda: self.execute(proposal, data=both))
        changed = deepcopy(self.data)
        changed["signals"][0]["observed_at"] = "2026-04-27T18:00:00Z"
        self.blocked("EVIDENCE_CHANGED", lambda: self.execute(proposal, data=changed))

    def test_input_or_policy_revision_change_requires_a_new_proposal(self):
        proposal = self.issue()
        self.review(proposal)
        elsewhere = deepcopy(self.data)
        elsewhere["companies"][2]["name"] = "Fictional alternate display name"
        self.blocked("INPUT_REVISION_CHANGED", lambda: self.execute(proposal, data=elsewhere))
        self.blocked("POLICY_REVISION_CHANGED", lambda: self.execute(proposal, policy=replace(self.policy, freshness_days=29)))

    def test_repeat_returns_the_original_note_and_revalidates_before_replay(self):
        proposal = self.issue()
        self.review(proposal)
        first = self.execute(proposal)
        self.assertEqual(self.execute(proposal), {"status": "REPLAYED", "note_id": first["note_id"]})
        self.assertEqual(len(self.crm.notes()), 1)
        self.blocked("PROPOSAL_EXPIRED", lambda: self.execute(proposal, now=EXPIRY), count=1)

    def test_replay_in_a_new_process_returns_the_original_note(self):
        proposal = self.issue()
        self.review(proposal)
        worker = """
import json, sys
from pathlib import Path
from gtm_intelligence.contracts import Policy, read_json
from gtm_intelligence.crm import FixtureCRM
from gtm_intelligence.evaluation import Suite
db, clock = sys.argv[1:]
suite = Suite.parse(read_json(Path("fixtures/cases.json")))
policy = Policy.parse(read_json(Path("fixtures/policy.json")))
with FixtureCRM(Path(db)) as store:
    result = store.execute(json.load(sys.stdin), suite.input_for("equal_fit"), policy, now=clock)
    print(json.dumps({"execution": result, "notes": store.notes()}))
"""
        results = []
        for _ in range(2):
            completed = subprocess.run(
                [sys.executable, "-B", "-c", worker, str(self.path), NOW],
                cwd=ROOT, input=json.dumps(proposal), capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            results.append(json.loads(completed.stdout))
        first, restarted = results
        self.assertEqual(first["execution"], {"status": "CREATED", "note_id": 1})
        self.assertEqual(restarted["execution"], {"status": "REPLAYED", "note_id": 1})
        self.assertEqual(first["notes"], restarted["notes"])
        self.assertEqual(len(restarted["notes"]), 1)

    def test_same_scope_for_different_exact_approved_content_conflicts(self):
        first = self.issue()
        self.review(first)
        self.execute(first)
        second = self.issue(expiry="2026-05-03T00:00:00Z")
        self.review(second)
        self.assertEqual(first["idempotency_key"], second["idempotency_key"])
        self.blocked("IDEMPOTENCY_CONFLICT", lambda: self.execute(second), count=1)
        self.assertEqual(self.crm.notes()[0]["proposal_id"], first["proposal_id"])

    def test_failed_insert_rolls_back_note_and_key_then_allows_retry(self):
        proposal = self.issue()
        self.review(proposal)
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("""
                CREATE TRIGGER fail_note AFTER INSERT ON notes BEGIN
                    SELECT RAISE(ABORT, 'fixture transaction failure');
                END
            """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "fixture transaction failure"):
            self.execute(proposal)
        with FixtureCRM(self.path) as reopened:
            self.assertEqual(reopened.notes(), [])
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("DROP TRIGGER fail_note")
        self.assertEqual(self.execute(proposal), {"status": "CREATED", "note_id": 1})
        self.assertEqual(self.execute(proposal), {"status": "REPLAYED", "note_id": 1})
        self.assertEqual(len(self.crm.notes()), 1)

    def test_two_concurrent_connections_create_one_note(self):
        proposal = self.issue()
        self.review(proposal)
        start = Barrier(2, timeout=10)

        def call_execute():
            with FixtureCRM(self.path) as store:
                start.wait()
                return store.execute(proposal, self.data, self.policy, now=NOW)

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(call_execute) for _ in range(2)]
            results = [attempt.result(timeout=15) for attempt in attempts]
        self.assertCountEqual(results, [
            {"status": "CREATED", "note_id": 1},
            {"status": "REPLAYED", "note_id": 1},
        ])
        self.assertEqual(len(self.crm.notes()), 1)
