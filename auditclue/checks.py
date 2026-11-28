"""Stage checks.

Two severities, with one meaning each:
- `error`: our own processing is wrong (rows lost, keys duplicated, a pattern no longer parses the data).
  The run stops at that stage.
- `warn`: the data itself is odd (an unbalanced entry, an unknown person ID, a payroll employee number
  that is not in the staff directory). Recorded in the stage summary; often an investigation signal.
"""

from dataclasses import asdict, dataclass, field

MAX_SAMPLES = 10


@dataclass
class Check:
    name: str
    severity: str  # "error" | "warn"
    ok: bool
    detail: str = ""
    samples: list = field(default_factory=list)


class InvariantError(RuntimeError):
    """A stage found an `error` check that failed. `summary` is the stage summary up to that point."""

    def __init__(self, stage: str, failed: list[Check], summary: dict):
        names = ", ".join(f"{check.name} ({check.detail})" if check.detail else check.name for check in failed)
        super().__init__(f"{stage}: failed check(s): {names}")
        self.stage = stage
        self.failed = failed
        self.summary = summary


class CheckList:
    def __init__(self, stage: str):
        self.stage = stage
        self.items: list[Check] = []

    def error(self, name: str, ok: bool, detail: str = "", samples=()) -> bool:
        return self._add(Check(name, "error", bool(ok), detail, list(samples)[:MAX_SAMPLES]))

    def warn(self, name: str, ok: bool, detail: str = "", samples=()) -> bool:
        return self._add(Check(name, "warn", bool(ok), detail, list(samples)[:MAX_SAMPLES]))

    def _add(self, check: Check) -> bool:
        self.items.append(check)
        return check.ok

    def failed_errors(self) -> list[Check]:
        return [check for check in self.items if check.severity == "error" and not check.ok]

    def raise_on_errors(self, summary: dict) -> None:
        failed = self.failed_errors()
        if failed:
            summary["checks"] = self.as_json()
            summary["status"] = "failed"
            raise InvariantError(self.stage, failed, summary)

    def as_json(self) -> list[dict]:
        return [asdict(check) for check in self.items]
