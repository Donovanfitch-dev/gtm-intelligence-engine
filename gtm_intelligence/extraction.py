"""Fictional passage proposals. Only a whole-passage controlled statement can enter ranking."""
from dataclasses import asdict
import re

from .contracts import fields, invalid, Signal, source_reference, timestamp
from .signals import assess

FAMILY = "procurement_request"
TOPIC = re.compile(r"lead routing|sales workflow|revenue workflow|lead assignment|sales automation", re.I)
INTENT = re.compile(r"requests? bids|issued an RFP|compar(?:e|ing) vendors|evaluating vendors|"
                    r"shortlist(?:ed|ing)?|invited .*suppliers to price|selecting .*vendor|solicit(?:s|ing) proposals", re.I)
NEGATIVE = re.compile(r"\b(if|may|might|cancelled|closed|last year|withdrawn|sells|training|"
                      r"visiting|reported that|sample|not|never|no longer)\b", re.I)
CONTROLLED = r" (?:requests bids for|is evaluating vendors for|is comparing vendors for) (?:lead routing|sales workflow) software\."


def proposal(case, decision, reason, account=None, quote=None):
    return dict(case_id=case["case_id"], source_ref=case["source_ref"], decision=decision,
                reason=reason, account=account, quote=quote, signal_type=FAMILY if account else None)


def syntax(case, raw):
    fields(raw, "proposal", set(proposal(case, "abstain", "insufficient")))
    if any(raw[k] != case[k] for k in ("case_id", "source_ref")):
        raise invalid("proposal", "case/source mismatch")
    decision = raw["decision"]
    if decision == "candidate":
        if raw["reason"] != "supported" or raw["signal_type"] != FAMILY:
            raise invalid("proposal", "invalid candidate classification")
        source_reference(raw["account"], "account")
        if not isinstance(raw["quote"], str) or not raw["quote"].strip():
            raise invalid("quote", "expected nonblank quotation")
    else:
        allowed = {"review": ("ambiguous", "contradictory"), "abstain": ("insufficient", "ineligible")}
        if not isinstance(decision, str) or raw["reason"] not in allowed.get(decision, ()):
            raise invalid("proposal", "unknown disposition")
        if any(raw[k] is not None for k in ("signal_type", "quote", "account")):
            raise invalid("proposal", "unexpected candidate fields")
    return raw


def baseline(case, ctx):
    passage = case["passage"]
    names = [ref for ref, company in ctx.inputs.companies.items()
             if re.search(r"\b" + re.escape(company.name) + r"\b", passage, re.I)]
    observed = timestamp(case["observed_at"], "observed_at")
    event = timestamp(case["event_at"], "event_at")
    source = case["source_ref"].split(":")[0]
    if (source not in ctx.policy.reliable_sources or not event <= observed <= ctx.as_of
            or (ctx.as_of - event).total_seconds() > ctx.policy.freshness_days * 86400):
        return proposal(case, "abstain", "ineligible")
    if INTENT.search(passage) and re.search(r"withdrawn|conflicting", passage, re.I):
        return proposal(case, "review", "contradictory")
    if NEGATIVE.search(passage) or not TOPIC.search(passage):
        return proposal(case, "abstain", "insufficient")
    if len(names) != 1 and (INTENT.search(passage) or "unclear" in passage):
        return proposal(case, "review", "ambiguous")
    for sentence in re.split(r"(?<=[.!?])\s+", passage):
        if len(names) == 1 and INTENT.search(sentence) and TOPIC.search(sentence):
            return proposal(case, "candidate", "supported", names[0], sentence)
    return proposal(case, "abstain", "insufficient")


def adjudicate(case, raw, ctx):
    """Trusted case and context supplied by local loader. No raw proposal reaches CRM."""
    syntax(case, raw)
    if raw["decision"] != "candidate":
        return raw["decision"], None
    if raw["quote"] not in case["passage"]:
        return "absent_quote", None
    account = ctx.inputs.companies.get(raw["account"])
    if account is None or account.name not in raw["quote"]:
        return "wrong_account", None
    # Entire bulletin must match. A substring cannot hide negation or a later correction.
    subjects = [ref for ref, company in ctx.inputs.companies.items()
                if re.fullmatch(re.escape(company.name) + CONTROLLED, case["passage"])]
    if len(subjects) != 1 or raw["quote"] != case["passage"]:
        return "semantic_review", None
    source, source_id = case["source_ref"].split(":")
    signal = Signal.parse(dict(source=source, source_id=source_id, subject=subjects[0],
                               claimed_account=raw["account"], observed_at=case["observed_at"],
                               event_at=case["event_at"], type=FAMILY, status="open",
                               category="revenue_workflow"), "extracted")
    finding = assess(signal, ctx.resolved, ctx.policy, ctx.as_of)
    return finding.code, asdict(signal) if finding.code == "ACCEPTED" else None
