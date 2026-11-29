"""Task 65: the operator agent's hands - an MCP server (stdio) over the Audit Clue CLI.

Start: `uv run python -m auditclue.mcp_server` (Claude Code starts it from the repo's `.mcp.json`).

Every tool is a thin wrapper: it shells out to `python -m auditclue.run ...` with non-interactive flags, or reads the
files the loop writes (out/<dataset>/snapshot.json, cases.txt, plan.txt, alerts.jsonl, data/<dataset>/state/...).
No tool opens the database while the loop holds it (ingest, opening and plan refuse while a loop is alive). Every
result is JSON with a short human-readable `summary`; long output is cut and the full text saved under
out/<dataset>/agent_output/. Secrets (the organiser token, Gemini/Vonage/Tavily keys, the UI token) never appear in
a result or a log line: every output is scrubbed of their values.

Every call is appended to out/<dataset>/agent_actions.jsonl (tool, arguments, result summary, human_said); every
call that changes something is also mirrored as an operator note (`tell <dataset> note`), so the board shows what
the agent is doing.

NOT provided, by design: approve, reject, authorise, the SMS code (OTP), promote, revoke a promotion, editing the
approvals file. Those are the human's, in the browser. On final, starting the loop, resuming buying, a targeted
request, a resend, a withdrawal and mark-not-sent need `human_said`: the human's own words, logged as a note.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from auditclue.config import DATASETS, REPO_ROOT, case_dir, load_settings

MAX_TEXT = 4000  # characters of command output returned inline; the rest is in the saved file
ACTIONS_LOG = "agent_actions.jsonl"
LOOP_PID_FILE = "mcp_loop.json"
SETTINGS = ("AUDIT_CLUE_LEDGER_COLUMNS", "AUDIT_CLUE_DATE_ORDER", "AUDIT_CLUE_DECIMAL", "AUDIT_CLUE_AMOUNT_SIGNS",
            "AUDIT_CLUE_REGISTER_COLUMNS", "AUDIT_CLUE_LLM_MAX_ATTEMPTS", "AUDIT_CLUE_LLM_WORKERS")
SECRET_NAMES = ("AUDIT_CLUE_TOKEN", "GEMINI_API_KEY", "GEMINI_API_KEY_FALLBACK", "TAVILY_API_KEY", "VONAGE_API_KEY",
                "VONAGE_API_SECRET", "VONAGE_VERIFY_TO", "AUDITCLUE_UI_TOKEN", "GRADIUM_API_KEY")
BACKUP_TARGET = "AUDIT_CLUE_BACKUP_TARGET"
HUMAN_MIN = 8  # characters of the human's words, at least

INSTRUCTIONS = """Audit Clue operator tools. You (the agent) run the pipeline; the human watches the board in the
browser and does every human-only step there: approve or reject a finding, enter the SMS code, authorise, promote a
candidate, revoke a promotion. No tool here can do those, by design, and none edits the approvals file.
Day order: preflight -> download -> ingest (on a stop: show the human the candidates; apply_ingest_setting needs the
human's words unless the value is marked recommended) -> opening -> plan -> start_loop (final: human_said must name
the cap and the sweep budget) -> status/alerts/loop_log while it runs -> tell_* to steer it -> stop_loop after 14:00.
Brief the human on a case with brief_case or get_case. Every call is logged to out/<dataset>/agent_actions.jsonl and
shown on the board as an operator note. human_said is always the human's own words, never yours."""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class ToolError(Exception):
    """A refusal or a failure the agent can act on (the message says what to do)."""


LEDGER_MEANINGS = {"entry_number", "posting_date", "account", "memo", "source", "debit", "credit", "amount", "side",
                   "preparer", "preparer_id", "approver", "approver_id", "document_number", "line", "line_id",
                   "parent_line_id", "status", "company", "company_code"}
REGISTER_ROLES = {"delegations": {"grantee", "grantor", "start", "end"},
                  "disclosures": {"employee", "filed", "party", "party_id"}}
ENUMS = {"AUDIT_CLUE_DATE_ORDER": ("dmy", "mdy"), "AUDIT_CLUE_DECIMAL": (".", ","),
         "AUDIT_CLUE_AMOUNT_SIGNS": ("as_written", "credits_negative", "signed")}
HEADER = re.compile(r"[^\x00-\x1f\x7f-\x9f\u2028\u2029'\"\\$`]{0,80}")


def check_setting(setting: str, value: Any) -> str:
    """The value of one ingest setting by its grammar (review gemreview4: nothing that could become a second .env line
    or another key). Returns the canonical one-line text."""
    value = str(value)
    if len(value) > 2000 or any(ord(c) < 32 or 0x7f <= ord(c) <= 0x9f or c in "\u2028\u2029" for c in value):
        raise ToolError("the value must be one printable line")
    if setting in ENUMS:
        if value not in ENUMS[setting]:
            raise ToolError(f"{setting} is one of {', '.join(ENUMS[setting])}")
        return value
    if setting in ("AUDIT_CLUE_LLM_MAX_ATTEMPTS", "AUDIT_CLUE_LLM_WORKERS"):
        if not re.fullmatch(r"[1-9]\d?", value):
            raise ToolError(f"{setting} is a whole number from 1 to 99")
        return value
    try:
        given = json.loads(value)
    except ValueError:
        raise ToolError(f"{setting} is a JSON object") from None
    if not isinstance(given, dict):
        raise ToolError(f"{setting} is a JSON object")
    if setting == "AUDIT_CLUE_LEDGER_COLUMNS":
        maps = {"": given}
        allowed = {"": LEDGER_MEANINGS}
    else:  # AUDIT_CLUE_REGISTER_COLUMNS
        if not all(isinstance(v, dict) for v in given.values()):
            raise ToolError(f"{setting} maps a register to {{role: column}}")
        maps, allowed = given, REGISTER_ROLES
    for name, columns in maps.items():
        if name not in allowed:
            raise ToolError(f"unknown register {name!r} (one of {', '.join(sorted(allowed))})")
        for key, header in columns.items():
            if key not in allowed[name]:
                raise ToolError(f"unknown {'meaning' if name == '' else 'role'} {key!r}")
            if header is not None and not (isinstance(header, str) and HEADER.fullmatch(header)):
                raise ToolError(f"the column name for {key!r} must be plain text (no quotes, $ or control characters)")
    return json.dumps(given, ensure_ascii=False)


