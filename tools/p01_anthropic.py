"""Run the versioned P01 Anthropic experiment from an owner-controlled terminal."""
import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPSConnection, HTTPException
import json
import os
from pathlib import Path
import re
import signal
import sys
from time import monotonic

from gtm_intelligence.contracts import ContractError, read_json
from gtm_intelligence.extraction_eval import DATA, ROOT, compare, run, score_case, setup

CONFIG_PATH = ROOT / "docs/extraction-anthropic-v1.json"
CONFIG_SHA256 = "c8380619293a6a626f63ad4801a576611ccb9b193116f46e139d9e2de5f5f8f0"
BASELINE_PATH = ROOT / "evidence/extraction-v1-baseline.json"
COUNT_PATH = "/v1/messages/count_tokens"
GENERATION_PATH = "/v1/messages"
CASE_FIELDS = ("case_id", "source_ref", "observed_at", "event_at", "passage")
RESPONSE_LIMIT = 64 * 1024


class ExperimentStop(Exception):
    """A fixed stop reason suitable for a receipt or terminal output."""


def encode(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("ascii")


def strict_json(raw):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate JSON key")
        return result

    def invalid_constant(_):
        raise ValueError("non-JSON constant")

    return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_constant)


def transport_schema(schema):
    """Express the frozen nullable fields with Anthropic's documented anyOf."""
    properties = dict(schema["properties"])
    for name in ("account", "quote", "signal_type"):
        original = properties[name]
        string = {"type": "string"}
        if "enum" in original:
            string["enum"] = [value for value in original["enum"] if value is not None]
        properties[name] = {"anyOf": [string, {"type": "null"}]}
    return {**schema, "properties": properties}


def verified_inputs():
    manifest = DATA / "freeze.sha256"
    if sha256(CONFIG_PATH.read_bytes()).hexdigest() != CONFIG_SHA256:
        raise ExperimentStop("provider_manifest_changed")
    config = read_json(CONFIG_PATH)
    if sha256(manifest.read_bytes()).hexdigest() != config["frozen_manifest_sha256"]:
        raise ExperimentStop("freeze_manifest_changed")
    for line in manifest.read_text(encoding="ascii").splitlines():
        expected, path = line.split("  ", 1)
        if sha256((ROOT / path).read_bytes()).hexdigest() != expected:
            raise ExperimentStop("frozen_file_changed")
    if sha256(BASELINE_PATH.read_bytes()).hexdigest() != config["baseline_receipt_sha256"]:
        raise ExperimentStop("baseline_receipt_changed")
    baseline = run("heldout")
    if baseline != read_json(BASELINE_PATH):
        raise ExperimentStop("baseline_mismatch")

    cases = read_json(DATA / "heldout.json")
    labels = read_json(DATA / "heldout-labels.json")
    if [case["case_id"] for case in cases] != [f"h{i:02d}" for i in range(1, 19)]:
        raise ExperimentStop("unexpected_case_set")
    context = read_json(DATA / "context.json")
    policy = read_json(ROOT / "fixtures/policy.json")
    schema = transport_schema(read_json(DATA / "schema.json"))
    prompt = (DATA / "prompt.txt").read_text(encoding="utf-8")
    requests = []
    for case in cases:
        case_fields = {key: case[key] for key in CASE_FIELDS}
        common = {
            "model": config["model"],
            "system": prompt,
            "messages": [{"role": "user", "content": encode(
                {"case": case_fields, "context": context, "policy": policy}
            ).decode("ascii")}],
            "thinking": {"type": config["thinking"]},
            "output_config": {
                "effort": config["effort"],
                "format": {"type": "json_schema", "schema": schema},
            },
            "speed": config["speed"],
        }
        generation = {
            **common,
            "max_tokens": config["max_output_per_request"],
            "inference_geo": config["inference_geo"],
            "service_tier": config["service_tier"],
        }
        requests.append((encode(common), encode(generation)))
    return config, cases, labels, baseline, requests


def request_bound(estimate, generation):
    if type(estimate) is not int or estimate <= 0:
        raise ExperimentStop("invalid_count_usage")
    # Allow for estimate error, provider prompt injection for structured output,
    # message framing and other differences between count and generation.
    return max(estimate * 2 + 1024, len(generation) + 2048)


def verify_budget(config, bounds):
    output = len(bounds) * config["max_output_per_request"]
    total = sum(bounds)
    price = total * config["input_nanodollars_per_token"]
    price += output * config["output_nanodollars_per_token"]
    if (len(bounds) > min(config["max_count_attempts"], config["max_generation_attempts"])
            or any(bound > config["max_input_per_request"] for bound in bounds)
            or total > config["max_input_total"] or output > config["max_output_total"]
            or price > config["spending_ceiling_nanodollars"]):
        raise ExperimentStop("budget_exceeded")
    return {"input_tokens": total, "output_tokens": output, "cost_nanodollars": price}


