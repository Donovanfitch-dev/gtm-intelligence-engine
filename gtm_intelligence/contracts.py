"""Fixture input contracts and strict JSON decoding."""

from __future__ import annotations

import json
import math
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SCHEMA_VERSION = "1.0"
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")
TOKEN = re.compile(r"[a-z][a-z0-9_]{0,79}")
DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}")
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})")


class ContractError(ValueError):
    def __init__(self, code: str, location: str, detail: str):
        self.code = code
        self.location = location
        self.detail = detail
        super().__init__(f"{code} at {location}: {detail}")

    def record(self) -> dict:
        return {"code": self.code, "location": self.location, "detail": self.detail}


def invalid(location: str, detail: str) -> ContractError:
    return ContractError("INVALID_FIELD", location, detail)


def read_json(path: Path) -> Any:
    def unique_keys(pairs: list[tuple[str, Any]]) -> dict:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ContractError("DUPLICATE_JSON_KEY", path.name, f"duplicate key {key!r}")
            result[key] = value
        return result

    def reject_constant(value: str) -> None:
        raise ContractError("INVALID_JSON", path.name, f"non-JSON number {value}")

    def finite_number(value: str) -> float:
        number = float(value)
        if not math.isfinite(number):
            raise ContractError("INVALID_JSON", path.name, "number outside finite JSON range")
        return number

    try:
        return json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=unique_keys,
            parse_constant=reject_constant,
            parse_float=finite_number,
        )
    except (OSError, UnicodeError, ValueError) as exc:
        if isinstance(exc, ContractError):
            raise
        raise ContractError("INVALID_JSON", path.name, "cannot read valid UTF-8 JSON") from exc


def fields(value: Any, location: str, required: set[str], optional: set[str] | None = None) -> dict:
    if not isinstance(value, dict):
        raise invalid(location, "expected object")
    missing = required - value.keys()
    extra = value.keys() - required - (optional or set())
    if missing or extra:
        raise invalid(location, f"missing fields {sorted(missing)}; unexpected fields {sorted(extra)}")
    return value


def array(value: Any, location: str) -> list:
    if not isinstance(value, list):
        raise invalid(location, "expected array")
    return value


def word(value: Any, location: str, pattern: re.Pattern = SLUG) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise invalid(location, "expected a valid identifier or token")
    return value


def source_reference(value: Any, location: str) -> str:
    if not isinstance(value, str) or value.count(":") != 1:
        raise invalid(location, "expected source:source_id")
    source, record_id = value.split(":")
    word(source, location)
    word(record_id, location)
    return value


def timestamp(value: Any, location: str) -> datetime:
    if not isinstance(value, str) or not TIMESTAMP.fullmatch(value) or value.endswith("-00:00"):
        raise invalid(location, "expected an ISO timestamp with an explicit known offset")
    if value[-1] != "Z" and (int(value[-5:-3]) > 23 or int(value[-2:]) > 59):
        raise invalid(location, "invalid offset")
    try:
        return datetime.fromisoformat(value).astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise invalid(location, "invalid timestamp") from exc