def said_number(said: str, word: str) -> int | None:
    """The whole number the human's words give after `word` ("cap 60", "sweep budget: 12", "cover = 4"); a number
    that is part of a decimal or a time does not count."""
    match = re.search(rf"\b{word}\w*(?:\s+budget)?\s*(?:of|is|=|:)?\s*(\d+)(?![\d.,:]\d)", said, re.IGNORECASE)
    return int(match.group(1)) if match else None


class Ops:
    """The tools as plain methods (the MCP layer below only registers them). `workdir` holds out/ and is the
    commands' working directory; `env_file` is the .env that settings are written to and secrets read from."""

    def __init__(self, workdir: Path | None = None, env_file: Path | None = None, python: str | None = None,
                 timeout_scale: float = 1.0) -> None:
        self.workdir = Path(workdir or os.environ.get("AUDITCLUE_MCP_WORKDIR") or REPO_ROOT).resolve()
        self.env_file = Path(env_file or os.environ.get("AUDITCLUE_MCP_ENV_FILE") or REPO_ROOT / ".env")
        self.python = python or sys.executable
        self.timeout_scale = timeout_scale

    # ------------------------------------------------------------ plumbing

    def out_dir(self, dataset: str) -> Path:
        return self.workdir / "out" / dataset

    def state_dir(self, dataset: str) -> Path:
        return case_dir(dataset) / "state"

    def secrets(self) -> list[str]:
        values = set()
        try:
            s = load_settings(self.env_file)
            values |= {s.token, s.tavily_key, s.ui_token, s.vonage_api_key, s.vonage_api_secret, s.vonage_verify_to,
                       *s.gemini_keys}
        except Exception:  # noqa: BLE001 - a broken .env: scrub what the environment has
            pass
        values |= {os.environ.get(name, "") for name in SECRET_NAMES}
        try:  # review gemreview4: every *_KEY / *_SECRET / *_TOKEN / *_PASSWORD of .env and of the environment
            from dotenv import dotenv_values

            for source in (dotenv_values(self.env_file), os.environ):
                values |= {v for k, v in source.items() if v and re.search(r"(KEY|SECRET|TOKEN|PASSWORD|VERIFY_TO)$", k)}
        except Exception:  # noqa: BLE001
            pass
        try:  # task 67
            from auditclue.voice import gradium_key

            values.add(gradium_key(self.env_file))
        except Exception:  # noqa: BLE001
            pass
        return sorted((v for v in values if v and len(v) >= 6), key=len, reverse=True)

    def scrub(self, value: Any) -> Any:
        if isinstance(value, str):
            for secret in self.secrets():
                value = value.replace(secret, "[secret]")
            return value
        if isinstance(value, dict):
            return {k: self.scrub(v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return [self.scrub(v) for v in value]
        return value

    def _env(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join([str(REPO_ROOT), *filter(None, [env.get("PYTHONPATH")])])
        env["PYTHONUNBUFFERED"] = "1"
        for name, value in (extra or {}).items():  # internal only: the ingest settings, never from a tool argument
            if name not in SETTINGS:
                raise ToolError(f"{name} cannot be set for a command")
            env[name] = value
        return env

    def _save(self, dataset: str, tool: str, text: str) -> Path:
        folder = self.out_dir(dataset) / "agent_output"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%S')}-{tool}.txt"
        path.write_text(text, encoding="utf-8")
        return path

    def cut(self, dataset: str, tool: str, text: str, limit: int = MAX_TEXT) -> dict:
        text = self.scrub(text or "")
        if len(text) <= limit:
            return {"text": text, "truncated": False}
        path = self._save(dataset, tool, text)
        return {"text": text[-limit:], "truncated": True, "full_output": str(path),
                "note": f"last {limit} of {len(text)} characters; the full output is in {path}"}

    def cli(self, dataset: str, tool: str, args: list[str], *, timeout: float = 120,
            extra_env: dict[str, str] | None = None, module: str = "auditclue.run") -> dict:
        command = [self.python, "-m", module, *args] if module else [self.python, *args]
        try:
            proc = subprocess.run(command, cwd=self.workdir, env=self._env(extra_env), stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=timeout * self.timeout_scale)
        except subprocess.TimeoutExpired as exc:
            out = (exc.stdout or "") if isinstance(exc.stdout, str) else (exc.stdout or b"").decode(errors="replace")
            raise ToolError(f"`{' '.join(args[:3])}` did not finish within {timeout:g} s; output so far: "
                            f"{self.scrub(out)[-500:]}") from None
        output = (proc.stdout or "") + (("\n[stderr]\n" + proc.stderr) if proc.stderr.strip() else "")
        return {"exit_code": proc.returncode, "command": "python -m " + " ".join([module, *args]) if module else
                " ".join(args), **self.cut(dataset, tool, output)}

    @staticmethod
    def not_available(result: dict) -> bool:
        text = result.get("text") or ""
        return result.get("exit_code") == 2 and ("invalid choice" in text or "unrecognized arguments" in text)

    @staticmethod
    def check_dataset(dataset: str) -> None:
        if dataset not in DATASETS:
            raise ToolError(f"dataset must be one of {', '.join(DATASETS)}")

    @staticmethod
    def need_human(human_said: str | None, what: str) -> str:
        said = " ".join(str(human_said or "").split())
        if len(said) < HUMAN_MIN:
            raise ToolError(f"{what} needs human_said: the human's own words of instruction (quote them; at least "
                            f"{HUMAN_MIN} characters). Ask the human; do not write them yourself.")
        return said

    def note(self, dataset: str, text: str) -> str:
        """Mirror on the board (`tell <dataset> note`). Returns what happened, never raises."""
        text = " ".join(self.scrub(text).split())
        # no absolute path on the board: the export refuses a snapshot carrying one (a note is in snapshot.notes)
        text = text.replace(str(self.workdir) + os.sep, "")
        text = re.sub(r"(?<![\w.])(?:/[^\s/]+)+/([^\s/]+)", r"\1", text)[:480]
        try:
            from auditclue import serve

            if "note" not in serve.COMMANDS:
                return "note: not available yet (tell note is Task 64's)"
            serve.tell(dataset, "note", text=text, by="agent")
            return "noted"
        except Exception as exc:  # noqa: BLE001
            return f"note failed: {type(exc).__name__}"

    def log_action(self, dataset: str, tool: str, arguments: dict, result: dict, human_said: str | None,
                   mirror: bool) -> None:
        if dataset not in DATASETS:
            return
        row = {"at": _now(), "tool": tool, "arguments": self.scrub({k: v for k, v in arguments.items()
                                                                     if k != "human_said"}),
               "human_said": self.scrub(human_said) if human_said else None, "ok": result.get("ok", True),
               "summary": self.scrub(str(result.get("summary") or ""))[:500]}
        if mirror:
            text = f"agent {tool}: {row['summary']}" + (f" (human said: {row['human_said']})" if human_said else "")
            row["note"] = self.note(dataset, text[:480])
        folder = self.out_dir(dataset)
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / ACTIONS_LOG).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    # ------------------------------------------------------------ the loop process

    @staticmethod
    def _alive(pid: Any) -> bool:
        try:
            pid = int(pid)
            os.kill(pid, 0)
        except (TypeError, ValueError, ProcessLookupError, PermissionError, OSError):
            return False
        try:
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
            stat = Path(f"/proc/{pid}/stat").read_text()
            if stat.split(") ", 1)[-1].startswith("Z"):
                return False
        except OSError:
            return True
        return "auditclue.run" in cmdline

    def loop_pid(self, dataset: str) -> int | None:
        for name in (LOOP_PID_FILE, "loop.json"):
            try:
                pid = json.loads((self.state_dir(dataset) / name).read_text(encoding="utf-8")).get("pid")
            except (OSError, ValueError, AttributeError):
                continue
            if self._alive(pid):
                return int(pid)
        return None

    def refuse_if_loop(self, dataset: str, what: str) -> None:
        pid = self.loop_pid(dataset)
        if pid is not None:
            raise ToolError(f"the loop (pid {pid}) holds the database: {what} would wait for it. Read "
                            f"out/{dataset}/cases.txt or plan.txt (planned_batch, list_cases) or use tell_*.")

    def _read_json(self, path: Path) -> Any:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    # ------------------------------------------------------------ status and alerts

    def status(self, dataset: str) -> dict:
        self.check_dataset(dataset)
        result = self.cli(dataset, "status", ["status", dataset, "--json", "--export-dir",
                                              str(self.out_dir(dataset))], timeout=60, )
        if not self.not_available(result) and result["exit_code"] == 0:
            try:
                text = Path(result["full_output"]).read_text(encoding="utf-8") if result.get("truncated") \
                    else result["text"]
                report = json.loads(self.scrub(text).split("\n[stderr]\n")[0])
            except ValueError:
                report = None
            if isinstance(report, dict):
                return {"summary": self._status_line(report), "status": report}
        # the fallback (before `run status` exists): what the files say
        pid = self.loop_pid(dataset)
        snap = self._read_json(self.out_dir(dataset) / "snapshot.json") or {}
        counts: dict[str, int] = {}
        for f in snap.get("findings") or []:
            counts[f.get("external_status") or "?"] = counts.get(f.get("external_status") or "?", 0) + 1
        stop = self._read_json(self.state_dir(dataset) / "ingest_stop.json")
        report = {"source": "files (run status not available yet)", "loop_alive": pid is not None, "loop_pid": pid,
                  "budget": snap.get("budget"), "step": snap.get("step"), "findings": counts,
                  "candidates": len(snap.get("candidates") or []), "ingest_stop": stop,
                  "log_tail": self._tail(self.out_dir(dataset) / "loop.log", 8)}
        return {"summary": f"loop {'alive (pid %s)' % pid if pid else 'not running'}; step {snap.get('step')}; "
                           f"budget {snap.get('budget')}; findings {counts}", "status": report}

    @staticmethod
    def _status_line(report: dict) -> str:
        parts = []
        for key in ("phase", "loop", "units", "cases", "alerts"):
            if key in report:
                value = report[key]
                parts.append(f"{key}: {json.dumps(value, ensure_ascii=False)[:160]}")
        return "; ".join(parts) or json.dumps(report)[:400]

    def alerts(self, dataset: str, open_only: bool = True) -> dict:
        self.check_dataset(dataset)
        rows = None
        status = self.status(dataset).get("status") or {}
        if isinstance(status.get("alerts"), list):
            rows = status["alerts"]
        if rows is None:  # no status: replay state/alerts.jsonl (raise / resolve rows)
            path = self.state_dir(dataset) / "alerts.jsonl"
            if not path.is_file():
                return {"summary": "no alerts file yet", "alerts": []}
            open_: dict[str, dict] = {}
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("type") == "raise":
                    open_[row.get("id")] = row
                elif row.get("type") == "resolve":
                    open_.pop(row.get("id"), None)
            rows = list(open_.values())
        if open_only:
            rows = [a for a in rows if not a.get("acked_at") and a.get("state", "open") != "closed"]
        return {"summary": f"{len(rows)} alert(s){' not acknowledged' if open_only else ''}: " +
                           "; ".join(str(a.get("text") or a.get("message") or a.get("id"))[:100] for a in rows[:5]),
                "alerts": rows}

    def ack_alert(self, dataset: str, alert_id: str) -> dict:
        self.check_dataset(dataset)
        result = self.cli(dataset, "ack_alert", ["tell", dataset, "ack", alert_id])
        if self.not_available(result):
            return {"ok": False, "summary": "not available yet: `tell ack` is Task 64's", "result": result}
        return {"ok": result["exit_code"] == 0, "summary": result["text"].strip()[:300], "result": result}

    # ------------------------------------------------------------ before the loop

    def preflight(self, dataset: str, offline: bool = False) -> dict:
        self.check_dataset(dataset)
        args = [str(REPO_ROOT / "scripts" / "preflight.py"), "--dataset", dataset] + (["--offline"] if offline else [])
        result = self.cli(dataset, "preflight", args, timeout=300, module="")
        text = result["text"]
        fails = [line for line in text.splitlines() if "FAIL" in line]
        warns = [line for line in text.splitlines() if "WARN" in line]
        return {"ok": result["exit_code"] == 0, "summary": f"preflight exit {result['exit_code']}: {len(fails)} FAIL, "
                f"{len(warns)} WARN" + (f"; first FAIL: {fails[0].strip()[:200]}" if fails else ""),
                "fail": fails, "warn": warns, "result": result}

    def download(self, dataset: str) -> dict:
        """The organisers' download lines (RUNBOOK section 2): ledger and records into data/<dataset>/raw."""
        import httpx

        self.check_dataset(dataset)
        settings = load_settings(self.env_file)
        if not settings.token:
            raise ToolError("no AUDIT_CLUE_TOKEN in .env: the downloads need the organiser token")
        raw = case_dir(dataset) / "raw"
        got = []
        for what in ("ledger", "records"):
            url = f"{settings.base_url.rstrip('/')}/api/{dataset}/downloads/{what}"
            with httpx.Client(timeout=600, follow_redirects=True) as client:
                response = client.get(url, headers={"Authorization": f"Bearer {settings.token}"})
            if response.status_code != 200:
                raise ToolError(f"download {what}: HTTP {response.status_code}")
            disposition = response.headers.get("content-disposition", "")
            match = re.search(r'filename="?([^";]+)"?', disposition)
            name = Path(match.group(1)).name if match else {"ledger": "ledger.csv.gz", "records": "records.zip"}[what]
            (raw / name).write_bytes(response.content)
            got.append({"file": name, "bytes": len(response.content)})
        names = sorted(p.name for p in raw.iterdir())
        ok = any(n.startswith("ledger.csv") for n in names) and "records.zip" in names
        return {"ok": ok, "summary": f"downloaded {', '.join(g['file'] for g in got)} into data/{dataset}/raw" +
                ("" if ok else f"; needs ledger.csv(.gz) and records.zip, have {names}: rename"),
                "files": got, "raw": names}

    def ingest(self, dataset: str) -> dict:
        return self._ingest(dataset)

    def _ingest(self, dataset: str, extra_env: dict[str, str] | None = None) -> dict:
        """`extra_env`: only apply_ingest_setting's one allow-listed setting (never reachable from a tool)."""
        self.check_dataset(dataset)
        self.refuse_if_loop(dataset, "ingest")
        stop_file = self.state_dir(dataset) / "ingest_stop.json"
        result = self.cli(dataset, "ingest", ["ingest", dataset], timeout=1800, extra_env=extra_env)
        if result["exit_code"] != 0:
            stop = self._read_json(stop_file)
            return {"ok": False, "summary": "ingest stopped: " + (json.dumps(stop, ensure_ascii=False)[:400] if stop
                                                                   else result["text"].strip()[-300:]),
                    "stop": stop, "result": result,
                    "next": "show the human the stop and its candidates; apply_ingest_setting with their words "
                            "(or the value the stop marks recommended)"}
        summary = (self._read_json(self.state_dir(dataset) / "ingest_summary.json") or {}).get("ledger") or {}
        keys = ("date_format", "date_evidence", "decimal", "decimal_evidence", "sign_convention", "sign_evidence",
                "absent", "ignored")
        detected = {k: summary.get(k) for k in keys}
        return {"ok": True, "summary": f"ingest done; dates {detected['date_format']}, decimal {detected['decimal']}, "
                f"signs {detected['sign_convention']} - read these to the human", "detected": detected,
                "result": result}

    def apply_ingest_setting(self, dataset: str, setting: str, value: str, human_said: str | None = None) -> dict:
        self.check_dataset(dataset)
        if setting not in SETTINGS:
            raise ToolError(f"only these settings can be written: {', '.join(SETTINGS)} (never a secret)")
        value = check_setting(setting, value)
        stop = self._read_json(self.state_dir(dataset) / "ingest_stop.json") or {}
        recommended = stop.get("setting") == setting and stop.get("recommended") is not None \
            and str(stop.get("recommended")) == value
        said = human_said if recommended and not human_said else self.need_human(
            human_said, f"{setting}={value} (not the value the stop recommends)")
        self.refuse_if_loop(dataset, "a re-ingest")
        line = f"{setting}='{value}'" if any(c in value for c in " {\"#$") else f"{setting}={value}"
        if len(line.splitlines()) != 1 or len(f"{line}\n".splitlines()) != 1:  # one line, whatever the reader
            raise ToolError("the value must be one line")
        lines = self.env_file.read_text(encoding="utf-8").splitlines() if self.env_file.is_file() else []
        kept = [ln for ln in lines if not re.match(rf"\s*(export\s+)?{re.escape(setting)}\s*=", ln)]
        self.env_file.write_text("\n".join([*kept, line]) + "\n", encoding="utf-8")
        os.environ.pop(setting, None)  # the .env value is the one; this process passes it on below
        if setting == "AUDIT_CLUE_REGISTER_COLUMNS":
            result = self.cli(dataset, "accept_setting", ["accept-setting", dataset, setting],
                              extra_env={setting: value})
            return {"ok": result["exit_code"] == 0, "summary": f"wrote {setting} to .env and recorded it "
                    "(accept-setting); restart the loop for it to count" + ("" if recommended else
                                                                           f" (human said: {said})"),
                    "result": result, "recommended": recommended}
        out = self._ingest(dataset, extra_env={setting: value})
        out["summary"] = f"wrote {setting} to .env ({'recommended by the stop' if recommended else 'human said: ' + said}); " \
                         + out["summary"]
        out["recommended"] = recommended
        return out

    def opening(self, dataset: str) -> dict:
        self.check_dataset(dataset)
        self.refuse_if_loop(dataset, "opening")
        result = self.cli(dataset, "opening", ["opening", dataset], timeout=1200)
        path = self.state_dir(dataset) / "opening.md"
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        cut = self.cut(dataset, "opening-report", text, 6000)
        return {"ok": result["exit_code"] == 0, "summary": f"opening report in {path} ({len(text)} characters); "
                "read it with the team (each part ends in '-> ...')", "report": cut, "path": str(path),
                "result": {k: v for k, v in result.items() if k != "text"} | {"text": result["text"][-800:]}}

    def plan(self, dataset: str, n: int = 40, sweep_budget: int = 0, batch: int = 10, probe: bool = True) -> dict:
        self.check_dataset(dataset)
        self.refuse_if_loop(dataset, "plan")
        args = ["plan", dataset, "--strategy", "utility", "--n", str(int(n)), "--batch", str(int(batch)),
                "--people", "--show-skipped", "--sweep-budget", str(int(sweep_budget))] + (["--probe"] if probe else [])
        result = self.cli(dataset, "plan", args, timeout=1800)
        path = self.out_dir(dataset) / "plan-preview.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        if result.get("truncated"):
            path.write_text(Path(result["full_output"]).read_text(encoding="utf-8"), encoding="utf-8")
        else:
            path.write_text(result["text"], encoding="utf-8")
        return {"ok": result["exit_code"] == 0, "summary": f"plan of {n} (buys nothing) in {path}", "path": str(path),
                "result": result}

    def planned_batch(self, dataset: str) -> dict:
        self.check_dataset(dataset)
        path = self.out_dir(dataset) / "plan.txt"
        if not path.is_file():
            return {"ok": False, "summary": f"no {path}: the loop writes it at every export"}
        text = path.read_text(encoding="utf-8")
        return {"summary": f"the next batch as the loop planned it ({path}, "
                           f"{datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat(timespec='seconds')})",
                "plan": self.cut(dataset, "planned_batch", text, 6000)}

    # ------------------------------------------------------------ the loop

    def start_loop(self, dataset: str, unit_cap: int, sweep_budget: int, human_said: str | None = None,
                   probe: bool = True, batch: int = 10, cover_budget: int | None = None,
                   rest_budget: int | None = None, accept_offline_approval: bool = False, no_llm: bool = False,
                   no_buy: bool = False) -> dict:
        self.check_dataset(dataset)
        said = None
        if dataset == "final":
            said = self.need_human(human_said, "starting the loop on final")
            named = {"cap": unit_cap, "sweep": sweep_budget, "cover": cover_budget, "rest": rest_budget}
            wrong = [f"{word} {int(value)}" for word, value in named.items()
                     if value is not None and said_number(said, word) != int(value)]
            if wrong:
                raise ToolError(f"human_said must say, in the human's words, {', '.join(wrong)} (the form "
                                "'cap N, sweep M'; also 'cover N' / 'rest N' when those are given)")
            if accept_offline_approval and not re.search(r"\boffline\b", said, re.IGNORECASE):
                raise ToolError("accept_offline_approval on final needs the human's words saying offline approval "
                                "(a team decision: Vonage is down)")
        elif human_said:
            said = " ".join(human_said.split())
        pid = self.loop_pid(dataset)
        if pid is not None:
            raise ToolError(f"a loop is already alive (pid {pid}); one loop per dataset. loop_log shows it; "
                            "tell_* steers it")
        out = self.out_dir(dataset)
        out.mkdir(parents=True, exist_ok=True)
        args = ["run", dataset, "--unit-cap", str(int(unit_cap)), "--batch", str(int(batch)), "--sweep-budget",
                str(int(sweep_budget)), "--serve", "--send-approved", "--approvals", str(out / "approvals.jsonl"),
                "--export-dir", str(out)]
        args += ["--probe"] if probe else []
        args += ["--cover-budget", str(int(cover_budget))] if cover_budget is not None else []
        args += ["--rest-budget", str(int(rest_budget))] if rest_budget is not None else []
        args += ["--accept-offline-approval"] if accept_offline_approval else []
        args += ["--no-llm"] if no_llm else []
        args += ["--no-buy"] if no_buy else []
        if dataset == "final":
            args += ["--allow-final", "--confirm", "--confirm-dataset", "final"]
        log_path = out / "loop.log"
        with log_path.open("ab") as log:
            log.write(f"\n# {_now()} started by the MCP server: python -m auditclue.run {' '.join(args)}\n".encode())
            log.flush()
            proc = subprocess.Popen([self.python, "-m", "auditclue.run", *args], cwd=self.workdir, env=self._env(),
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                    start_new_session=True)
        (self.state_dir(dataset) / LOOP_PID_FILE).write_text(json.dumps(
            {"pid": proc.pid, "at": _now(), "args": args, "log": str(log_path), "human_said": said}) + "\n",
            encoding="utf-8")
        time.sleep(3)
        if proc.poll() is not None:
            return {"ok": False, "summary": f"the loop exited at once (exit {proc.returncode}): "
                    + " | ".join(self._tail(log_path, 4)), "log_tail": self._tail(log_path, 30), "pid": proc.pid}
        return {"ok": True, "summary": f"loop started (pid {proc.pid}, cap {unit_cap}, sweep {sweep_budget}, batch "
                f"{batch}); it rebuilds and exports first (minutes). Log: {log_path}", "pid": proc.pid,
                "command": "python -m auditclue.run " + " ".join(args), "log": str(log_path)}

    def _tail(self, path: Path, lines: int) -> list[str]:
        try:
            with path.open("rb") as handle:
                handle.seek(0, 2)
                size = handle.tell()
                handle.seek(max(0, size - 200_000))
                text = handle.read().decode("utf-8", errors="replace")
        except OSError:
            return []
        return [self.scrub(line) for line in text.splitlines()[-int(lines):]]

    def loop_log(self, dataset: str, lines: int = 60) -> dict:
        self.check_dataset(dataset)
        lines = max(1, min(int(lines), 400))
        tail = self._tail(self.out_dir(dataset) / "loop.log", lines)
        pid = self.loop_pid(dataset)
        return {"summary": f"loop {'alive (pid %s)' % pid if pid else 'not running'}; last {len(tail)} log lines",
                "alive": pid is not None, "lines": tail}

    def stop_loop(self, dataset: str, wait_s: float = 180) -> dict:
        self.check_dataset(dataset)
        pid = self.loop_pid(dataset)
        if pid is None:
            return {"ok": True, "summary": "no loop is running"}
        os.kill(pid, signal.SIGINT)
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline and self._alive(pid):
            time.sleep(0.5)
            try:
                os.waitpid(pid, os.WNOHANG)  # our own child: reap it
            except ChildProcessError:
                pass
        alive = self._alive(pid)
        tail = self._tail(self.out_dir(dataset) / "loop.log", 12)
        return {"ok": not alive, "summary": (f"loop (pid {pid}) still running after {wait_s:g} s (a send or a "
                                             f"batch is finishing); call stop_loop again") if alive else
                f"loop (pid {pid}) stopped cleanly after SIGINT", "log_tail": tail}

    # ------------------------------------------------------------ tell

    def _tell(self, dataset: str, tool: str, args: list[str]) -> dict:
        self.check_dataset(dataset)
        result = self.cli(dataset, tool, ["tell", dataset, *args])
        if self.not_available(result):
            return {"ok": False, "summary": f"not available yet: `tell {args[0]}`", "result": result}
        alive = self.loop_pid(dataset) is not None
        text = result["text"].strip()
        return {"ok": result["exit_code"] == 0, "summary": text[:300] + ("" if alive else
                " (no loop is running: it is done when the loop starts)"), "loop_alive": alive, "result": result}

    def tell_note(self, dataset: str, text: str) -> dict:
        return self._tell(dataset, "tell_note", ["note", " ".join(str(text).split())[:480], "--by", "agent"])

    def tell_export(self, dataset: str) -> dict:
        return self._tell(dataset, "tell_export", ["export"])

    def tell_stop_buying(self, dataset: str) -> dict:
        return self._tell(dataset, "tell_stop_buying", ["stop-buying"])

    def tell_resume_buying(self, dataset: str, human_said: str | None = None, unit_cap: int | None = None,
                           sweep_budget: int | None = None) -> dict:
        self.need_human(human_said, "resuming buying (a team decision)")
        args = ["resume-buying"]
        args += ["--unit-cap", str(int(unit_cap))] if unit_cap is not None else []
        args += ["--sweep-budget", str(int(sweep_budget))] if sweep_budget is not None else []
        return self._tell(dataset, "tell_resume_buying", args)

    def tell_request_entry(self, dataset: str, entry_id: str, reason: str, human_said: str | None = None) -> dict:
        if dataset == "final":
            self.need_human(human_said, "a targeted request on final")
        if len(" ".join(str(reason).split())) < 10:
            raise ToolError("a targeted request needs a written reason (10+ characters)")
        return self._tell(dataset, "tell_request_entry", ["request", entry_id, "--reason", " ".join(reason.split())])

    def tell_unpause(self, dataset: str, key: str) -> dict:
        return self._tell(dataset, "tell_unpause", ["unpause", key])

    def tell_resend(self, dataset: str, person: str, human_said: str | None = None) -> dict:
        self.need_human(human_said, "a resend after --mark-not-sent")
        return self._tell(dataset, "tell_resend", ["resend", person])

    # ------------------------------------------------------------ cases (files only)

    def served(self, dataset: str) -> dict:
        """The snapshot as the API serves it (with the approvals overlay: review, authorisation), from the export
        dir only; the approvals file is only read."""
        from fastapi.testclient import TestClient

        from auditclue.api import create_app
        from auditclue.config import Settings

        out = self.out_dir(dataset)
        if not (out / "snapshot.json").is_file():
            raise ToolError(f"no {out}/snapshot.json yet: the loop (or `export`) writes it")
        import logging

        api_log = logging.getLogger("auditclue.api")
        level, api_log.level = api_log.level, logging.ERROR  # "serving WITHOUT AUTHENTICATION": nothing is served here
        try:
            app = create_app(out, settings=Settings(token="", gemini_keys=[]), no_auth=True, briefing_llm=False)
        finally:
            api_log.setLevel(level)
        response = TestClient(app, base_url="http://127.0.0.1").get("/snapshot")
        if response.status_code != 200:
            raise ToolError(f"the snapshot cannot be read: {response.json().get('error', {}).get('message')}")
        return response.json()

    def list_cases(self, dataset: str, status: str | None = None) -> dict:
        from auditclue.briefing import deterministic

        self.check_dataset(dataset)
        snap = self.served(dataset)
        keys = [("F", f["finding_id"], None) for f in snap.get("findings") or []]
        keys += [("C", c["hypothesis_id"], c["person_id"]) for c in snap.get("candidates") or []]
        if status in ("open", "held", "cleared"):
            ranked = sorted(snap.get("hypotheses") or [], key=lambda h: h.get("rank") or 10**9)
            keys += [("H", h["hypothesis_id"], None) for h in ranked[:60]
                     if not any(k[1] == h["hypothesis_id"] for k in keys)]
        rows = []
        for _, key, person in keys:
            det = deterministic(snap, key, person)
            if status and det["status"] != status:
                continue
            st = det["state"]
            rows.append({"hypothesis_id": det["hypothesis_id"], "person_id": det["person_id"], "name": det["name"],
                         "role": det["role"], "status": det["status"], "scheme": det["scheme"],
                         "amount": det["scale"].get("amount"), "band": det["scale"].get("band"),
                         "review": (st.get("review") or {}).get("decision"),
                         "authorized": bool(st.get("authorization")), "accusation": st.get("accusation_status"),
                         "send_blocked": bool(st.get("send_blocked")), "review_notes": len(det["review_notes"])})
        counts: dict[str, int] = {}
        for r in rows:
            counts[r["status"]] = counts.get(r["status"], 0) + 1
        return {"summary": f"{len(rows)} case(s): " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items())),
                "cases": rows[:200], "run_id": snap.get("run_id"), "step": snap.get("step")}

    def get_case(self, dataset: str, hypothesis_or_person: str) -> dict:
        from auditclue.briefing import deterministic

        self.check_dataset(dataset)
        try:
            det = deterministic(self.served(dataset), hypothesis_or_person)
        except KeyError:
            raise ToolError(f"no case for {hypothesis_or_person!r} (a hypothesis H-..., finding F-..., person p-... "
                            "or employee number)") from None
        return {"summary": f"{det['name']} ({det['person_id']}, {det['role']}): {det['status']}. {det['alleged']}",
                "case": det}

    def brief_case(self, dataset: str, hypothesis_or_person: str, ai: bool = True) -> dict:
        from auditclue.briefing import Briefer, gemini_llm

        self.check_dataset(dataset)
        snap = self.served(dataset)
        llm = gemini_llm(load_settings(self.env_file)) if ai else None
        try:
            brief = Briefer(self.out_dir(dataset), llm=llm).brief(snap, hypothesis_or_person, ai=ai)
        except KeyError:
            raise ToolError(f"no case for {hypothesis_or_person!r}") from None
        det = brief["deterministic"]
        ai_part = brief.get("ai")
        line = " ".join(s["text"] for s in (ai_part or {}).get("explanation") or [])[:600]
        return {"summary": f"{det['name']}: {det['status']}. {det['alleged']}" +
                           (f" AI ({brief['ai_label']}): {line}" if line else f" (AI: {brief.get('ai_unavailable')})"),
                "briefing": self.scrub(brief)}

    def get_document_text(self, dataset: str, document_id: str, max_chars: int = 6000) -> dict:
        from auditclue.briefing import document_text

        self.check_dataset(dataset)
        snap = self._read_json(self.out_dir(dataset) / "snapshot.json") or {}
        doc = next((d for d in snap.get("documents") or [] if d.get("document_id") == document_id), None)
        if doc is None:
            raise ToolError(f"no document {document_id} in the export")
        text, truncated = document_text(self.out_dir(dataset) / "documents", doc, max(200, min(int(max_chars), 50000)))
        return {"summary": f"{doc.get('filename')} ({len(text)} characters{', cut' if truncated else ''})",
                "document_id": document_id, "filename": doc.get("filename"), "entry_id": doc.get("entry_id"),
                "text": self.scrub(text), "truncated": truncated}

    # ------------------------------------------------------------ the organiser, backup, engine

    def usage(self, dataset: str) -> dict:
        import httpx

        self.check_dataset(dataset)
        settings = load_settings(self.env_file)
        if not settings.token:
            raise ToolError("no AUDIT_CLUE_TOKEN in .env")
        response = httpx.get(f"{settings.base_url.rstrip('/')}/api/{dataset}/usage",
                             headers={"Authorization": f"Bearer {settings.token}"}, timeout=30)
        try:
            body = response.json()
        except ValueError:
            body = {"text": response.text[:500]}
        local = 0
        try:
            for line in (self.state_dir(dataset) / "pbc.jsonl").read_text(encoding="utf-8").splitlines():
                if line.strip():
                    local += int(json.loads(line).get("units") or 0)
        except (OSError, ValueError):
            pass
        server = body.get("transaction_units") if isinstance(body, dict) else None
        return {"ok": response.status_code == 200, "summary": f"server transaction_units {server}, local units "
                f"{local}" + ("" if server in (None, local) else " - DIFFERENT: stop buying (STANDBY.md step 3)"),
                "server": self.scrub(body), "local_units": local}

    def backup_once(self, dataset: str, human_said: str | None = None) -> dict:
        """One backup cycle to the target the human configured in .env (AUDIT_CLUE_BACKUP_TARGET); no free target."""
        from dotenv import dotenv_values

        self.check_dataset(dataset)
        self.need_human(human_said, "a backup (it copies the run state off this laptop)")
        target = (os.environ.get(BACKUP_TARGET) or dotenv_values(self.env_file).get(BACKUP_TARGET) or "").strip()
        if not target:
            raise ToolError(f"no {BACKUP_TARGET} in .env: the human sets the backup target there")
        proc = subprocess.run(["bash", str(REPO_ROOT / "scripts" / "backup_state.sh"), dataset, target, "--once"],
                              cwd=REPO_ROOT, env=self._env(), stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=600)
        text = self.scrub(proc.stdout + proc.stderr)
        return {"ok": "backup ok" in text, "summary": ("backup ok" if "backup ok" in text else
                                                       f"backup failed (exit {proc.returncode})"),
                "output": self.cut(dataset, "backup", text)}

    def engine(self, dataset: str) -> dict:
        from auditclue.chlog import engine_view

        self.check_dataset(dataset)
        view = engine_view(self.state_dir(dataset))
        return {"summary": f"{view.get('engine')} {view.get('version')}: {len(view.get('tables') or [])} tables, "
                           f"{(view.get('queries') or {}).get('count')} queries", "engine": view}

    # ------------------------------------------------------------ voice (task 67)

    api_transport = None  # tests: an httpx transport standing in for the API server
    voice_transport = None  # tests: a fake Gradium

    def say(self, dataset: str, text: str) -> dict:
        """Speak one short line (at most 400 characters): through the board's API server when it runs (the browser
        tab with "Announce new alerts" on plays it), else synthesised here and saved as a file."""
        import httpx

        from auditclue.voice import Voice, VoiceUnavailable, clean_say, ear_text, gradium_key

        self.check_dataset(dataset)
        try:
            text = clean_say(text)
        except ValueError as exc:
            raise ToolError(str(exc)) from None
        voice = Voice(self.out_dir(dataset), key=gradium_key(self.env_file), transport=self.voice_transport)
        cached = voice.cache_path(ear_text(text), fmt="opus")
        api = (os.environ.get("AUDITCLUE_API_URL") or "http://127.0.0.1:8000").rstrip("/")
        token = load_settings(self.env_file).ui_token
        try:
            with httpx.Client(timeout=90, transport=self.api_transport) as client:
                response = client.post(f"{api}/voice/say", params={"format": "opus"}, json={"text": text},
                                       headers={"Authorization": f"Bearer {token}"} if token else {})
        except httpx.HTTPError:
            response = None
        if response is not None:
            if response.status_code == 200:
                return {"summary": "spoken through the board server: the tab with Announce new alerts on plays it",
                        "via": "server", "text": text, "bytes": len(response.content),
                        "audio_file": str(cached) if cached.exists() else None}
            try:
                message = response.json()["error"]["message"]
            except (ValueError, KeyError, TypeError):
                message = f"HTTP {response.status_code}"
            raise ToolError(f"the board server did not speak it: {message}")
        try:
            data, was_cached = voice.speak(ear_text(text), fmt="opus", kind="say")
        except VoiceUnavailable as exc:
            raise ToolError(f"no board server at {api} and voice is unavailable here: {exc}") from None
        voice.record_said(text)
        return {"summary": f"no board server at {api}; the audio is saved in {cached}" +
                           (" (cached)" if was_cached else ""), "via": "file", "text": text,
                "audio_file": str(cached), "bytes": len(data)}

    # ------------------------------------------------------------ final-day corrections

    def withdraw(self, dataset: str, accusation_or_person: str, human_said: str | None = None) -> dict:
        self.check_dataset(dataset)
        self.need_human(human_said, "a withdrawal")
        args = ["accuse", dataset, "--withdraw", accusation_or_person]
        args += ["--allow-final", "--confirm"] if dataset == "final" else []
        result = self.cli(dataset, "withdraw", args, timeout=90)
        return {"ok": result["exit_code"] == 0, "summary": result["text"].strip()[-300:], "result": result}

    def mark_not_sent(self, dataset: str, person: str, employee_no: str, human_said: str | None = None) -> dict:
        self.check_dataset(dataset)
        self.need_human(human_said, "mark-not-sent (after checking GET /accuse by hand)")
        args = ["accuse", dataset, "--mark-not-sent", person, "--employee-no", str(employee_no)]
        args += ["--allow-final", "--confirm"] if dataset == "final" else []
        result = self.cli(dataset, "mark_not_sent", args, timeout=90)
        return {"ok": result["exit_code"] == 0, "summary": result["text"].strip()[-300:] +
                " - then tell_resend with the human's words", "result": result}


