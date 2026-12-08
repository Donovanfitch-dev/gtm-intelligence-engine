import io
import json
import os
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from tools import p01_anthropic as runner


FAKE_KEY = "unit-test-fixture"


def request_id(body):
    return "req_" + sha256(body).hexdigest()


def response(text, **changes):
    return {
        "model": "claude-haiku-5-5",
        "stop_reason": "end_turn",
        "content": [{"type": "text", "text": text}],
        "usage": {
            "input_tokens": 620, "output_tokens": 60, "inference_geo": "global",
            "service_tier": "standard", "speed": "standard",
            "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0,
        },
        **changes,
    }


class AnthropicRunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.prepared = runner.verified_inputs()
        cls.config, cls.cases, cls.labels, cls.baseline, cls.requests = cls.prepared

    def test_requests_match_frozen_inputs_and_omit_labels(self):
        schema = runner.read_json(runner.DATA / "schema.json")
        for case, (count, generation) in zip(self.cases, self.requests, strict=True):
            measured = json.loads(count)
            generated = json.loads(generation)
            self.assertEqual(generated.pop("inference_geo"), "global")
            self.assertEqual(generated.pop("service_tier"), "standard_only")
            self.assertEqual(generated.pop("max_tokens"), 512)
            self.assertEqual(generated, measured)
            self.assertEqual(measured["thinking"], {"type": "disabled"})
            output_config = measured["output_config"]
            self.assertEqual(output_config["effort"], "low")
            self.assertEqual(output_config["format"]["type"], "json_schema")
            wire_schema = output_config["format"]["schema"]
            self.assertEqual(wire_schema["required"], schema["required"])
            self.assertFalse(wire_schema["additionalProperties"])
            for name, value in schema["properties"].items():
                if name in ("account", "quote", "signal_type"):
                    string = {"type": "string"}
                    if name == "signal_type":
                        string["enum"] = ["procurement_request"]
                    value = {"anyOf": [string, {"type": "null"}]}
                self.assertEqual(wire_schema["properties"][name], value)
            self.assertEqual(measured["system"], (runner.DATA / "prompt.txt").read_text())
            payload = json.loads(measured["messages"][0]["content"])
            self.assertEqual(set(payload), {"case", "policy", "context"})
            self.assertEqual(payload["case"], case)
            self.assertNotIn("tools", measured)
            self.assertNotIn("cache_control", measured)

    def test_manifest_and_baseline_provenance_checks_fail_closed(self):
        with TemporaryDirectory() as directory:
            changed = Path(directory) / "changed.json"
            changed.write_text("{}")
            for field in ("CONFIG_PATH", "BASELINE_PATH"):
                with self.subTest(field=field), patch.object(runner, field, changed):
                    with self.assertRaisesRegex(runner.ExperimentStop, "_changed"):
                        runner.verified_inputs()

    def test_simulated_complete_comparison_uses_frozen_scorer(self):
        events = []
        paths = []

        def transport(path, body, key, api_version, seconds):
            paths.append(path)
            self.assertEqual(key, FAKE_KEY)
            self.assertEqual(api_version, "2023-06-01")
            self.assertGreater(seconds, 0)
            self.assertLessEqual(seconds, 20)
            if path == runner.COUNT_PATH:
                return request_id(body), {"input_tokens": 600}
            case = json.loads(json.loads(body)["messages"][0]["content"])["case"]
            row = self.baseline["cases"][int(case["case_id"][1:]) - 1]
            return request_id(body), response(json.dumps(row["output"]))

        result = runner.execute(self.prepared, FAKE_KEY, events.append, transport=transport)
        self.assertEqual(paths, [runner.COUNT_PATH] * 18 + [runner.GENERATION_PATH] * 18)
        self.assertEqual(len([event for event in events if event["event"] == "attempt_finished"]), 36)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["empirical_verdict"], "no_material_improvement")
        self.assertEqual(result["comparison"]["ties"], 18)
        self.assertEqual(result["counts"]["strict"], 16)
        self.assertEqual(result["validated_usage"]["estimated_cost_nanodollars"], 1656000)

    def test_run_requires_distinct_ids_and_explicit_zero_cache_usage(self):
        # All counts precede all generations. Vary exactly one receipt detail.
        cases = [
            ("duplicate count", 2, 1, None, None, "duplicate_request_id"),
            ("duplicate generation", 20, 19, None, None, "duplicate_request_id"),
            ("cross-endpoint duplicate", 19, 1, None, None, "duplicate_request_id"),
        ]
        for counter in ("cache_creation_input_tokens", "cache_read_input_tokens"):
            cases.append(("missing " + counter, 19, 19, counter, None, "unexpected_generation_usage"))
            cases.append(("nonzero " + counter, 19, 19, counter, 1, "unexpected_generation_usage"))

        for label, at, repeated, field, value, expected in cases:
            with self.subTest(label=label):
                events = []
                calls = []

                def transport(path, *_):
                    calls.append(path)
                    index = len(calls)
                    identifier = f"req_{repeated if index == at else index}"
                    if path == runner.COUNT_PATH:
                        return identifier, {"input_tokens": 600}
                    result = response("{}")
                    if index == at and field:
                        if value is None:
                            del result["usage"][field]
                        else:
                            result["usage"][field] = value
                    return identifier, result

                result = runner.execute(self.prepared, FAKE_KEY, events.append, transport=transport)
                self.assertEqual(result["status"], expected)
                self.assertEqual(result["empirical_verdict"], "inconclusive")
                self.assertTrue(result["billing_may_be_incomplete"])
                self.assertEqual(len(calls), at)
                self.assertEqual(events[-1]["status"], expected)
                if field and value is None:
                    self.assertNotIn(field, events[-1]["usage"])

    def test_final_receipt_write_can_outlast_request_window(self):
        elapsed = [0]
        requests = []

        def transport(path, body, *_):
            requests.append(path)
            return request_id(body), {"input_tokens": 600} if path == runner.COUNT_PATH else response("{}")

        def record(event):
            if event["event"] == "attempt_finished" and len(requests) == 36:
                elapsed[0] += self.config["experiment_seconds"] + 1

        result = runner.execute(self.prepared, FAKE_KEY, record, transport=transport, clock=lambda: elapsed[0])
        self.assertEqual(len(requests), 36)
        self.assertEqual(elapsed[0], 361)
        self.assertEqual(result["status"], "completed")

    def test_count_failure_blocks_all_generation(self):
        for estimate, reason in [(4500, "budget_exceeded"), (True, "invalid_count_usage")]:
            with self.subTest(estimate=estimate):
                paths = []

                def transport(path, body, *_):
                    paths.append(path)
                    return request_id(body), {"input_tokens": estimate}

                result = runner.execute(self.prepared, FAKE_KEY, lambda _: None, transport=transport)
                self.assertEqual(paths, [runner.COUNT_PATH])
                self.assertEqual(result["status"], reason)
                self.assertEqual(result["empirical_verdict"], "inconclusive")

    def test_generation_failures_are_recorded_without_retries(self):
        failures = [
            (response("{}", model="other"), "unexpected_model"),
            (response("{}", usage=None), "missing_generation_usage"),
            (response("{}", usage={"input_tokens": 10001}), "unexpected_generation_usage"),
            (response('{"partial":', stop_reason="max_tokens"), "incomplete_generation"),
            (response(FAKE_KEY), "sensitive_provider_output"),
            (response("{}", content=[{"type": "tool_use"}]), "unexpected_content"),
        ]
        for body, reason in failures:
            with self.subTest(reason=reason):
                events = []

                def transport(path, payload, *_):
                    return request_id(payload), {"input_tokens": 600} if path == runner.COUNT_PATH else body

                result = runner.execute(self.prepared, FAKE_KEY, events.append, transport=transport)
                attempts = [event for event in events if event["event"] == "attempt_started"]
                self.assertEqual(len(attempts), 19)
                self.assertEqual(result["status"], reason)
                self.assertEqual(result["empirical_verdict"], "inconclusive")
                self.assertNotIn(FAKE_KEY, json.dumps(events))

    def test_completed_refusal_and_malformed_json_score_as_invalid(self):
        for body in [response("", stop_reason="refusal"),
                     response('{"decision":"review","decision":"abstain"}'),
                     response("null")]:
            with self.subTest(body=body):
                receipt = {}
                value = runner.read_generation(body, self.config, 7000, FAKE_KEY, receipt)
                self.assertEqual(value, {})
                self.assertIn("text_blocks", receipt)
                context, data = runner.setup()
                case = self.cases[0]
                case_result = runner.score_case(case, self.labels["h01"], value, context, data)
                self.assertTrue(case_result["flags"]["invalid"])
                self.assertFalse(case_result["flags"]["missing"])

    def test_deadline_stops_after_slow_count_and_before_generation(self):
        time = [0]
        timeouts = []

        def transport(_path, _body, _key, _api_version, seconds):
            timeouts.append(seconds)
            time[0] += seconds
            return request_id(_body), {"input_tokens": 500}

        result = runner.execute(self.prepared, FAKE_KEY, lambda _: None,
                                transport=transport, clock=lambda: time[0])
        self.assertEqual(timeouts, [20])
        self.assertEqual(result["status"], "request_timeout")

    def test_wall_budget_shrinks_last_request_timeout(self):
        time = [0]
        timeouts = []

        def transport(_path, _body, _key, _api_version, seconds):
            timeouts.append(seconds)
            time[0] += 19 if len(timeouts) <= 18 else seconds
            return request_id(_body), ({"input_tokens": 500} if len(timeouts) <= 18 else response("{}"))

        result = runner.execute(self.prepared, FAKE_KEY, lambda _: None,
                                transport=transport, clock=lambda: time[0])
        self.assertEqual(timeouts, [20] * 18 + [18])
        self.assertEqual(result["status"], "request_timeout")

    def test_http_transport_uses_fixed_https_target_and_rejects_redirect(self):
        with patch.object(runner, "HTTPSConnection") as https:
            conn = https.return_value
            conn.getresponse.return_value.status = 302
            with self.assertRaisesRegex(runner.ExperimentStop, "http_302"):
                runner.provider_request(runner.COUNT_PATH, b"{}", FAKE_KEY, "2023-06-01", 1)
            https.assert_called_once_with("api.anthropic.com", timeout=1)
            conn.request.assert_called_once()
            conn.getresponse.return_value.read.assert_not_called()
            conn.close.assert_called_once()

    def test_budget_has_explicit_per_request_and_cost_limits(self):
        reservation = runner.verify_budget(self.config, [10000] * 18)
        self.assertEqual(reservation["cost_nanodollars"], 22608000)
        with self.assertRaisesRegex(runner.ExperimentStop, "budget_exceeded"):
            runner.verify_budget(self.config, [10001])
        with self.assertRaisesRegex(runner.ExperimentStop, "budget_exceeded"):
            runner.verify_budget({**self.config, "spending_ceiling_nanodollars": 511999},
                                 [2560])

    def test_cli_preflight_is_offline_and_receipt_is_exclusive(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True), \
                patch.object(runner, "execute") as execute, redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(runner.main(["--preflight"]), 0)
            receipt = Path(directory) / "receipt.jsonl"
            args = ["--live", "--receipt", str(receipt)]
            self.assertEqual(runner.main(args), 2)
            self.assertFalse(receipt.exists())
            receipt.write_text("previous run")
            os.environ["ANTHROPIC_API_KEY"] = FAKE_KEY
            self.assertEqual(runner.main(args), 2)
            self.assertEqual(receipt.read_text(), "previous run")
            os.environ["ANTHROPIC_API_KEY"] = FAKE_KEY
            receipt.unlink()
            execute.return_value = {"status": "completed", "empirical_verdict": "regression"}
            self.assertEqual(runner.main(args), 0)
            self.assertNotIn("ANTHROPIC_API_KEY", os.environ)
            self.assertEqual(receipt.stat().st_mode & 0o777, 0o600)
            self.assertNotIn(FAKE_KEY, receipt.read_text())
            header = json.loads(receipt.read_text().splitlines()[0])
            self.assertEqual(header["runner_version"], 2)
            execute.assert_called_once()


if __name__ == "__main__":
    unittest.main()
