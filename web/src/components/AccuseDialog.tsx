"use client";

import { useEffect, useState } from "react";
import type { AccuseResult, Backend, OtpChallenge } from "@/data/backend";
import type { Finding, Snapshot } from "@/domain/contract";
import { findNode, humanize, isSendBlocked, nextBatch, resultIsCurrent, sendNote, WAITING_HINT, WAITING_TEXT } from "@/domain/view";
import { ProfileStrip } from "./Header";
import { SendNoteBox, smallButton, StateChip } from "./ui";

interface Props {
  snapshot: Snapshot;
  backend: Backend;
  /** Runs a backend action, then reloads the snapshot. Rejects with the backend's error. */
  run: (action: () => Promise<unknown>) => Promise<void>;
  onClose: () => void;
}

const s = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** Authorised and waiting for the loop to send, blocked on an unknown outcome, or already sent or withdrawn. */
const pastBatches = (snapshot: Snapshot) =>
  snapshot.findings.filter((f) => f.authorization || isSendBlocked(f) || f.external_status !== "not_accused");

const clock = (iso: string | undefined) => {
  if (!iso) return null;
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
};

/**
 * Batch tray → second factor (Final) → authorised. The server records the authorisation (202) and
 * sends nothing; the pipeline sends it later, and the accused state arrives in a later snapshot.
 */