# ---------------------------------------------------------------- the MCP layer

READS = {"status", "alerts", "loop_log", "planned_batch", "list_cases", "get_case", "brief_case",
         "get_document_text", "engine", "usage", "preflight"}
TOOLS: dict[str, str] = {
    "status": "What the loop is doing, from files only (never the database): phase, units, cases, alerts.",
    "alerts": "The alerts the human or you must act on (open_only: not acknowledged).",
    "ack_alert": "Mark an alert as seen (`tell ack`); it stays open while its condition holds.",
    "preflight": "The 08:45 go/no-go checks (scripts/preflight.py); offline skips network checks.",
    "download": "Download ledger and records for the dataset into data/<dataset>/raw (the organisers' lines).",
    "ingest": "Load ledger and records into chDB. On a stop returns the stop (setting, candidates, recommended).",
    "apply_ingest_setting": "Write one AUDIT_CLUE_* ingest setting to .env (never a secret) and ingest again. Needs "
                            "human_said unless the stop marks this exact value recommended.",
    "opening": "The opening report (which world we are in); free; refuses while the loop runs.",
    "plan": "Preview the first n requests (buys nothing; refuses while the loop runs).",
    "planned_batch": "The next batch as the running loop planned it (out/<dataset>/plan.txt).",
    "start_loop": "Start the one pipeline loop (run --serve --send-approved) in the background; log out/<dataset>/"
                  "loop.log. Final: human_said must be the human's instruction naming the cap and sweep budget. It "
                  "sends only what the human authorised in the browser.",
    "loop_log": "The last lines of the loop's log.",
    "stop_loop": "Stop the loop with SIGINT and wait for a clean stop (restarting costs a rebuild: 5-7 min at 1M).",
    "tell_note": "Write one line on the board's run log: what you are doing and why.",
    "tell_export": "Ask the loop to export now.",
    "tell_stop_buying": "Stop buying after the current batch; the loop keeps serving (sends, withdrawals).",
    "tell_resume_buying": "Buy again, optionally with a new cap / sweep budget. human_said required.",
    "tell_request_entry": "One targeted request for an entry, with a written reason (final: human_said).",
    "tell_unpause": "Resume a finder the circuit breaker paused.",
    "tell_resend": "After mark_not_sent: let the loop send that person again. human_said required.",
    "list_cases": "Cases from the export (status: ready, strong_candidate, accomplice_candidate, held, accused, open).",
    "get_case": "One case: who, role, scheme, scale, elements with documents, not to blame, open checks, state.",
    "brief_case": "The case briefing the board shows (deterministic part + labelled AI part, citations checked).",
    "get_document_text": "The text of one exported document (cut to max_chars).",
    "usage": "The organiser's GET /usage (free) next to the local unit count.",
    "backup_once": "One backup cycle of the dataset's state to target (scripts/backup_state.sh --once).",
    "engine": "The embedded ClickHouse panel: version, tables, query journal (never opens the database).",
    "withdraw": "Withdraw one sent accusation (id or person). human_said required.",
    "mark_not_sent": "After checking GET /accuse by hand: an unknown attempt was not recorded. human_said required.",
    "say": "Speak one short line aloud (<= 400 characters, voice by Gradium): through the board server when it runs "
           "(the browser tab with Announce new alerts on plays it), else saved as an audio file. Use it when a human "
           "decision is needed and nobody has reacted for two minutes.",
}
NOT_PROVIDED = ("approve, reject, authorise, the SMS code, promote, revoke a promotion, editing approvals: the "
                "human does these in the browser")