@contextmanager
def deadline(seconds):
    def expire(_signum, _frame):
        raise ExperimentStop("request_timeout")

    previous = signal.signal(signal.SIGALRM, expire)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def provider_request(path, body, key, api_version, seconds):
    # A direct HTTPS connection has no proxy configuration, redirect or retry.
    connection = HTTPSConnection("api.anthropic.com", timeout=seconds)
    try:
        with deadline(seconds):
            connection.request("POST", path, body=body, headers={
                "content-type": "application/json",
                "anthropic-version": api_version,
                "x-api-key": key,
            })
            response = connection.getresponse()
            if response.status != 200:
                raise ExperimentStop(f"http_{response.status}")
            raw = response.read(RESPONSE_LIMIT + 1)
    except (OSError, HTTPException):
        raise ExperimentStop("transport_failure") from None
    finally:
        connection.close()
    if len(raw) > RESPONSE_LIMIT:
        raise ExperimentStop("response_too_large")
    try:
        document = strict_json(raw)
    except (ValueError, RecursionError):
        raise ExperimentStop("invalid_provider_json") from None
    request_id = response.getheader("request-id", "")
    if (not isinstance(document, dict) or not re.fullmatch(r"req_[A-Za-z0-9_-]{1,120}", request_id)
            or key.encode("utf-8") in raw or key in request_id):
        raise ExperimentStop("invalid_provider_receipt")
    return request_id, document


def read_generation(response, config, bound, key, receipt):
    if response.get("model") != config["model"]:
        raise ExperimentStop("unexpected_model")
    usage = response.get("usage")
    if not isinstance(usage, dict):
        raise ExperimentStop("missing_generation_usage")
    input_tokens = usage.get("input_tokens")
    output_tokens = usage.get("output_tokens")
    cache_counts = [usage.get(field) for field in
                    ("cache_creation_input_tokens", "cache_read_input_tokens")]
    receipt["usage"] = {
        k: v for k, v in usage.items()
        if k in {"input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"}
        and type(v) is int
    }
    if (type(input_tokens) is not int or not 0 < input_tokens <= bound
            or type(output_tokens) is not int or not 0 <= output_tokens <= config["max_output_per_request"]
            or any(type(count) is not int or count != 0 for count in cache_counts)
            or usage.get("inference_geo") != config["inference_geo"]
            or usage.get("service_tier") != "standard" or usage.get("speed") != config["speed"]):
        raise ExperimentStop("unexpected_generation_usage")

    content = response.get("content")
    if not isinstance(content, list) or any(
            not isinstance(block, dict) or block.get("type") != "text"
            or not isinstance(block.get("text"), str) for block in content):
        raise ExperimentStop("unexpected_content")
    texts = [block["text"] for block in content]
    combined = "".join(texts)
    if key in combined or re.search(r"sk-ant-[A-Za-z0-9_-]{12,}", combined):
        raise ExperimentStop("sensitive_provider_output")
    receipt["text_blocks"] = texts
    stop_reason = response.get("stop_reason")
    if stop_reason not in ("end_turn", "refusal"):
        if stop_reason in ("max_tokens", "model_context_window_exceeded"):
            receipt["stop_reason"] = stop_reason
        raise ExperimentStop("incomplete_generation")
    receipt["stop_reason"] = stop_reason
    if stop_reason == "refusal" or len(texts) != 1:
        return {}
    try:
        value = strict_json(texts[0])
        # Avoid nonfinite or pathological JSON values reaching the receipt.
        serialized = encode(value).decode("ascii")
    except (ValueError, RecursionError):
        return {}
    if key in serialized or re.search(r"sk-ant-[A-Za-z0-9_-]{12,}", serialized):
        receipt.pop("text_blocks")
        raise ExperimentStop("sensitive_provider_output")
    return {} if value is None else value