export function AccuseDialog({ snapshot, backend, run, onClose }: Props) {
  const practice = snapshot.profile !== "final";
  // The batch is fixed when the dialog opens, so it does not change under the auditor.
  const [ids] = useState(() => {
    const next = nextBatch(snapshot);
    return (next.length ? next : pastBatches(snapshot)).map((f) => f.finding_id);
  });
  const [stage, setStage] = useState<"batch" | "code" | "result">(() =>
    nextBatch(snapshot).length ? "batch" : "result",
  );
  const [ack, setAck] = useState(false);
  const [code, setCode] = useState("");
  const [otp, setOtp] = useState<OtpChallenge | null>(null);
  const [result, setResult] = useState<AccuseResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmWithdraw, setConfirmWithdraw] = useState<string | null>(null);
  // Task 40: withdrawals this dialog requested (202), shown at once, before the snapshot carries them.
  const [requested, setRequested] = useState<string[]>([]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const findings = ids.flatMap((id) => snapshot.findings.find((f) => f.finding_id === id) ?? []);
  const vonage = otp?.twofa_mode !== "offline";
  // Task 40: offline mode also takes the code (the contract checks any code that is sent), so the Final's
  // code path, a wrong code included, is rehearsed without SMS. It is still not a second factor.
  const codeOk = /^\d{4,8}$/.test(code);

  async function attempt(action: () => Promise<unknown>, then?: () => void) {
    setBusy(true);
    setError(null);
    try {
      await action();
      then?.();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  const authorize = (otpCode: string | null) =>
    attempt(
      () =>
        run(async () => {
          setResult(await backend.accuse(ids, otpCode));
        }),
      () => setStage("result"),
    );

  const primary = () => {
    // Practice: no code step in either mode. Final: the code is bound to exactly this batch.
    if (practice) return authorize(null);
    return attempt(
      async () => {
        setCode("");
        setOtp(await backend.requestOtp(ids));
      },
      () => setStage("code"),
    );
  };

  const authorized = findings.filter(
    (f) =>
      f.external_status !== "accused" &&
      !isSendBlocked(f) &&
      (f.authorization || result?.accusations.some((a) => a.finding_id === f.finding_id && /authorized/.test(a.status))),
  );
  const title =
    stage === "result"
      ? authorized.length
        ? `Authorized · ${s(authorized.length, "accusation")} waiting to send`
        : `Accusations · ${s(findings.length, "finding")}`
      : stage === "code"
        ? "Second factor"
        : `Tray · ${s(findings.length, "finding")} approved for submission`;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={title}
      onClick={onClose}
      className="absolute inset-0 z-[25] flex items-center justify-center bg-scrim"
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className="flex max-h-[92%] w-[640px] max-w-[94%] flex-col overflow-hidden rounded-md bg-surface shadow-dialog"
      >
        <ProfileStrip snapshot={snapshot} backend={backend} />
        <div className="flex items-center justify-between px-5 pt-3.5 pb-1.5">
          <span className="text-lg font-semibold">{title}</span>
          <button type="button" className={smallButton} onClick={onClose}>
            Close
          </button>
        </div>
        <div className="flex flex-col gap-3 overflow-auto px-5 pt-1.5 pb-5">
          {findings.map((f) => (
            <Item
              key={f.finding_id}
              snapshot={snapshot}
              finding={f}
              showResult={stage === "result"}
              justAuthorized={result?.accusations.find((a) => a.finding_id === f.finding_id)?.status}
              practice={practice}
              busy={busy}
              confirming={confirmWithdraw === f.finding_id}
              requested={requested.includes(f.finding_id)}
              onWithdraw={() => {
                if (confirmWithdraw !== f.finding_id) return setConfirmWithdraw(f.finding_id);
                const id = f.accusation_id;
                if (id) {
                  void attempt(
                    () => run(() => backend.withdraw(id)),
                    () => {
                      setConfirmWithdraw(null);
                      setRequested((r) => [...r, f.finding_id]);
                    },
                  );
                }
              }}
            />
          ))}

          {stage === "batch" && (
            <>
              <label className="flex cursor-pointer items-center gap-2 text-base">
                <input
                  type="checkbox"
                  checked={ack}
                  onChange={(e) => setAck(e.target.checked)}
                  className="m-0 size-4.5 accent-ink"
                />
                <span>
                  I have read the accusation text above. {s(findings.length, "accusation")} in this batch.
                </span>
              </label>
              <div className="flex items-center gap-3">
                <button
                  type="button"
                  disabled={!ack || busy}
                  onClick={primary}
                  className="flex-none rounded-md bg-red px-5 py-2.5 text-md font-semibold text-on-red"
                >
                  {practice ? "Authorize (practice, no code)" : "Send one-time code…"}
                </button>
                <span className="text-sm text-ink3">
                  {practice
                    ? "Practice profile: no code. The running loop sends it and the organisers answer at once."
                    : "Final profile: one code per batch, bound to these findings and their text."}
                </span>
              </div>
            </>
          )}

          {stage === "code" && otp && (
            <>
              {vonage ? (
                <div className="flex flex-col gap-1.5 rounded border-[1.5px] border-ink px-3 py-2.5">
                  <span className="text-sm font-semibold">Second factor: Vonage Verify</span>
                  <span className="text-sm text-ink2">
                    Code sent by SMS{otp.sent_to ? ` to ${otp.sent_to}` : ""}
                    {otp.expires_at ? ` · expires at ${clock(otp.expires_at)}` : ""} · 3 attempts · one code per batch
                  </span>
                  <input
                    value={code}
                    onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
                    inputMode="numeric"
                    autoComplete="one-time-code"
                    aria-label="One-time code"
                    placeholder="······"
                    className="w-60 rounded-md border-[1.5px] border-ink bg-surface px-3 py-2 font-mono text-3xl tracking-[.4em]"
                  />
                </div>
              ) : (
                <div className="flex flex-col gap-1 rounded border-[1.5px] border-dashed border-ink px-3 py-2.5">
                  <span className="text-md font-semibold">2FA bypassed: offline</span>
                  {otp.notice && <span className="text-sm text-pretty">{otp.notice}</span>}
                  {otp.offline_code && (
                    <span className="text-sm text-ink2">
                      Offline code <span className="font-mono text-ink">{otp.offline_code}</span>
                      {otp.expires_at ? ` · expires at ${clock(otp.expires_at)}` : ""} · type it below, as on the
                      Final; the server checks it against this batch
                    </span>
                  )}
                  <input
                    value={code}
                    onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 8))}
                    inputMode="numeric"
                    autoComplete="off"
                    aria-label="Offline code"
                    placeholder="······"
                    className="w-60 rounded-md border-[1.5px] border-ink bg-surface px-3 py-2 font-mono text-3xl tracking-[.4em]"
                  />
                </div>
              )}
              <div className="flex items-center gap-3">
                <button
                  type="button"
                  disabled={!codeOk || busy}
                  onClick={() => authorize(code)}
                  className="flex-none rounded-md bg-red px-5 py-2.5 text-md font-semibold whitespace-nowrap text-on-red"
                >
                  Authorize {s(findings.length, "accusation")}
                </button>
                <button type="button" disabled={busy} onClick={primary} className={smallButton}>
                  New code
                </button>
                <span className="text-sm text-ink3">Nothing is sent here. The running loop sends it.</span>
              </div>
            </>
          )}

          {stage === "result" && (
            <div className="text-sm text-ink2">
              {authorized.length > 0
                ? "Authorized: the running loop sends it by itself. The accused state arrives in the next snapshot."
                : practice
                  ? "Practice results are instant and do not count on the final."
                  : "Final accusations are real. Results arrive after the event."}
            </div>
          )}
          {error && <div className="text-sm font-semibold text-red">{error}</div>}
        </div>
      </div>
    </div>
  );
}

