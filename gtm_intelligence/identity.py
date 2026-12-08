"""Conservative account identity resolution with inspectable assertions."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from .contracts import Company, timestamp


@dataclass(frozen=True)
class Account:
    id: str
    registry_id: str | None
    name: str
    status: str
    reasons: tuple[str, ...]
    records: tuple[Company, ...]
    candidate_account_ids: tuple[str, ...]
    kind: str | None
    asserted_parent_registry_id: str | None
    confirmed_parent_account_id: str | None
    sector: str | None
    employees: int | None
    fit_conflicts: tuple[str, ...]


@dataclass(frozen=True)
class Resolution:
    accounts: dict[str, Account]
    by_record: dict[str, str]


def _values(records: tuple[Company, ...], key: str) -> set:
    return {value for record in records if (value := getattr(record, key)) is not None}


def _only(values: set) -> Any:
    return next(iter(values)) if len(values) == 1 else None


def _summarize(account_id: str, records: tuple[Company, ...], as_of: datetime) -> Account:
    current = max(records, key=lambda item: (timestamp(item.observed_at, item.ref), item.ref))
    kinds = _values(records, "kind")
    parents = _values(records, "parent_registry_id")
    reasons = []
    if current.registry_id is None:
        reasons.append("MISSING_REGISTRY_IDENTIFIER")
    if len(kinds) > 1 or len(parents) > 1:
        reasons.append("CONFLICTING_IDENTITY_ASSERTIONS")
    if timestamp(current.observed_at, current.ref) > as_of:
        reasons.append("FUTURE_COMPANY_OBSERVATION")
    if current.registry_id in parents or (parents and kinds == {"organization"}):
        reasons.append("INVALID_PARENT_ASSERTION")

    status = "human_review" if reasons else "resolved"
    if not reasons:
        reasons.append("SHARED_REGISTRY_IDENTIFIER" if len(records) > 1 else "REGISTRY_IDENTIFIER")
    sectors = _values(records, "sector")
    employee_counts = _values(records, "employees")
    return Account(
        id=account_id,
        registry_id=current.registry_id,
        name=current.name,
        status=status,
        reasons=tuple(reasons),
        records=records,
        candidate_account_ids=(),
        kind=_only(kinds),
        asserted_parent_registry_id=_only(parents),
        confirmed_parent_account_id=None,
        sector=_only(sectors),
        employees=_only(employee_counts),
        fit_conflicts=tuple(
            key for key, values in (("sector", sectors), ("employees", employee_counts))
            if len(values) > 1
        ),
    )


def _relate(account: Account, accounts: dict[str, Account]) -> Account:
    parent_id = account.asserted_parent_registry_id
    if parent_id is None and account.kind != "subsidiary":
        return account
    parent = accounts.get(f"account:{parent_id}") if parent_id else None
    supported = (
        account.status == "resolved"
        and account.kind == "subsidiary"
        and parent is not None
        and parent.id != account.id
        and parent.status == "resolved"
        and parent.kind == "organization"
        and parent.asserted_parent_registry_id is None
    )
    if supported:
        return replace(account, confirmed_parent_account_id=parent.id)
    reasons = account.reasons if account.status == "human_review" else ()
    return replace(account, status="human_review", reasons=(*reasons, "UNCONFIRMED_PARENT_RELATIONSHIP"))


def _similar(record: Company, other: Company) -> bool:
    same_domain = record.domain is not None and record.domain == other.domain
    left = set(record.name_key.split())
    right = set(other.name_key.split())
    same_family = left <= right or right <= left
    explicit_relation = (
        record.parent_registry_id is not None
        and record.parent_registry_id in (other.registry_id, other.parent_registry_id)
    )
    return same_domain or same_family or explicit_relation


def resolve(companies: dict[str, Company], as_of: datetime) -> Resolution:
    groups: dict[str, list[Company]] = defaultdict(list)
    by_record = {}
    for ref, item in sorted(companies.items()):
        account_id = f"account:{item.registry_id}" if item.registry_id else f"unresolved:{ref}"
        groups[account_id].append(item)
        by_record[ref] = account_id

    preliminary = {
        account_id: _summarize(account_id, tuple(records), as_of)
        for account_id, records in sorted(groups.items())
    }
    accounts = {}
    for account_id, account in preliminary.items():
        account = _relate(account, preliminary)
        if account.registry_id is None:
            candidates = tuple(
                other.id for other in preliminary.values()
                if other.registry_id is not None
                and any(_similar(account.records[0], record) for record in other.records)
            )
            account = replace(account, candidate_account_ids=candidates)
        accounts[account_id] = account
    return Resolution(accounts, by_record)