def execute(prepared, key, record, *, transport=provider_request, clock=monotonic):
    config, cases, labels, baseline, requests = prepared
    end = clock() + config["experiment_seconds"]
    bounds = []
    outputs = {}
    request_ids = set()
    observed_in = observed_out = 0
    stop = None

    def attempt(path, case, body, operation):
        if clock() >= end:
            raise ExperimentStop("experiment_timeout")
        details = {"case_id": case["case_id"], "path": path, "body_sha256": sha256(body).hexdigest()}
        record({"event": "attempt_started", **details})
        started = clock()
        seconds = min(config["request_seconds"], end - started)
        outcome = {"event": "attempt_finished", **details}
        try:
            if seconds <= 0:
                raise ExperimentStop("experiment_timeout")
            request_id, response = transport(path, body, key, config["api_version"], seconds)
            outcome["request_id"] = request_id
            if request_id in request_ids:
                raise ExperimentStop("duplicate_request_id")
            request_ids.add(request_id)
            result = operation(response, outcome)
            if clock() - started >= seconds:
                raise ExperimentStop("request_timeout")
        except ExperimentStop as error:
            outcome["status"] = str(error)
            raise
        except KeyboardInterrupt:
            outcome["status"] = "interrupted"
            raise
        else:
            outcome["status"] = "received"
            return result
        finally:
            outcome["elapsed_ms"] = round((clock() - started) * 1000)
            record(outcome)

    def evaluate_count(response, receipt, generation):
        estimate = response.get("input_tokens")
        bound = request_bound(estimate, generation)
        receipt.update(estimated_input_tokens=estimate, reserved_input_tokens=bound)
        verify_budget(config, [*bounds, bound])
        return bound

    try:
        for case, (count_body, generation) in zip(cases, requests, strict=True):
            bounds.append(attempt(COUNT_PATH, case, count_body,
                                  lambda response, receipt: evaluate_count(response, receipt, generation)))
        record({"event": "budget_reserved", **verify_budget(config, bounds)})
        for case, (_, generation), bound in zip(cases, requests, bounds, strict=True):
            def evaluate_generation(response, receipt):
                proposal = read_generation(response, config, bound, key, receipt)
                return proposal, receipt["usage"]

            proposal, usage = attempt(GENERATION_PATH, case, generation, evaluate_generation)
            outputs[case["case_id"]] = proposal
            observed_in += usage["input_tokens"]
            observed_out += usage["output_tokens"]
    except ExperimentStop as error:
        stop = str(error)
    except KeyboardInterrupt:
        stop = "interrupted"

    context, data = setup()
    rows = [score_case(case, labels[case["case_id"]], outputs.get(case["case_id"]), context, data)
            for case in cases]
    comparison = compare(baseline["cases"], rows)
    counts = Counter()
    for row in rows:
        counts.update(row["flags"])
    return {
        "event": "summary", "status": stop or "completed",
        "empirical_verdict": "inconclusive" if stop else comparison["raw_quality"],
        "comparison": comparison, "scored_cases": rows, "counts": dict(counts),
        "validated_usage": {
            "input_tokens": observed_in, "output_tokens": observed_out,
            "estimated_cost_nanodollars": (
                observed_in * config["input_nanodollars_per_token"]
                + observed_out * config["output_nanodollars_per_token"]
            ),
        },
        "billing_may_be_incomplete": stop is not None,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true", help="verify frozen inputs without network access")
    mode.add_argument("--live", action="store_true", help="run after checking workspace access and billing")
    parser.add_argument("--receipt", type=Path, help="new JSON Lines receipt outside the repository")
    args = parser.parse_args(argv)
    try:
        prepared = verified_inputs()
        config, cases, _, baseline, requests = prepared
        upper = verify_budget(config, [config["max_input_per_request"]] * len(cases))
        if args.preflight:
            print(json.dumps({"status": "offline_preflight_passed", "version": config["version"],
                              "model": config["model"], "case_count": len(cases),
                              "largest_request_bytes": max(len(body) for _, body in requests),
                              "maximum_reservation": upper, "baseline_strict": baseline["counts"]["strict"]}))
            return 0

        if args.receipt is None or args.receipt.resolve().is_relative_to(ROOT):
            raise ExperimentStop("new_receipt_required_outside_repository")
        key = os.environ.pop("ANTHROPIC_API_KEY", "")
        if not key or not key.isascii() or any(character.isspace() for character in key):
            raise ExperimentStop("scoped_api_key_required")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        with os.fdopen(os.open(args.receipt, flags, 0o600), "w", encoding="utf-8") as receipt:
            def record(event):
                receipt.write(encode(event).decode("ascii") + "\n")
                receipt.flush()
                os.fsync(receipt.fileno())

            record({"event": "experiment_started", "runner_version": 2, "configuration": config,
                    "configuration_sha256": CONFIG_SHA256, "started_at": datetime.now(timezone.utc).isoformat()})
            result = execute(prepared, key, record)
            record(result)
        print(json.dumps({"status": result["status"], "empirical_verdict": result["empirical_verdict"]}))
        return 0 if result["status"] == "completed" else 2
    except ExperimentStop as error:
        print(f"P01 stopped: {error}", file=sys.stderr)
    except (OSError, ContractError, KeyError, ValueError):
        print("P01 stopped: local input or receipt failure", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
