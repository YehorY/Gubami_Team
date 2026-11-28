"use client";

import { useEffect, useState } from "react";
import type { Backend } from "@/data/backend";
import type { Finding, Snapshot, TwofaMode } from "@/domain/contract";
import { findNode, humanize } from "@/domain/view";
import { ProfileStrip } from "./Header";
import { smallButton, StateChip } from "./ui";

interface Props {
  snapshot: Snapshot;
  backend: Backend;
  /** Runs a backend action, then reloads the snapshot. Rejects with the backend's error. */
  run: (action: () => Promise<unknown>) => Promise<void>;
  onClose: () => void;
}

const s = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** Batch tray → one-time code (final only) → result, as in the contract's accusation flow. */
export function AccuseDialog({ snapshot, backend, run, onClose }: Props) {
  const practice = snapshot.profile !== "final";
  // The batch is fixed when the dialog opens, so it does not change under the auditor.
  const [ids] = useState(() => {
    const approved = snapshot.findings.filter(
      (f) => f.review.decision === "approved" && f.external_status === "not_accused",
    );
    const batch = approved.length ? approved : snapshot.findings.filter((f) => f.external_status !== "not_accused");
    return batch.map((f) => f.finding_id);
  });
  const [stage, setStage] = useState<"batch" | "code" | "result">(() =>
    snapshot.findings.some((f) => ids.includes(f.finding_id) && f.external_status === "not_accused")
      ? "batch"
      : "result",
  );
  const [ack, setAck] = useState(false);
  const [code, setCode] = useState("");
  const [twofa, setTwofa] = useState<TwofaMode>("vonage");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmWithdraw, setConfirmWithdraw] = useState<string | null>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const findings = ids.flatMap((id) => snapshot.findings.find((f) => f.finding_id === id) ?? []);
  const codeOk = twofa === "offline" || /^\d{6}$/.test(code);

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

  const send = (otp: string | null) =>
    attempt(() => run(() => backend.accuse(ids, otp)), () => setStage("result"));

  const primary = () => {
    if (practice) return send(null);
    return attempt(async () => setTwofa((await backend.requestOtp()).twofa_mode), () => setStage("code"));
  };

  const title =
    stage === "result"
      ? `Result · ${s(findings.length, "accusation")}`
      : stage === "code"
        ? "Confirm and send"
        : `Tray · ${s(findings.length, "finding")} approved for submission`;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={title}
      onClick={onClose}
      className="absolute inset-0 z-[25] flex items-center justify-center bg-[rgba(10,12,14,.5)]"
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className="flex max-h-[92%] w-[640px] max-w-[94%] flex-col overflow-hidden rounded-md bg-surface shadow-[0_20px_60px_rgba(0,0,0,.35)]"
      >
        <ProfileStrip snapshot={snapshot} mock={backend.kind === "mock"} />
        <div className="flex items-center justify-between px-[18px] pt-3.5 pb-1.5">
          <span className="text-lg font-semibold">{title}</span>
          <button type="button" className={smallButton} onClick={onClose}>
            Close
          </button>
        </div>
        <div className="flex flex-col gap-3 overflow-auto px-[18px] pt-1.5 pb-[18px]">
          {findings.map((f) => (
            <Item
              key={f.finding_id}
              snapshot={snapshot}
              finding={f}
              showResult={stage === "result"}
              practice={practice}
              busy={busy}
              confirming={confirmWithdraw === f.finding_id}
              onWithdraw={() => {
                if (confirmWithdraw !== f.finding_id) return setConfirmWithdraw(f.finding_id);
                const id = f.accusation_id;
                if (id) void attempt(() => run(() => backend.withdraw(id)), () => setConfirmWithdraw(null));
              }}
            />
          ))}

          {stage === "batch" && (
            <>
              <label className="flex cursor-pointer items-center gap-[9px] text-[13.5px]">
                <input
                  type="checkbox"
                  checked={ack}
                  onChange={(e) => setAck(e.target.checked)}
                  className="m-0 size-[17px] accent-ink"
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
                  className="flex-none rounded-[5px] bg-red px-[18px] py-[11px] text-[15px] font-semibold text-on-red"
                >
                  {practice ? "Accuse (practice, instant result)" : "Send one-time code by SMS…"}
                </button>
                <span className="text-[12.5px] text-ink3">
                  {practice
                    ? "Practice profile: no code. The organisers answer at once."
                    : "Final profile: one code per batch."}
                </span>
              </div>
            </>
          )}

          {stage === "code" && (
            <>
              {twofa === "vonage" ? (
                <label className="flex flex-col gap-1.5 text-[13.5px]">
                  <span>One-time code for this batch, sent by SMS. One code per batch.</span>
                  <input
                    value={code}
                    onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
                    inputMode="numeric"
                    autoComplete="one-time-code"
                    placeholder="······"
                    className="w-60 rounded-[5px] border-[1.5px] border-ink bg-surface px-3 py-2 font-mono text-[28px] tracking-[.4em]"
                  />
                </label>
              ) : (
                <div className="rounded border-[1.5px] border-ink px-3 py-2.5 text-[15px] font-semibold">
                  2FA bypassed: offline
                </div>
              )}
              <div className="flex items-center gap-3">
                <button
                  type="button"
                  disabled={!codeOk || busy}
                  onClick={() => send(twofa === "offline" ? null : code)}
                  className="flex-none rounded-[5px] bg-red px-[18px] py-[11px] text-[15px] font-semibold whitespace-nowrap text-on-red"
                >
                  Send {s(findings.length, "accusation")}
                </button>
                <span className="text-[12.5px] text-ink3">
                  Final profile. The result arrives after the event. A sent accusation can be withdrawn.
                </span>
              </div>
            </>
          )}

          {stage === "result" && (
            <div className="text-[13px] text-ink2">
              {practice
                ? "Practice result is instant and does not count on the final."
                : "Final accusations are real. Results arrive after the event."}
            </div>
          )}
          {error && <div className="text-[13px] font-semibold text-red">{error}</div>}
        </div>
      </div>
    </div>
  );
}

