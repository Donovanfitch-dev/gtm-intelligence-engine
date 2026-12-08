from copy import deepcopy
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from gtm_intelligence.contracts import ContractError, Inputs, Policy, read_json, timestamp
from gtm_intelligence.decisions import AWARE, BASELINE, Context, investigate, validate_decisions, validate_structure
from gtm_intelligence.evaluation import Suite, evaluate

ROOT = Path(__file__).resolve().parent.parent


class EngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.document = read_json(ROOT / "fixtures/cases.json")
        cls.suite = Suite.parse(cls.document)
        cls.policy = Policy.parse(read_json(ROOT / "fixtures/policy.json"))
        cls.clock = timestamp(cls.suite.as_of, "suite.as_of")

    def context(self, case_id="equal_fit", *, data=None, policy=None):
        data = self.suite.input_for(case_id) if data is None else data
        return Context.build(data, policy or self.policy, self.clock)

    def result(self, case_id="equal_fit"):
        return investigate(self.context(case_id))

    @staticmethod
    def row(result, approach, account):
        return next(item for item in result[approach] if item["account_id"] == account)

    def assert_contract(self, code, function):
        with self.assertRaises(ContractError) as raised:
            function()
        self.assertEqual(raised.exception.code, code)

    def test_normalization_duplicate_nonmatch_and_provenance(self):
        context = self.context()
        normalized = context.inputs.companies["registry:arc"]
        self.assertEqual(normalized.name, "Arc Fern Works")
        self.assertEqual(normalized.name_key, "arc fern works")
        self.assertEqual(normalized.domain, "arc-fern.test")
        self.assertEqual(normalized.registry_id, "rf-101")
        self.assertEqual(normalized.source_registry_id, " RF-101 ")
        self.assertEqual(normalized.observed_at, "2026-04-25T14:00:00Z")
        by_record = context.resolved.by_record
        self.assertEqual(by_record["registry:arc"], by_record["directory:arc-mirror"])
        self.assertNotEqual(by_record["registry:arc"], by_record["registry:arc-field"])
        self.assertEqual(context.resolved.accounts["account:rf-101"].reasons, ("SHARED_REGISTRY_IDENTIFIER",))
        mirror = context.inputs.companies["directory:arc-mirror"]
        self.assertEqual(mirror.observed_at, "2026-04-26T09:15:00+02:00")

    def test_identical_name_and_domain_do_not_merge_distinct_registry_ids(self):
        data = deepcopy(self.suite.input_for("equal_fit"))
        data["companies"][2]["name"] = data["companies"][0]["name"]
        data["companies"][2]["domain"] = data["companies"][0]["domain"]
        resolution = self.context(data=data).resolved
        self.assertEqual(set(resolution.accounts), {"account:rf-101", "account:rf-202"})

    def test_parent_relationship_keeps_distinct_accounts_and_rejects_misattribution(self):
        result = self.result("subsidiary_misattribution")
        child = next(item for item in result["accounts"] if item["id"] == "account:rf-304")
        self.assertEqual(child["confirmed_parent_account_id"], "account:rf-303")
        self.assertEqual(result["signals"][0]["code"], "WRONG_ACCOUNT")
        parent = self.row(result, AWARE, "account:rf-303")
        self.assertEqual(parent["outcome"], "abstain")
        self.assertIsNone(parent["rank"])
        self.assertEqual(parent["rejected_evidence"], [{"id": "buying-desk:misroute", "code": "WRONG_ACCOUNT"}])

    def test_missing_identifier_routes_plausible_parent_and_subsidiary_to_review(self):
        ctx = self.context("ambiguous_identity")
        key = "unresolved:registry:fen-unanchored"
        account = ctx.resolved.accounts[key]
        self.assertEqual(account.candidate_account_ids, ("account:rf-303", "account:rf-304"))
        self.assertIn("registry_id", account.records[0].missing)
        self.assertIn("domain", account.records[0].missing)
        self.assertIsNone(account.confirmed_parent_account_id)
        result = investigate(ctx)
        for approach in (BASELINE, AWARE):
            row = self.row(result, approach, key)
            self.assertEqual(row["outcome"], "human_review")
            self.assertTrue(row["review_required"])
            self.assertIsNone(row["rank"])
        self.assertEqual(result["signals"][0]["code"], "UNRESOLVED_ACCOUNT")

    def test_conflicting_identity_is_shown_as_an_unconfirmed_group(self):
        account = self.context("conflicting_identity").resolved.accounts["account:rf-304"]
        self.assertEqual(account.status, "human_review")
        self.assertIn("CONFLICTING_IDENTITY_ASSERTIONS", account.reasons)
        self.assertEqual(len(account.records), 2)
        self.assertIsNone(account.confirmed_parent_account_id)

    def test_future_company_observation_blocks_identity_and_cannot_raise_priority(self):
        data = deepcopy(self.suite.input_for("equal_fit"))
        data["companies"][1]["observed_at"] = "2026-05-03T00:00:00Z"
        result = investigate(self.context(data=data))
        decision = self.row(result, AWARE, "account:rf-101")
        self.assertEqual(decision["outcome"], "human_review")
        self.assertIn("FUTURE_COMPANY_OBSERVATION", decision["uncertainty"])
        self.assertEqual(result["signals"][0]["code"], "UNRESOLVED_ACCOUNT")

    def test_equal_fit_baseline_tie_and_current_support_with_provenance(self):
        result = self.result()
        self.assertTrue(all(item["reason"] == "ICP_TIE" for item in result[BASELINE]))
        self.assertEqual([item["score"]["total"] for item in result[BASELINE]], [2, 2])
        first = self.row(result, AWARE, "account:rf-101")
        self.assertEqual(first["rank"], 1)
        self.assertEqual(first["outcome"], "prioritize")
        self.assertEqual(first["supporting_evidence"], [{
            "id": "buying-desk:arc-request",
            "source": "buying-desk",
            "source_id": "arc-request",
            "observed_at": "2026-04-27T12:30:00-05:00",
            "event_at": "2026-04-26T10:00:00Z",
        }])
        self.assertEqual(result["signals"][0]["record"]["subject"], "directory:arc-mirror")
        self.assertEqual(self.row(result, AWARE, "account:rf-202")["outcome"], "abstain")

    def test_removal_preserves_companies_and_eliminates_distinguishing_priority(self):
        original = self.suite.input_for("equal_fit")
        removed = self.suite.input_for("material_removal")
        self.assertEqual(original["companies"], removed["companies"])
        self.assertEqual(len(original["signals"]), 1)
        self.assertEqual(removed["signals"], [])
        before, after = self.result(), self.result("material_removal")
        self.assertEqual(before[BASELINE], after[BASELINE])
        self.assertTrue(all(row["outcome"] == "abstain" and row["rank"] is None for row in after[AWARE]))
        self.assert_contract(
            "EVIDENCE_NOT_FOUND",
            lambda: validate_decisions(before[AWARE], self.context("material_removal"), AWARE),
        )

    def test_negative_signals_never_create_rank(self):
        for case, code in (
            ("stale_evidence", "STALE_SIGNAL"),
            ("unrelated_evidence", "UNSUPPORTED_BUYING_INFERENCE"),
            ("unreliable_evidence", "UNRELIABLE_SOURCE"),
            ("malformed_signal", "MALFORMED_SIGNAL"),
        ):
            with self.subTest(case=case):
                result = self.result(case)
                self.assertEqual(result["signals"][0]["code"], code)
                self.assertTrue(all(row["rank"] is None for row in result[AWARE]))
                self.assertTrue(all(not row["supporting_evidence"] for row in result[AWARE]))

    def test_freshness_boundary_and_future_timestamps(self):
        for event, observed, wanted in (
            ("2026-04-01T01:00:00+01:00", "2026-04-27T12:30:00-05:00", "ACCEPTED"),
            ("2026-03-31T23:59:59Z", "2026-04-27T12:30:00-05:00", "STALE_SIGNAL"),
            ("2026-05-01T00:00:01Z", "2026-04-27T12:30:00-05:00", "FUTURE_SIGNAL"),
            ("2026-04-27T17:30:01Z", "2026-04-27T12:30:00-05:00", "INVALID_SIGNAL_CHRONOLOGY"),
            ("2026-04-27T17:30:00Z", "2026-05-01T00:00:01Z", "FUTURE_SIGNAL"),
        ):
            with self.subTest(event=event, observed=observed):
                data = deepcopy(self.suite.input_for("equal_fit"))
                data["signals"][0].update(event_at=event, observed_at=observed)
                findings = investigate(self.context(data=data))["signals"]
                self.assertEqual(findings[0]["code"], wanted)

    def test_unknown_reference_does_not_become_evidence(self):
        data = deepcopy(self.suite.input_for("equal_fit"))
        data["signals"][0]["subject"] = "registry:absent"
        result = investigate(self.context(data=data))
        self.assertEqual(result["signals"][0]["code"], "UNKNOWN_ACCOUNT_REFERENCE")
        self.assertTrue(all(row["outcome"] == "abstain" for row in result[AWARE]))

    def test_unrelated_accounts_cannot_create_an_identity_by_claim(self):
        data = deepcopy(self.suite.input_for("ambiguous_identity"))
        data["companies"][2]["name"] = "An entirely separate holding"
        data["companies"][2]["parent_registry_id"] = None
        resolution = self.context(data=data).resolved
        record = resolution.accounts["unresolved:registry:fen-unanchored"]
        self.assertEqual(record.candidate_account_ids, ())
        self.assertEqual(record.status, "human_review")

    def test_malformed_company_invalid_timestamp_and_duplicate_source_references(self):
        data = self.suite.input_for("malformed_company")
        self.assert_contract("INVALID_FIELD", lambda: Inputs.parse(data))
        data = deepcopy(self.suite.input_for("equal_fit"))
        data["companies"].append(deepcopy(data["companies"][0]))
        self.assert_contract("DUPLICATE_COMPANY_REFERENCE", lambda: Inputs.parse(data))
        data["companies"].pop()
        data["companies"][0]["observed_at"] = "2026-04-25T14:00:00+01:99"
        self.assert_contract("INVALID_FIELD", lambda: Inputs.parse(data))
        data["companies"][0]["observed_at"] = "2026-04-25T14:00:00Z"
        duplicate = deepcopy(data["signals"][0])
        duplicate["event_at"] = "yesterday"
        data["signals"].append(duplicate)
        self.assert_contract("DUPLICATE_SIGNAL_REFERENCE", lambda: Inputs.parse(data))

    def test_missing_reference_in_schema_valid_recommendation_fails(self):
        decisions = json.loads(json.dumps(self.result()[AWARE]))
        item = decisions[0]["supporting_evidence"][0]
        item.update(id="buying-desk:missing", source_id="missing")
        validate_structure(decisions)
        self.assert_contract("EVIDENCE_NOT_FOUND", lambda: validate_decisions(decisions, self.context(), AWARE))

    def test_existing_evidence_for_another_account_in_schema_valid_recommendation_fails(self):
        decisions = json.loads(json.dumps(self.result()[AWARE]))
        first, second = decisions
        second.update(
            outcome="prioritize",
            rank=1,
            reason="VALID_BUYING_EVIDENCE",
            supporting_evidence=deepcopy(first["supporting_evidence"]),
            uncertainty=["FIXTURE_SOURCE_ASSERTION"],
        )
        validate_structure(decisions)
        self.assert_contract("WRONG_ACCOUNT", lambda: validate_decisions(decisions, self.context(), AWARE))

    def test_schema_and_semantic_validation_detect_tampering(self):
        for change, code in (
            ({"rank": True}, "OUTPUT_SCHEMA"),
            ({"rank": 2}, "OUTPUT_DECISION_POLICY"),
            ({"supporting_evidence": []}, "OUTPUT_EVIDENCE_SET"),
            ({"uncertainty": []}, "OUTPUT_UNCERTAINTY"),
        ):
            with self.subTest(change=change):
                decisions = deepcopy(self.result()[AWARE])
                decisions[0].update(change)
                self.assert_contract(code, lambda: validate_decisions(decisions, self.context(), AWARE))
        decisions = deepcopy(self.result()[AWARE])
        decisions[0]["supporting_evidence"][0]["observed_at"] = "2026-04-27T17:30:00Z"
        self.assert_contract("EVIDENCE_PROVENANCE_MISMATCH", lambda: validate_decisions(decisions, self.context(), AWARE))
        decisions = self.result()[AWARE]
        for case, code in (
            ("stale_evidence", "STALE_SIGNAL"),
            ("unrelated_evidence", "UNSUPPORTED_BUYING_INFERENCE"),
            ("malformed_signal", "MALFORMED_SIGNAL"),
        ):
            with self.subTest(case=case):
                self.assert_contract(code, lambda: validate_decisions(decisions, self.context(case), AWARE))

    def test_review_and_rejection_cannot_be_omitted(self):
        decisions = deepcopy(self.result("subsidiary_misattribution")[AWARE])
        decisions[0]["rejected_evidence"] = []
        self.assert_contract(
            "OUTPUT_REJECTIONS",
            lambda: validate_decisions(decisions, self.context("subsidiary_misattribution"), AWARE),
        )
        decisions = self.result("ambiguous_identity")[AWARE][:-1]
        self.assert_contract(
            "OUTPUT_ACCOUNT_COVERAGE",
            lambda: validate_decisions(decisions, self.context("ambiguous_identity"), AWARE),
        )

    def test_rank_uses_fit_with_shared_ranks_and_no_signal_volume_bonus(self):
        data = deepcopy(self.suite.input_for("equal_fit"))
        data["companies"][2]["sector"] = "other"
        second_signal = {**data["signals"][0], "source_id": "second",
                         "subject": "registry:arc-field", "claimed_account": "registry:arc-field"}
        data["signals"].extend([second_signal, {**second_signal, "source_id": "third"}])
        policy = replace(self.policy, minimum_score=1)
        result = investigate(self.context(data=data, policy=policy))
        self.assertEqual([(item["score"]["total"], item["rank"]) for item in result[AWARE]], [(2, 1), (1, 2)])
        data["companies"][2]["sector"] = "industrial_services"
        result = investigate(self.context(data=data, policy=policy))
        self.assertEqual([item["rank"] for item in result[AWARE]], [1, 1])

    def test_evaluation_is_deterministic_apart_from_run_identity(self):
        first = evaluate(self.suite, self.policy)
        second = evaluate(self.suite, self.policy)
        self.assertEqual(first["substantive"]["passed"], first["substantive"]["total"])
        self.assertEqual(first["substantive"], second["substantive"])
        self.assertEqual(first["substantive_sha256"], second["substantive_sha256"])
        self.assertNotEqual(first["run_id"], second["run_id"])

    def test_evaluator_detects_policy_regression_without_relabeling(self):
        report = evaluate(self.suite, replace(self.policy, freshness_days=4))
        case = report["substantive"]["cases"][0]
        self.assertFalse(case["pass"])
        self.assertIn("EVIDENCE_AWARE_EXPECTATION_MISMATCH", case["failure_classifications"])
        self.assertIn("SIGNALS_EXPECTATION_MISMATCH", case["failure_classifications"])
        self.assertEqual(case["expected"], self.document["cases"][0]["expected"])

    def test_cli_standalone_malformed_data_exits_nonzero(self):
        args = [
            sys.executable, "-B", "-m", "gtm_intelligence", "investigate",
            "--case", "malformed_company", "--json",
        ]
        completed = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(completed.returncode, 2, completed.stderr)
        self.assertEqual(completed.stdout, "")
        diagnostic = json.loads(completed.stderr)["error"]
        self.assertEqual(diagnostic["code"], "INVALID_FIELD")
        self.assertEqual(diagnostic["location"], "companies[0].employees")

    def test_cli_demo_runs_with_network_process_and_file_writes_denied(self):
        boot = """
import os
import runpy
import sys

def offline(event, args):
    if event.startswith(("socket.", "subprocess.")) or event in {
        "urllib.Request", "os.system", "os.mkdir", "os.remove", "os.rename",
    }:
        raise AssertionError(event)
    if event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
        raise AssertionError("write attempted")

sys.addaudithook(offline)
sys.argv = ["gtm_intelligence", "evaluate", "--json"]
runpy.run_module("gtm_intelligence", run_name="__main__")
"""
        completed = subprocess.run(
            [sys.executable, "-B", "-c", boot], cwd=ROOT, capture_output=True, text=True,
            check=False, env={"PATH": os.defpath},
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)["substantive"]
        self.assertEqual(result["passed"], result["total"])


if __name__ == "__main__":
    unittest.main()