function Item(props: {
  snapshot: Snapshot;
  finding: Finding;
  showResult: boolean;
  /** The 202's per-finding status, before the next snapshot carries `authorization`. */
  justAuthorized?: string;
  practice: boolean;
  busy: boolean;
  confirming: boolean;
  /** This dialog's DELETE was accepted (202); the snapshot may not carry it yet. */
  requested: boolean;
  onWithdraw: () => void;
}) {
  const { snapshot, finding: f, practice } = props;
  const h = snapshot.hypotheses.find((x) => x.hypothesis_id === f.hypothesis_id);
  const accusation = snapshot.accusations.find((a) => a.finding_id === f.finding_id);
  const authorization = f.authorization;
  // Task 46: a withdrawn finding approved again is back in the flow; "withdrawn" is only its past.
  const again = !!authorization || f.review.decision === "approved" || /authorized/.test(props.justAuthorized ?? "");
  const withdrawn = (f.external_status === "withdrawn" || accusation?.status === "withdrawn") && !again;
  const sent = f.external_status === "accused";
  // Task 61: an earlier send's outcome is unknown: neither waiting nor sent, and nothing to authorise.
  const note = sendNote(f);
  const blocked = note?.kind === "blocked";
  const waiting = !sent && !withdrawn && !blocked && (!!authorization || /authorized/.test(props.justAuthorized ?? ""));
  const withdrawalRequested = accusation?.withdrawal_requested_at ?? (props.requested ? new Date().toISOString() : null);
  // Task 40: a result is shown as this payload's only when it belongs to it.
  const anyResult = accusation?.practice_result;
  const result = anyResult && resultIsCurrent(accusation, f) ? anyResult : null;
  const earlier = anyResult && !result ? anyResult : null;
  const line = withdrawn ? "var(--line2)" : sent || blocked ? "var(--red)" : "var(--orange)";
  const good = result?.correct === true;
  // The offline label comes from the authorisation (or the 202), not from accusations[].twofa_mode.
  const twofa = authorization
    ? authorization.twofa_verified
      ? "Second factor: Vonage Verify, verified."
      : authorization.twofa_mode === "offline"
        ? "2FA bypassed: offline."
        : "Vonage mode, no code checked (practice)."
    : null;

  return (
    <div className="rounded border-[1.5px]" style={{ borderColor: line }}>
      <div className="flex items-center gap-2.5 border-b border-line px-3 py-2">
        <span className="font-mono font-semibold">{f.finding_id}</span>
        <span className={`font-semibold ${withdrawn ? "line-through" : ""}`}>{f.accusation.name}</span>
        <span className="font-mono text-sm text-ink3">{f.accusation.employee_id}</span>
        {f.promoted && <span className="rounded-sm border border-ink px-1.5 text-2xs font-semibold uppercase">promoted</span>}
        <span className="flex-1" />
        <StateChip state={withdrawn ? "WITHDRAWN" : sent ? "ACCUSED" : "APPROVED_FOR_SUBMISSION"} />
      </div>
      <dl className="grid grid-cols-[96px_minmax(0,1fr)] [&_dd]:break-words gap-x-2.5 gap-y-1 px-3 py-2 text-sm">
        <dt className="text-ink3">Hypothesis</dt>
        <dd>
          <span className="font-mono">{f.hypothesis_id}</span>
          {h && ` · ${findNode(snapshot, h.subject_id)?.label ?? "(no title)"} · ${humanize(h.scheme)}`}
        </dd>
        <dt className="text-ink3">Entry IDs</dt>
        <dd className="font-mono">{f.accusation.transaction_ids.join(", ")}</dd>
        <dt className="text-ink3">Document IDs</dt>
        <dd className="font-mono">{f.accusation.document_ids.join(", ") || "none"}</dd>
        <dt className="text-ink3">Reasoning</dt>
        <dd className="text-pretty">{f.accusation.reasoning}</dd>
      </dl>
      {note && (
        <div className="border-t-[1.5px] px-3 py-2.5" style={{ borderColor: line }}>
          <SendNoteBox note={note} />
        </div>
      )}
      {!blocked && (props.showResult || waiting || sent || withdrawn) && (
        <div
          className="flex items-center gap-3.5 border-t-[1.5px] px-3 py-2.5"
          style={{
            borderColor: line,
            background:
              withdrawn || withdrawalRequested ? "transparent" : result ? (good ? "var(--green-bg)" : "var(--red-bg)") : "var(--surface2)",
          }}
        >
          <div className="flex flex-1 flex-col gap-px">
            <span
              className="text-md font-semibold"
              style={{
                color:
                  withdrawn || (sent && withdrawalRequested)
                    ? "var(--ink)"
                    : result
                      ? good
                        ? "var(--green)"
                        : "var(--red)"
                      : "var(--ink)",
              }}
            >
              {withdrawn
                ? "Withdrawn"
                : sent && withdrawalRequested
                  ? "Withdrawal requested — sent with the next pipeline run"
                  : result
                    ? good
                      ? "✓ Correct"
                      : "✕ Wrong"
                    : sent
                      ? earlier
                        ? "Sent · result of an earlier version"
                        : "Sent · result after the event"
                      : waiting
                        ? WAITING_TEXT
                        : "Approved · not yet authorized"}
            </span>
            <span className="text-sm text-ink2">
              {withdrawn
                ? "The accusation was recalled."
                : sent && withdrawalRequested
                  ? `Requested at ${clock(withdrawalRequested)}. The pipeline withdraws it at the organisers; the status changes after that run.`
                  : result
                    ? (result.message ??
                      `Entries matched: ${result.entries_matched} of ${result.entries_cited} cited · culprits found so far: ${result.found} of ${result.culprits} · ${result.wrong} wrong`)
                    : earlier
                      ? `Result of an earlier version: ${earlier.correct ? "correct" : "wrong"}, ${earlier.entries_matched} of ${earlier.entries_cited} cited entries matched. The text above is the current one and differs from what was sent.`
                      : sent
                        ? "You can withdraw until the event closes."
                        : waiting
                          ? `${WAITING_HINT}${twofa ? ` ${twofa}` : ""}`
                          : ""}
            </span>
          </div>
          {!practice && sent && !withdrawn && !withdrawalRequested && (
            <button
              type="button"
              disabled={props.busy}
              onClick={props.onWithdraw}
              className="rounded-md border-[1.5px] border-ink bg-surface px-3.5 py-1.5 text-base font-semibold whitespace-nowrap"
            >
              {props.confirming ? "Confirm withdraw" : "Withdraw…"}
            </button>
          )}
        </div>
      )}
    </div>
  );
}