PARAMS: dict[str, tuple[str, ...]] = {  # every tool's parameters, explicitly (review gemreview4: nothing internal)
    "status": ("dataset",), "alerts": ("dataset", "open_only"), "ack_alert": ("dataset", "alert_id"),
    "preflight": ("dataset", "offline"), "download": ("dataset",), "ingest": ("dataset",),
    "apply_ingest_setting": ("dataset", "setting", "value", "human_said"), "opening": ("dataset",),
    "plan": ("dataset", "n", "sweep_budget", "batch", "probe"), "planned_batch": ("dataset",),
    "start_loop": ("dataset", "unit_cap", "sweep_budget", "human_said", "probe", "batch", "cover_budget",
                   "rest_budget", "accept_offline_approval", "no_llm", "no_buy"),
    "loop_log": ("dataset", "lines"), "stop_loop": ("dataset", "wait_s"), "tell_note": ("dataset", "text"),
    "tell_export": ("dataset",), "tell_stop_buying": ("dataset",),
    "tell_resume_buying": ("dataset", "human_said", "unit_cap", "sweep_budget"),
    "tell_request_entry": ("dataset", "entry_id", "reason", "human_said"), "tell_unpause": ("dataset", "key"),
    "tell_resend": ("dataset", "person", "human_said"), "list_cases": ("dataset", "status"),
    "get_case": ("dataset", "hypothesis_or_person"), "brief_case": ("dataset", "hypothesis_or_person", "ai"),
    "get_document_text": ("dataset", "document_id", "max_chars"), "usage": ("dataset",),
    "backup_once": ("dataset", "human_said"), "engine": ("dataset",),
    "withdraw": ("dataset", "accusation_or_person", "human_said"),
    "mark_not_sent": ("dataset", "person", "employee_no", "human_said"), "say": ("dataset", "text"),
}


