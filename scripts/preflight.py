"""Go / no-go preflight for the operator laptop (and the standby laptop) before the Final run.

    uv run python scripts/preflight.py [--dataset final] [--offline] [--standby]

Prints one table row per check (PASS / WARN / FAIL, what was found, a one-line fix) and exits 1 when any
check FAILs, else 0. RUNBOOK 08:45: all PASS, or a named person accepts each WARN out loud.

What it never does: print a secret (names, lengths and at most the last two characters only), request a
document, send an accusation, send an SMS or spend a Tavily search. With network (no --offline) it makes
only these calls: GET /api/<dataset>/usage (free), Gemini "list models" per key (free) plus ONE tiny
generateContent per key on the primary model (two calls with two keys), a DNS lookup of api.tavily.com,
the Vonage account balance (free), and `git fetch` / `git ls-remote` of origin.

--standby: laptop #2. The organiser token must be ABSENT (only one laptop holds it); organiser API checks
are skipped.
"""

from __future__ import annotations

import argparse
import base64
import fcntl
import glob
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

PASS, WARN, FAIL, SKIP = "PASS", "WARN", "FAIL", "SKIP"

# Measured on the synthetic 1,079,300-line ledger (task 28, scratchpad task28_k7q2, `/usr/bin/time`):
# ingest 8.5 s at 1.31 GB peak RSS; `plan` (leads, motives, read, cross-checks, cases) 675 s at 3.44 GB
# peak RSS; the chDB database plus state was 147 MB. The loop is one more such process, and `next dev` plus
# the API server take about 1 GB beside it.
PEAK_RSS_1M_GB = 3.44
RAM_PASS_GB = 5.0  # peak plus API server, UI dev server and a browser tab
RAM_FAIL_GB = 3.5  # below the measured peak: the loop may be OOM-killed mid-batch
DISK_PASS_GB = 5.0  # 147 MB database, ~1-2 GB of documents at a few thousand files, backups, logs
DISK_FAIL_GB = 2.0

TOKEN_FAIL_HOURS = 6.0  # must outlive the run (08:45 to 14:00 plus margin)
TOKEN_WARN_HOURS = 12.0
CLOCK_WARN_SECONDS = 30.0
UI_TOKEN_MIN_LENGTH = 16  # auditclue.api.UI_TOKEN_MIN_LENGTH
ROLLBACK_TAG = "rollback-pre-night"
NODE_MIN = (20, 9)  # Next.js 16
TIMEOUT = 15.0

# (name, severity when missing on the operator laptop, what it is for)
ENV_NAMES = (
    ("AUDIT_CLUE_TOKEN", FAIL, "organiser API (requests, accusations)"),
    ("GEMINI_API_KEY", FAIL, "document reading"),
    ("GEMINI_API_KEY_FALLBACK", WARN, "second Gemini key (quota fallback)"),
    ("TAVILY_API_KEY", WARN, "web research (Tavily side challenge)"),
    ("VONAGE_API_KEY", FAIL, "SMS second factor"),
    ("VONAGE_API_SECRET", FAIL, "SMS second factor"),
    ("VONAGE_VERIFY_TO", FAIL, "the auditor's phone for the SMS code"),
    ("AUDITCLUE_UI_TOKEN", FAIL, "bearer token of the UI/API server"),
)


@dataclass
class Result:
    status: str
    check: str
    detail: str
    fix: str = ""


# --- pure helpers (tested in tests/test_preflight.py) -----------------------------------------------------


def mask(value: str) -> str:
    """A secret as `len N, ..xy`: never more than its length and the last two characters (none if short)."""
    if not value:
        return "empty"
    if len(value) < 12:
        return f"len {len(value)}"
    return f"len {len(value)}, ..{value[-2:]}"


def mask_phone(value: str) -> str:
    digits = re.sub(r"\D", "", value)
    return f"+{'*' * max(0, len(digits) - 2)}{digits[-2:]}" if len(digits) >= 6 else f"len {len(value)}"