def integer(value: Any, location: str, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise invalid(location, f"expected integer in [{minimum}, {maximum}]")
    return value


def normalized_word(value: Any, location: str, pattern: re.Pattern) -> str:
    if not isinstance(value, str):
        raise invalid(location, "expected string")
    return word(value.strip().lower(), location, pattern)


@dataclass(frozen=True)
class Policy:
    policy_version: str
    sectors: tuple[str, ...]
    min_employees: int
    max_employees: int
    minimum_score: int
    freshness_days: int
    reliable_sources: tuple[str, ...]

    @classmethod
    def parse(cls, value: Any) -> Policy:
        row = fields(value, "policy", set(cls.__annotations__))
        if row["policy_version"] != "1.0":
            raise invalid("policy.policy_version", "unsupported version")
        minimum = integer(row["min_employees"], "policy.min_employees", 1, 10**9)
        maximum = integer(row["max_employees"], "policy.max_employees", minimum, 10**9)
        return cls(
            "1.0",
            _unique_words(row["sectors"], "policy.sectors", TOKEN),
            minimum,
            maximum,
            integer(row["minimum_score"], "policy.minimum_score", 1, 2),
            integer(row["freshness_days"], "policy.freshness_days", 0, 3650),
            _unique_words(row["reliable_sources"], "policy.reliable_sources", SLUG),
        )


def _unique_words(value: Any, location: str, pattern: re.Pattern) -> tuple[str, ...]:
    items = [word(item, location, pattern) for item in array(value, location)]
    if not items or len(items) != len(set(items)):
        raise invalid(location, "expected nonempty unique values")
    return tuple(sorted(items))


@dataclass(frozen=True)
class Company:
    source: str
    source_id: str
    observed_at: str
    name: str
    name_key: str
    registry_id: str | None
    source_registry_id: str | None
    domain: str | None
    kind: str | None
    parent_registry_id: str | None
    source_parent_registry_id: str | None
    sector: str | None
    employees: int | None
    missing: tuple[str, ...]

    @property
    def ref(self) -> str:
        return f"{self.source}:{self.source_id}"

    @classmethod
    def parse(cls, value: Any, location: str) -> Company:
        optional = {"registry_id", "domain", "kind", "parent_registry_id", "sector", "employees"}
        row = fields(value, location, {"source", "source_id", "observed_at", "name"}, optional)

        def opt(key: str, parse: Callable) -> Any:
            raw = row.get(key)
            return None if raw is None else parse(raw, f"{location}.{key}")

        name = row["name"]
        if not isinstance(name, str) or not name.split():
            raise invalid(f"{location}.name", "expected nonblank name")
        normalized = " ".join(unicodedata.normalize("NFKC", name).split())
        if not normalized:
            raise invalid(f"{location}.name", "expected a normalizable name")
        kind = opt("kind", lambda item, loc: normalized_word(item, loc, TOKEN))
        if kind not in (None, "organization", "subsidiary"):
            raise invalid(f"{location}.kind", "expected organization or subsidiary")
        timestamp(row["observed_at"], f"{location}.observed_at")
        return cls(
            source=word(row["source"], f"{location}.source"),
            source_id=word(row["source_id"], f"{location}.source_id"),
            observed_at=row["observed_at"],
            name=normalized,
            name_key=normalized.casefold(),
            registry_id=opt("registry_id", normalized_word_slug),
            source_registry_id=row.get("registry_id"),
            domain=opt("domain", lambda item, loc: normalized_word(item, loc, DOMAIN)),
            kind=kind,
            parent_registry_id=opt("parent_registry_id", normalized_word_slug),
            source_parent_registry_id=row.get("parent_registry_id"),
            sector=opt("sector", lambda item, loc: normalized_word(item, loc, TOKEN)),
            employees=opt("employees", lambda item, loc: integer(item, loc, 1, 10**9)),
            missing=tuple(sorted(key for key in optional if row.get(key) is None)),
        )


def normalized_word_slug(value: Any, location: str) -> str:
    return normalized_word(value, location, SLUG)


@dataclass(frozen=True)
class Signal:
    source: str
    source_id: str
    subject: str
    claimed_account: str
    observed_at: str
    event_at: str
    type: str
    status: str
    category: str

    @property
    def ref(self) -> str:
        return f"{self.source}:{self.source_id}"

    @classmethod
    def parse(cls, value: Any, location: str) -> Signal:
        row = fields(value, location, set(cls.__annotations__))
        for key in ("source", "source_id"):
            word(row[key], f"{location}.{key}")
        for key in ("subject", "claimed_account"):
            source_reference(row[key], f"{location}.{key}")
        for key in ("observed_at", "event_at"):
            timestamp(row[key], f"{location}.{key}")
        for key in ("type", "status", "category"):
            word(row[key], f"{location}.{key}", TOKEN)
        return cls(**row)


@dataclass(frozen=True)
class RejectedSignal:
    ref: str
    claimed_account: str | None
    error: ContractError


@dataclass(frozen=True)
class Inputs:
    companies: dict[str, Company]
    signals: dict[str, Signal]
    malformed_signals: dict[str, RejectedSignal]

    @classmethod
    def parse(cls, value: Any) -> Inputs:
        data = fields(value, "input", {"companies", "signals"})
        companies: dict[str, Company] = {}
        for index, row in enumerate(array(data["companies"], "companies")):
            location = f"companies[{index}]"
            company = Company.parse(row, location)
            if company.ref in companies:
                raise ContractError("DUPLICATE_COMPANY_REFERENCE", location, company.ref)
            companies[company.ref] = company
        if not companies:
            raise invalid("companies", "expected at least one company")

        signals: dict[str, Signal] = {}
        rejected: dict[str, RejectedSignal] = {}
        for index, row in enumerate(array(data["signals"], "signals")):
            location = f"signals[{index}]"
            try:
                signal = Signal.parse(row, location)
            except ContractError as error:
                ref = _recover_signal_ref(row) or location
                _check_signal_ref(ref, location, signals, rejected)
                rejected[ref] = RejectedSignal(ref, _recover_target(row), error)
            else:
                _check_signal_ref(signal.ref, location, signals, rejected)
                signals[signal.ref] = signal
        return cls(companies, signals, rejected)


def _recover_signal_ref(row: Any) -> str | None:
    if not isinstance(row, dict):
        return None
    try:
        source = word(row.get("source"), "source")
        source_id = word(row.get("source_id"), "source_id")
    except ContractError:
        return None
    return f"{source}:{source_id}"


def _recover_target(row: Any) -> str | None:
    if not isinstance(row, dict):
        return None
    try:
        return source_reference(row.get("claimed_account"), "claimed_account")
    except ContractError:
        return None


def _check_signal_ref(ref: str, location: str, signals: dict, rejected: dict) -> None:
    if ref in signals or ref in rejected:
        raise ContractError("DUPLICATE_SIGNAL_REFERENCE", location, ref)