def call(ops: Ops, tool: str, arguments: dict) -> dict:
    """Run one tool by name, log it, return its JSON result (errors as {"ok": false, "error": ...}). Only the tool's
    listed parameters are accepted."""
    method = getattr(ops, tool)
    dataset = str(arguments.get("dataset") or "")
    try:
        unknown = sorted(set(arguments) - set(PARAMS[tool]))
        if unknown:
            raise ToolError(f"{tool} takes no {', '.join(unknown)}")
        result = method(**arguments)
        result.setdefault("ok", True)
    except ToolError as exc:
        result = {"ok": False, "summary": f"refused: {exc}", "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - every failure reaches the agent as a result
        result = {"ok": False, "summary": f"failed: {type(exc).__name__}: {str(exc)[:300]}",
                  "error": f"{type(exc).__name__}"}
    result = ops.scrub(result)
    try:
        ops.log_action(dataset, tool, arguments, result, arguments.get("human_said"), mirror=tool not in READS)
    except Exception:  # noqa: BLE001 - logging never fails a tool
        pass
    return result


def build_server(ops: Ops | None = None):
    import functools
    import inspect

    from mcp.server.mcpserver import MCPServer

    ops = ops or Ops()
    server = MCPServer("auditclue", instructions=INSTRUCTIONS + "\nNot provided, by design: " + NOT_PROVIDED + ".")
    for name, description in TOOLS.items():
        method = getattr(ops, name)

        def make(name=name, method=method):
            @functools.wraps(method)
            def tool(**kwargs):
                return call(ops, name, kwargs)

            signature = inspect.signature(method)
            if tuple(signature.parameters) != PARAMS[name]:  # a changed method must be reviewed into PARAMS
                raise RuntimeError(f"tool {name}: parameters {tuple(signature.parameters)} != {PARAMS[name]}")
            tool.__signature__ = signature
            return tool

        server.tool(name=name, description=description)(make())
    return server


def main() -> None:
    build_server().run("stdio")


if __name__ == "__main__":
    main()