def check_env(values: dict[str, str], *, standby: bool, env_file_present: bool) -> list[Result]:
    """Every required name present (values masked); UI token rules; the organiser token absent on standby."""
    results: list[Result] = []
    if not env_file_present:
        results.append(Result(FAIL, ".env file", "no .env at the repo root",
                              "copy .env from the team vault (chmod 600); never commit it"))
    for name, severity, purpose in ENV_NAMES:
        value = values.get(name, "")
        if name == "AUDIT_CLUE_TOKEN" and standby:
            if value:
                results.append(Result(FAIL, f"env {name}", f"PRESENT on standby ({mask(value)})",
                                      "remove it: only the operator laptop holds the organiser token"))
            else:
                results.append(Result(PASS, f"env {name}", "absent (standby: correct)"))
            continue
        if not value:
            fix = (f"echo {name}=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))') >> .env"
                   if name == "AUDITCLUE_UI_TOKEN" else f"add {name}=... to .env")
            results.append(Result(severity, f"env {name}", f"missing ({purpose})", fix))
            continue
        shown = mask_phone(value) if name == "VONAGE_VERIFY_TO" else mask(value)
        results.append(Result(PASS, f"env {name}", f"set ({shown})"))
    ui, token = values.get("AUDITCLUE_UI_TOKEN", ""), values.get("AUDIT_CLUE_TOKEN", "")
    if ui and len(ui) < UI_TOKEN_MIN_LENGTH:
        results.append(Result(FAIL, "UI token length", f"{len(ui)} characters, need {UI_TOKEN_MIN_LENGTH}+",
                              "python -c 'import secrets; print(secrets.token_urlsafe(24))' into AUDITCLUE_UI_TOKEN"))
    if ui and token and ui == token:
        results.append(Result(FAIL, "UI token != organiser token", "they are EQUAL",
                              "choose a fresh AUDITCLUE_UI_TOKEN; the API server refuses to start otherwise"))
    elif ui and len(ui) >= UI_TOKEN_MIN_LENGTH:
        results.append(Result(PASS, "UI token rules", f"{len(ui)} chars, differs from the organiser token"))
    return results