function Item(props: {
  snapshot: Snapshot;
  finding: Finding;
  showResult: boolean;
  practice: boolean;
  busy: boolean;
  confirming: boolean;
  onWithdraw: () => void;
}) {
  const { snapshot, finding: f, practice } = props;
  const h = snapshot.hypotheses.find((x) => x.hypothesis_id === f.hypothesis_id);
  const accusation = snapshot.accusations.find((a) => a.finding_id === f.finding_id);
  const withdrawn = f.external_status === "withdrawn";
  const sent = f.external_status === "accused";
  const result = accusation?.practice_result;
  const line = withdrawn ? "var(--line2)" : sent ? "var(--red)" : "var(--orange)";
  const good = result?.correct === true;

  return (
    <div className="rounded border-[1.5px]" style={{ borderColor: line }}>
      <div className="flex items-center gap-2.5 border-b border-line px-3 py-2">
        <span className="font-mono font-semibold">{f.finding_id}</span>
        <span className={`font-semibold ${withdrawn ? "line-through" : ""}`}>{f.accusation.name}</span>
        <span className="font-mono text-[12.5px] text-ink3">{f.accusation.employee_id}</span>
        <span className="flex-1" />
        <StateChip state={withdrawn ? "WITHDRAWN" : sent ? "ACCUSED" : "APPROVED_FOR_SUBMISSION"} />
      </div>
      <dl className="grid grid-cols-[96px_1fr] gap-x-2.5 gap-y-1 px-3 py-[9px] text-[12.5px]">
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
      {props.showResult && (
        <div
          className="flex items-center gap-3.5 border-t-[1.5px] px-3 py-2.5"
          style={{
            borderColor: line,
            background: withdrawn ? "transparent" : result ? (good ? "var(--green-bg)" : "var(--red-bg)") : "var(--surface2)",
          }}
        >
          <div className="flex flex-1 flex-col gap-px">
            <span
              className="text-base font-semibold"
              style={{ color: withdrawn ? "var(--ink3)" : result ? (good ? "var(--green)" : "var(--red)") : "var(--ink)" }}
            >
              {withdrawn
                ? "Withdrawn"
                : result
                  ? good
                    ? "✓ Correct"
                    : "✕ Wrong"
                  : sent
                    ? "Sent · result after the event"
                    : "Not sent"}
            </span>
            <span className="text-[13px] text-ink2">
              {withdrawn
                ? "The accusation was recalled."
                : result
                  ? `Entries matched: ${result.entries_matched} of ${result.entries_cited} cited · culprits found so far: ${result.found} of ${result.culprits} · ${result.wrong} wrong`
                  : accusation?.twofa_mode === "offline"
                    ? "2FA bypassed: offline. You can withdraw until the event closes."
                    : "Confirmed with a one-time code. You can withdraw until the event closes."}
            </span>
          </div>
          {!practice && sent && !withdrawn && (
            <button
              type="button"
              disabled={props.busy}
              onClick={props.onWithdraw}
              className="rounded-[5px] border-[1.5px] border-ink bg-surface px-3.5 py-[7px] text-[13.5px] font-semibold whitespace-nowrap"
            >
              {props.confirming ? "Confirm withdraw" : "Withdraw…"}
            </button>
          )}
        </div>
      )}
    </div>
  );
}
