"""Per-dataset case configuration: `config/<dataset>.toml`.

Everything that depends on how a company writes its ledger lives here, not in code: memo patterns,
parse-rate threshold. On the Final, copy `practice.toml` to `final.toml` and adjust the patterns.
"""

import hashlib
import re
import tomllib
from pathlib import Path

from pydantic import BaseModel, field_validator, model_validator

from auditclue.config import REPO_ROOT

# Capture-group names a memo pattern may use; each becomes a column of `entry_parties`.
GROUPS = ("subject", "invoice", "employee_no", "rep_no", "ref")
# Pattern kinds. `internal` means the memo names no outside party (accruals, bank charges, ...).
KINDS = ("supplier", "customer", "employee", "landlord", "lender", "payee", "internal", "other")
# Python `re` syntax that ClickHouse's RE2 engine does not support.
_RE2_UNSUPPORTED = re.compile(r"\(\?[=!]|\(\?<[=!]|\\[1-9]")
_NAMED_GROUP = re.compile(r"(?<!\\)\(\?P<[A-Za-z_]\w*>")


class MemoPattern(BaseModel):
    id: str
    source: str  # ledger Source value, or "*" for any source
    kind: str
    regex: str
    examples: list[str] = []

    @field_validator("kind")
    @classmethod
    def _known_kind(cls, kind: str) -> str:
        if kind not in KINDS:
            raise ValueError(f"unknown kind {kind!r}; expected one of {KINDS}")
        return kind

    @field_validator("regex")
    @classmethod
    def _valid_regex(cls, regex: str) -> str:
        if _RE2_UNSUPPORTED.search(regex):
            raise ValueError(f"{regex!r}: lookarounds and backreferences are not supported by ClickHouse")
        compiled = re.compile(regex)
        unknown = set(compiled.groupindex) - set(GROUPS)
        if unknown:
            raise ValueError(f"{regex!r}: unknown group name(s) {sorted(unknown)}; allowed {GROUPS}")
        return regex

    @model_validator(mode="after")
    def _examples_match(self) -> "MemoPattern":
        compiled = re.compile(self.regex)
        for example in self.examples:
            if not compiled.search(example):
                raise ValueError(f"pattern {self.id!r} does not match its own example {example!r}")
        return self

    def group_index(self) -> dict[str, int]:
        """Group name -> 1-based position among the regex's capturing groups."""
        return dict(re.compile(self.regex).groupindex)

    def sql_regex(self) -> str:
        """The regex as sent to ClickHouse: named groups become plain capturing groups.

        ClickHouse 25.8 silently never matches a pattern whose group name contains an underscore
        (`(?P<employee_no>...)`), so names are dropped. Positions are unchanged, and S1 extracts
        groups by position via `group_index()`.
        """
        return _NAMED_GROUP.sub("(", self.regex)

    def applies_to(self, source: str) -> bool:
        return self.source in ("*", source)


class Policy(BaseModel):
    """A company rule value with where it came from. `ref` names the record and passage it was read from."""

    value: float | str | list[str]
    ref: str


class CaseConfig(BaseModel):
    dataset: str
    min_parse_rate: float
    patterns: list[MemoPattern]
    config_hash: str
    # Company policies (read from its records) and rule parameters (our tuning choices), kept apart on purpose.
    policies: dict[str, Policy] = {}
    rules: dict[str, dict] = {}
    prioritize: dict = {}
    acquire: dict = {}
    read: dict = {}
    verify: dict = {}
    actors: dict = {}

    def policy(self, name: str):
        """The policy's value, or None when the company's records do not state it (rules that need it stay off)."""
        policy = self.policies.get(name)
        return None if policy is None else policy.value

    def rule(self, rule_id: str) -> dict:
        return self.rules.get(rule_id, {})

    @model_validator(mode="after")
    def _check(self) -> "CaseConfig":
        ids = [pattern.id for pattern in self.patterns]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"duplicate pattern id(s) {duplicates}")
        if not 0.0 <= self.min_parse_rate <= 1.0:
            raise ValueError("min_parse_rate must be between 0 and 1")
        # Patterns are tried in order and the first match wins: each example must be won by its own pattern.
        for pattern in self.patterns:
            for example in pattern.examples:
                winner = self.first_match(pattern.source, example)
                if winner is not None and winner.id != pattern.id:
                    raise ValueError(
                        f"example {example!r} of pattern {pattern.id!r} is taken by earlier pattern {winner.id!r}"
                    )
        return self

    def first_match(self, source: str, memo: str) -> MemoPattern | None:
        for pattern in self.patterns:
            if pattern.applies_to(source) and re.search(pattern.regex, memo):
                return pattern
        return None


def config_path(dataset: str) -> Path:
    return REPO_ROOT / "config" / f"{dataset}.toml"


def load_case_config(dataset: str, path: Path | None = None) -> CaseConfig:
    path = path if path is not None else config_path(dataset)
    if not path.is_file():
        raise FileNotFoundError(f"case config not found: {path} (copy config/practice.toml and adjust it)")
    raw = path.read_bytes()
    data = tomllib.loads(raw.decode("utf-8"))
    normalize = data.get("normalize", {})
    return CaseConfig(
        dataset=dataset,
        min_parse_rate=data.get("checks", {}).get("min_parse_rate", 0.95),
        patterns=[MemoPattern(**pattern) for pattern in normalize.get("patterns", [])],
        config_hash=hashlib.sha256(raw).hexdigest()[:12],
        policies={name: Policy(**value) for name, value in data.get("policies", {}).items()},
        rules=data.get("rules", {}),
        prioritize=data.get("prioritize", {}),
        acquire=data.get("acquire", {}),
        read=data.get("read", {}),
        verify=data.get("verify", {}),
        actors=data.get("actors", {}),
    )