def jwt_expiry(token: str) -> datetime | None:
    """`exp` of a JWT's payload (decoded WITHOUT verifying the signature), or None if not a JWT / no exp."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except (ValueError, json.JSONDecodeError):
        return None
    exp = payload.get("exp") if isinstance(payload, dict) else None
    if not isinstance(exp, (int, float)) or isinstance(exp, bool):
        return None
    return datetime.fromtimestamp(exp, UTC)


def token_expiry_result(token: str, now: datetime) -> Result:
    if not token:
        return Result(SKIP, "organiser token expiry", "no token on this laptop")
    exp = jwt_expiry(token)
    if exp is None:
        return Result(WARN, "organiser token expiry", "not a JWT with exp: expiry unknown",
                      "ask the organisers when the team token expires")
    hours = (exp - now).total_seconds() / 3600
    when = exp.astimezone().strftime("%a %d %b %H:%M %Z")
    if hours <= 0:
        return Result(FAIL, "organiser token expiry", f"EXPIRED {when}", "get a new team token from the organisers")
    if hours < TOKEN_FAIL_HOURS:
        return Result(FAIL, "organiser token expiry", f"{when} (in {hours:.1f} h): does not outlive the run",
                      "get a new team token from the organisers now")
    if hours < TOKEN_WARN_HOURS:
        return Result(WARN, "organiser token expiry", f"{when} (in {hours:.1f} h)",
                      "ask the organisers for a longer-lived token")
    return Result(PASS, "organiser token expiry", f"{when} (in {hours:.1f} h)")


def memory_result(available_gb: float) -> Result:
    detail = f"{available_gb:.1f} GB available; 1M-line plan peaked at {PEAK_RSS_1M_GB} GB RSS"
    if available_gb < RAM_FAIL_GB:
        return Result(FAIL, "free RAM", detail, "close browsers/IDEs/other terminals; reboot if swap is full")
    if available_gb < RAM_PASS_GB:
        return Result(WARN, "free RAM", detail, "close everything not needed for the run (browser tabs, IDE)")
    return Result(PASS, "free RAM", detail)


def disk_result(free_gb: float, where: str) -> Result:
    detail = f"{free_gb:.1f} GB free on {where}"
    if free_gb < DISK_FAIL_GB:
        return Result(FAIL, "disk space", detail, "free space: delete old out/ copies, caches (uv cache clean)")
    if free_gb < DISK_PASS_GB:
        return Result(WARN, "disk space", detail, f"free at least {DISK_PASS_GB:.0f} GB")
    return Result(PASS, "disk space", detail)


def clock_result(offset_seconds: float) -> Result:
    detail = f"local clock {'ahead' if offset_seconds > 0 else 'behind'} by {abs(offset_seconds):.1f} s"
    if abs(offset_seconds) > CLOCK_WARN_SECONDS:
        return Result(WARN, "clock sync (vs organiser Date)", detail,
                      "sudo timedatectl set-ntp true (OTP codes and JWT expiry depend on the clock)")
    return Result(PASS, "clock sync (vs organiser Date)", detail)


def version_tuple(text: str) -> tuple[int, ...]:
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text)
    return tuple(int(group) for group in match.groups() if group is not None) if match else ()


def jsonl_rows(path: Path) -> tuple[list[dict], int, bool]:
    """(parsed rows, unparseable lines, whether the file ends in an unterminated line)."""
    if not path.is_file():
        return [], 0, False
    text = path.read_text(encoding="utf-8", errors="replace")
    rows, bad = [], 0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            bad += 1
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows, bad, bool(text) and not text.endswith("\n")


def local_state(case: Path, out: Path) -> dict:
    """Units in pbc.jsonl, open intents, accusations and approvals: what this laptop knows was spent/sent."""
    log, bad_log, torn_log = jsonl_rows(case / "state" / "pbc.jsonl")
    pending, _, _ = jsonl_rows(case / "state" / "pbc.pending.jsonl")
    logged = {row.get("idempotency_key") for row in log}
    intents = {row["key"] for row in pending if row.get("op") == "intent" and "key" in row}
    resolved = {row["key"] for row in pending if row.get("op") == "resolved" and "key" in row}
    accusations, _, _ = jsonl_rows(case / "state" / "accusations.jsonl")
    manual, _, _ = jsonl_rows(case / "state" / "accusations_manual.jsonl")
    approvals, _, _ = jsonl_rows(out / "approvals.jsonl")
    documents = case / "documents"
    return {
        "units": sum(int(row.get("units") or 0) for row in log),
        "requests": len(log),
        "entries": len({entry for row in log for entry in row.get("entry_ids") or []}),
        "open_intents": len(intents - resolved - logged),
        "bad_log_lines": bad_log,
        "torn_log_tail": torn_log,
        "accusation_rows": len(accusations) + len(manual),
        "approval_rows": len(approvals),
        "documents": sum(1 for p in documents.iterdir() if p.is_file()) if documents.is_dir() else 0,
        "raw": sorted(p.name for p in (case / "raw").iterdir()) if (case / "raw").is_dir() else [],
    }


def usage_result(server_units: int, local_units: int, dataset: str) -> Result:
    detail = f"accepted; server transaction_units={server_units}, local pbc.jsonl units={local_units}"
    if server_units == local_units:
        return Result(PASS, f"organiser API /{dataset}/usage", detail)
    if server_units > local_units:
        return Result(FAIL, f"organiser API /{dataset}/usage", detail,
                      f"{server_units - local_units} unit(s) this laptop does not know: another machine requested, "
                      "or state is an old backup; reconcile (STANDBY.md) before any request")
    return Result(WARN, f"organiser API /{dataset}/usage", detail,
                  "local log counts more than the server: wrong dataset/token or a hand-edited log; check")


def render(results: list[Result]) -> str:
    rows = [("STATUS", "CHECK", "FOUND", "FIX")] + [(r.status, r.check, r.detail, r.fix) for r in results]
    widths = [max(len(row[i]) for row in rows) for i in range(3)]
    widths = [widths[0], min(widths[1], 34), min(widths[2], 90)]
    lines = []
    for row in rows:
        lines.append("  ".join(cell.ljust(width) for cell, width in zip(row[:3], widths)) + ("  " + row[3] if row[3] else ""))
    counts = {status: sum(r.status == status for r in results) for status in (PASS, WARN, FAIL, SKIP)}
    lines.append("")
    lines.append(" ".join(f"{k}={v}" for k, v in counts.items())
                 + ("  -> NO-GO: fix every FAIL" if counts[FAIL] else
                    "  -> GO if a named person accepts each WARN" if counts[WARN] else "  -> GO"))
    return "\n".join(lines)


def exit_code(results: list[Result]) -> int:
    return 1 if any(r.status == FAIL for r in results) else 0


# --- checks with side effects ----------------------------------------------------------------------------


def _run(cmd: list[str], *, cwd: Path = REPO, timeout: float = 60.0) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False)


def _pnpm() -> str | None:
    found = shutil.which("pnpm")
    if found:
        return found
    candidates = sorted(glob.glob(str(Path.home() / ".hermes/tools/pnpm-*/pnpm")))
    return candidates[-1] if candidates else None


def check_tools() -> list[Result]:
    results = []
    py = sys.version_info
    results.append(Result(PASS if py >= (3, 12) else FAIL, "python", platform.python_version(),
                          "" if py >= (3, 12) else "uv python install 3.12"))
    uv = shutil.which("uv")
    if uv:
        results.append(Result(PASS, "uv", _run([uv, "--version"]).stdout.strip()))
        check = _run([uv, "sync", "--frozen", "--check"], timeout=120)
        if check.returncode == 0:
            results.append(Result(PASS, "uv sync --frozen", "environment matches uv.lock"))
        else:
            results.append(Result(FAIL, "uv sync --frozen", "environment differs from uv.lock", "uv sync --frozen"))
    else:
        results.append(Result(FAIL, "uv", "not on PATH", "curl -LsSf https://astral.sh/uv/install.sh | sh"))
    node = shutil.which("node")
    if node:
        version = _run([node, "--version"]).stdout.strip()
        ok = version_tuple(version)[:2] >= NODE_MIN
        results.append(Result(PASS if ok else FAIL, "node", version, "" if ok else "install node 20.9+ (Next.js 16)"))
    else:
        results.append(Result(FAIL, "node", "not on PATH", "install node 20.9+"))
    pnpm = _pnpm()
    if pnpm:
        version = _run([pnpm, "--version"]).stdout.strip()
        where = "PATH" if pnpm == shutil.which("pnpm") else pnpm.replace(str(Path.home()), "~")
        results.append(Result(PASS, "pnpm", f"{version} ({where})"))
    else:
        results.append(Result(FAIL, "pnpm", "not on PATH nor ~/.hermes/tools/pnpm-*/pnpm", "npm i -g pnpm"))
    results.extend(check_web())
    return results


def _newest_mtime(root: Path) -> float:
    newest = 0.0
    for path in root.rglob("*"):
        if path.is_file():
            newest = max(newest, path.stat().st_mtime)
    return newest


def check_web() -> list[Result]:
    web = REPO / "web"
    results = []
    modules = web / "node_modules" / ".modules.yaml"
    if not modules.is_file():
        results.append(Result(FAIL, "web dependencies", "web/node_modules missing",
                              "cd web && pnpm install --frozen-lockfile"))
    elif (web / "pnpm-lock.yaml").stat().st_mtime > modules.stat().st_mtime:
        results.append(Result(WARN, "web dependencies", "pnpm-lock.yaml newer than node_modules",
                              "cd web && pnpm install --frozen-lockfile"))
    else:
        results.append(Result(PASS, "web dependencies", "node_modules installed"))
    build_id = web / ".next" / "BUILD_ID"
    if not build_id.is_file():
        results.append(Result(WARN, "web production build", "none (pnpm dev still works)", "cd web && pnpm build"))
    else:
        sources = max(_newest_mtime(web / "src"), (web / "package.json").stat().st_mtime)
        if sources > build_id.stat().st_mtime:
            results.append(Result(WARN, "web production build", "older than web/src", "cd web && pnpm build"))
        else:
            results.append(Result(PASS, "web production build", "present and newer than web/src"))
    return results


def check_chdb() -> list[Result]:
    flags: set[str] = set()
    model = "?"
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("flags") and not flags:
                flags = set(line.split(":", 1)[1].split())
            elif line.startswith("model name") and model == "?":
                model = line.split(":", 1)[1].strip()
    except OSError:
        pass
    cpu = f"{model}; avx={'yes' if 'avx' in flags else 'no'} avx2={'yes' if 'avx2' in flags else 'no'}"
    code = "import chdb; print(chdb.__version__); print(chdb.query('SELECT 1+1', 'CSV'))"
    try:
        done = _run([sys.executable, "-c", code], timeout=120)
    except subprocess.TimeoutExpired:
        return [Result(FAIL, "chDB", f"query timed out; {cpu}", "check CPU load; reinstall with uv sync --frozen")]
    lines = done.stdout.split()
    if done.returncode == 0 and len(lines) >= 2 and lines[-1].strip('"') == "2":
        version = lines[0]
        if "avx2" not in flags and version_tuple(version) >= (4, 1):
            return [Result(FAIL, "chDB", f"{version} on a CPU without AVX2 ({cpu})", "keep chdb<4.1 (pyproject pin)")]
        return [Result(PASS, "chDB", f"{version}, SELECT 1+1 ok; {cpu}")]
    if done.returncode in (-4, 132):
        return [Result(FAIL, "chDB", f"illegal instruction (SIGILL): wheel needs a CPU feature; {cpu}",
                       "uv sync --frozen (the pin chdb<4.1 avoids the AVX2 wheels)")]
    tail = (done.stderr.strip().splitlines() or ["no output"])[-1][:80]
    return [Result(FAIL, "chDB", f"exit {done.returncode}: {tail}; {cpu}", "uv sync --frozen")]


def check_resources(data_root: Path) -> list[Result]:
    results = []
    try:
        info = {k: v for k, v in (line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())}
        available = int(info["MemAvailable"].split()[0]) / 1024 / 1024
        results.append(memory_result(available))
        swap_free = int(info["SwapFree"].split()[0]) / 1024 / 1024
        swap_total = int(info["SwapTotal"].split()[0]) / 1024 / 1024
        if swap_total and swap_total - swap_free > 2:
            results.append(Result(WARN, "swap in use", f"{swap_total - swap_free:.1f} GB swapped out",
                                  "close memory-hungry apps; the 1M-line rebuild slows badly when swapping"))
    except (OSError, KeyError, ValueError):
        results.append(Result(WARN, "free RAM", "could not read /proc/meminfo", "check with: free -g"))
    where = data_root if data_root.exists() else REPO
    results.append(disk_result(shutil.disk_usage(where).free / 1024**3, str(where)))
    return results


def _env_values() -> tuple[dict[str, str], bool]:
    from dotenv import dotenv_values

    path = REPO / ".env"
    file_values = {k: v for k, v in dotenv_values(path).items() if v is not None} if path.is_file() else {}
    return {**file_values, **os.environ}, path.is_file()  # task 52: the process environment wins, as load_settings


def check_git(offline: bool) -> list[Result]:
    results = []
    branch = _run(["git", "rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()
    results.append(Result(PASS if branch == "main" else FAIL, "git branch", branch or "?",
                          "" if branch == "main" else "git switch main (not during the run)"))
    status = _run(["git", "status", "--porcelain=v1"]).stdout.splitlines()
    tracked = [line for line in status if not line.startswith("??")]
    untracked = [line[3:] for line in status if line.startswith("??")
                 and not line[3:].startswith(("data/", "out/", ".claude/"))]
    if tracked:
        results.append(Result(FAIL, "git tree clean", f"{len(tracked)} modified tracked file(s), e.g. {tracked[0][3:]}",
                              "commit or stash before the run; the run must use committed code"))
    elif untracked:
        results.append(Result(WARN, "git tree clean", f"{len(untracked)} untracked file(s), e.g. {untracked[0]}",
                              "commit or remove them"))
    else:
        results.append(Result(PASS, "git tree clean", "no changes (data/, out/ ignored)"))
    fetched = ""
    if not offline:
        fetch = _run(["git", "fetch", "--quiet", "origin", "main"], timeout=30)
        fetched = "fetched" if fetch.returncode == 0 else "fetch failed, using last known origin/main"
    else:
        fetched = "offline: last known origin/main"
    counts = _run(["git", "rev-list", "--left-right", "--count", "HEAD...origin/main"]).stdout.split()
    head = _run(["git", "rev-parse", "--short", "HEAD"]).stdout.strip()
    if len(counts) == 2:
        ahead, behind = int(counts[0]), int(counts[1])
        if ahead == 0 and behind == 0:
            results.append(Result(PASS, "HEAD == origin/main", f"{head} ({fetched})"))
        else:
            results.append(Result(WARN, "HEAD == origin/main", f"{head}: {ahead} ahead, {behind} behind ({fetched})",
                                  "decide: push (ahead) or git pull --ff-only (behind) BEFORE 09:00, never during"))
    else:
        results.append(Result(WARN, "HEAD == origin/main", "no origin/main", "git fetch origin"))
    tag = _run(["git", "rev-parse", "-q", "--verify", f"refs/tags/{ROLLBACK_TAG}^{{commit}}"]).stdout.strip()
    if not tag:
        results.append(Result(WARN, "rollback tag", f"{ROLLBACK_TAG} missing",
                              f"git fetch origin tag {ROLLBACK_TAG}, or tag the last known-good commit"))
    else:
        where = "local"
        if not offline:
            remote = _run(["git", "ls-remote", "--tags", "origin", ROLLBACK_TAG], timeout=30).stdout.strip()
            where = "local and origin" if remote else "LOCAL ONLY (standby cannot fetch it)"
        status = PASS if where != "LOCAL ONLY (standby cannot fetch it)" else WARN
        results.append(Result(status, "rollback tag", f"{ROLLBACK_TAG} = {tag[:7]} ({where})",
                              "" if status == PASS else f"git push origin {ROLLBACK_TAG} (a human decides)"))
    return results


def _holders(paths: list[Path]) -> list[str]:
    """Other processes with an open file under `paths`, or an auditclue command line."""
    found = []
    prefixes = [str(p.resolve()) for p in paths if p.exists()]
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit() or int(proc.name) in (os.getpid(), os.getppid()):
            continue
        try:
            argv = (proc / "cmdline").read_bytes().split(b"\0")
            words = [w.decode(errors="replace") for w in argv if w]
        except OSError:
            continue
        hit = any("auditclue." in w for w in words) and "preflight" not in " ".join(words)
        if not hit and prefixes:
            try:
                for fd in (proc / "fd").iterdir():
                    target = os.readlink(fd)
                    if any(target.startswith(prefix) for prefix in prefixes):
                        hit = True
                        break
            except OSError:
                pass
        if hit:
            found.append(f"pid {proc.name}: {describe_cmdline(words)}")
    return found


def describe_cmdline(words: list[str]) -> str:
    """The `auditclue.<module> <command> <dataset>` part of a command line (nothing else: no arguments that
    could carry a secret), or the program name."""
    match = re.search(r"auditclue\.[a-z_]+(?: [a-z][a-z-]*){0,2}", " ".join(words))
    return match.group(0) if match else Path(words[0]).name if words else "?"


def check_data(dataset: str, data_root: Path) -> tuple[list[Result], dict]:
    case = data_root / dataset
    out = REPO / "out" / dataset
    results: list[Result] = []
    state = local_state(case, out) if case.exists() else local_state(Path("/nonexistent"), out)
    if state["requests"] == 0 and state["documents"] == 0 and state["accusation_rows"] == 0:
        raw = ", ".join(state["raw"]) or "nothing downloaded yet"
        results.append(Result(PASS, f"data/{dataset} state", f"fresh (no requests, documents or accusations); raw: {raw}"))
    else:
        detail = (f"holding state: {state['units']} units in {state['requests']} requests ({state['entries']} entries), "
                  f"{state['documents']} documents, {state['accusation_rows']} accusation log rows, "
                  f"{state['approval_rows']} approval rows")
        results.append(Result(PASS, f"data/{dataset} state", detail))
    if state["open_intents"]:
        results.append(Result(WARN, "open PBC intents", f"{state['open_intents']} pending intent(s) in pbc.pending.jsonl",
                              "replayed free with the same key on the next run; if stuck: run pbc-resolve (RUNBOOK)"))
    if state["bad_log_lines"] or state["torn_log_tail"]:
        results.append(Result(WARN, "pbc.jsonl integrity",
                              f"{state['bad_log_lines']} unparseable line(s), torn tail={state['torn_log_tail']}",
                              "the gateway repairs a torn tail it can explain; otherwise it refuses to send: inspect"))
    log = case / "state" / "pbc.jsonl"
    if log.is_file():
        with log.open("r") as handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                results.append(Result(PASS, "run lock (pbc.jsonl flock)", "free: no request in flight"))
            except BlockingIOError:
                results.append(Result(WARN, "run lock (pbc.jsonl flock)", "HELD by another process: a request is in flight",
                                      "wait for the batch, or find the process below"))
    holders = _holders([case / "db", case / "state"])
    if holders:
        shown = "; ".join(holders[:3]) + (f"; and {len(holders) - 3} more" if len(holders) > 3 else "")
        results.append(Result(WARN, f"other processes on data/{dataset}", shown,
                              "chDB opens in one process only: stop them (or confirm it is the API server)"))
    else:
        results.append(Result(PASS, f"other processes on data/{dataset}", "none hold the chDB/state directory"))
    return results, state


def _http():
    import httpx

    return httpx.Client(timeout=TIMEOUT, follow_redirects=False)


def check_organiser(values: dict[str, str], dataset: str, local_units: int, standby: bool) -> list[Result]:
    import httpx

    base = (values.get("AUDIT_CLUE_BASE_URL") or "https://audit-clue.exe.xyz").rstrip("/")
    token = values.get("AUDIT_CLUE_TOKEN", "")
    results = []
    url = f"{base}/api/{dataset}/usage"
    try:
        with _http() as client:
            sent = time.time()
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            response = client.get(url, headers=headers)
            received = time.time()
    except httpx.HTTPError as error:
        return [Result(FAIL, "organiser API reachable", f"{base}: {type(error).__name__}",
                       "check Wi-Fi / phone tethering; curl -I " + base)]
    date = response.headers.get("Date")
    if date:
        server = parsedate_to_datetime(date).timestamp()
        results.append(clock_result((sent + received) / 2 - server))
    else:
        results.append(Result(WARN, "clock sync (vs organiser Date)", "no Date header", "check: timedatectl"))
    if standby or not token:
        status = SKIP if standby else FAIL
        results.append(Result(status, f"organiser API /{dataset}/usage", f"reachable (HTTP {response.status_code}); no token",
                              "" if standby else "add AUDIT_CLUE_TOKEN to .env"))
        return results
    if response.status_code == 200:
        try:
            units = response.json().get("transaction_units")
        except ValueError:
            units = None
        if isinstance(units, int):
            results.append(usage_result(units, local_units, dataset))
        else:
            results.append(Result(FAIL, f"organiser API /{dataset}/usage", "200 without transaction_units", "ask on site"))
    elif response.status_code in (401, 403):
        results.append(Result(FAIL, f"organiser API /{dataset}/usage", f"token rejected (HTTP {response.status_code})",
                              "token wrong or expired: get a new one from the organisers"))
    else:
        results.append(Result(FAIL, f"organiser API /{dataset}/usage", f"HTTP {response.status_code}",
                              "retry in a minute; ask on site if it persists"))
    return results


GEMINI = "https://generativelanguage.googleapis.com/v1beta"


def check_gemini(values: dict[str, str]) -> list[Result]:
    import httpx

    from auditclue.config import load_settings

    settings = load_settings()
    configured = [settings.gemini_model, settings.gemini_second_model, *settings.gemini_fallback_models]
    keys = [(name, values.get(name, "")) for name in ("GEMINI_API_KEY", "GEMINI_API_KEY_FALLBACK")]
    results = []
    for name, key in keys:
        if not key:
            continue
        label = f"gemini {name}"
        headers = {"x-goog-api-key": key}
        try:
            with _http() as client:
                models, token = set(), None
                for _ in range(10):
                    params = {"pageSize": 1000, **({"pageToken": token} if token else {})}
                    response = client.get(f"{GEMINI}/models", headers=headers, params=params)
                    if response.status_code != 200:
                        break
                    body = response.json()
                    models |= {m.get("name", "").removeprefix("models/") for m in body.get("models", [])}
                    token = body.get("nextPageToken")
                    if not token:
                        break
                if response.status_code != 200:
                    results.append(Result(FAIL, f"{label} models", f"list models: HTTP {response.status_code}",
                                          "key invalid or API not enabled for its project"))
                    continue
                missing = [m for m in configured if m not in models]
                if missing:
                    results.append(Result(FAIL, f"{label} models", f"not listed for this key: {', '.join(missing)}",
                                          "set GEMINI_MODEL / GEMINI_SECOND_MODEL / GEMINI_FALLBACK_MODELS to listed names"))
                else:
                    results.append(Result(PASS, f"{label} models", f"all {len(configured)} configured models listed"))
                body = {"contents": [{"parts": [{"text": "Reply with the single word OK."}]}],
                        "generationConfig": {"maxOutputTokens": 64}}
                call = client.post(f"{GEMINI}/models/{settings.gemini_model}:generateContent", headers=headers,
                                   json=body, timeout=60.0)
        except httpx.HTTPError as error:
            results.append(Result(FAIL, f"{label}", f"{type(error).__name__}", "check network"))
            continue
        if call.status_code == 200:
            results.append(Result(PASS, f"{label} generate", f"{settings.gemini_model}: 200 (1 tiny call)"))
        elif call.status_code == 429:
            results.append(Result(WARN, f"{label} generate", f"{settings.gemini_model}: 429 rate limit / quota",
                                  "wait and re-run; if it persists, readings move to the other key/fallback models"))
        else:
            results.append(Result(FAIL, f"{label} generate", f"{settings.gemini_model}: HTTP {call.status_code}",
                                  "check the key's project, billing and model access"))
    if not any(key for _, key in keys):
        results.append(Result(FAIL, "gemini", "no key configured", "add GEMINI_API_KEY to .env"))
    return results


def check_tavily(values: dict[str, str]) -> list[Result]:
    if not values.get("TAVILY_API_KEY"):
        return [Result(WARN, "tavily", "no key (no search spent either way)", "add TAVILY_API_KEY if research is used")]
    try:
        socket.getaddrinfo("api.tavily.com", 443)
    except OSError as error:
        return [Result(WARN, "tavily", f"key set; api.tavily.com does not resolve ({type(error).__name__})", "check DNS")]
    return [Result(PASS, "tavily", "key set, api.tavily.com resolves (no search spent)")]


def check_vonage(values: dict[str, str]) -> list[Result]:
    import httpx

    key, secret = values.get("VONAGE_API_KEY", ""), values.get("VONAGE_API_SECRET", "")
    to = values.get("VONAGE_VERIFY_TO", "")
    results = [Result(PASS, "vonage verify number", f"set ({mask_phone(to)})") if to else
               Result(FAIL, "vonage verify number", "VONAGE_VERIFY_TO missing", "add the stage phone, E.164")]
    if not (key and secret):
        results.append(Result(FAIL, "vonage balance", "no key/secret", "add VONAGE_API_KEY / VONAGE_API_SECRET"))
        return results
    url = "https://rest.nexmo.com/account/get-balance"
    try:
        with _http() as client:
            response = client.get(url, auth=(key, secret))
            if response.status_code == 401:  # older accounts accept only query credentials
                response = client.get(url, params={"api_key": key, "api_secret": secret})
    except httpx.HTTPError as error:  # never print the error: its URL may carry the credentials
        results.append(Result(FAIL, "vonage balance", type(error).__name__, "check network"))
        return results
    if response.status_code != 200:
        results.append(Result(FAIL, "vonage balance", f"HTTP {response.status_code}", "check VONAGE_API_KEY/SECRET"))
        return results
    try:
        balance = float(response.json().get("value"))
    except (ValueError, TypeError, AttributeError):
        results.append(Result(WARN, "vonage balance", "200 but no value", "check the dashboard"))
        return results
    status = PASS if balance >= 2 else WARN
    results.append(Result(status, "vonage balance", f"{balance:.2f} EUR (a Verify SMS costs cents)",
                          "" if status == PASS else "top up the Vonage account"))
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dataset", choices=("practice", "final"), default="final")
    parser.add_argument("--offline", action="store_true", help="skip every network check")
    parser.add_argument("--standby", action="store_true", help="laptop #2: the organiser token must be absent")
    args = parser.parse_args(argv)
    from auditclue.config import load_env_file

    load_env_file(REPO / ".env")  # task 56: the AUDIT_CLUE_* overrides of .env, unless the shell sets them

    data_root = Path(os.environ.get("AUDIT_CLUE_DATA_DIR") or REPO / "data")
    values, env_file = _env_values()
    print(f"preflight {datetime.now().astimezone():%a %d %b %H:%M:%S %Z} on {platform.node()}: dataset "
          f"{args.dataset}, {'offline' if args.offline else 'network'}, {'standby' if args.standby else 'operator'}")
    results: list[Result] = []
    results += check_tools()
    results += check_chdb()
    results += check_resources(data_root)
    results += check_env(values, standby=args.standby, env_file_present=env_file)
    results.append(token_expiry_result("" if args.standby else values.get("AUDIT_CLUE_TOKEN", ""), datetime.now(UTC)))
    data_results, state = check_data(args.dataset, data_root)
    if args.offline:
        results.append(Result(SKIP, "network checks", "--offline: organiser, Gemini, Tavily, Vonage, clock"))
    else:
        results += check_organiser(values, args.dataset, state["units"], args.standby)
        results += check_gemini(values)
        results += check_tavily(values)
        results += check_vonage(values)
    results += check_git(args.offline)
    results += data_results
    print(render(results))
    return exit_code(results)


if __name__ == "__main__":
    sys.exit(main())
