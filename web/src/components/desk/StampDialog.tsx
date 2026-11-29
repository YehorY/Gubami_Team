"use client";

import { useEffect, useState } from "react";
import { ApiError, type Backend, type OtpChallenge } from "@/data/backend";
import type { Finding, Snapshot } from "@/domain/contract";

interface Props {
  snapshot: Snapshot;
  backend: Backend;
  finding: Finding;
  /** Already approved (on the board or an earlier attempt): only the code and the authorisation remain. */
  approved: boolean;
  notes: string[];
  /** Runs a backend action, then reloads the snapshot. */
  run: (action: () => Promise<unknown>) => Promise<void>;
  onClose: () => void;
  /** The server answered 202 with this finding authorised. */
  onAuthorised: () => void;
  /** The text changed since it was read (409 text_changed): the lamps of the new text start dark. */
  onTextChanged: () => void;
}

const clock = (iso: string | undefined) => {
  if (!iso) return null;
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
};

/**
 * The ACCUSE stamp: the board's real calls in order, for this one finding. Approve (with the fingerprint of
 * the text read and the acknowledged review notes), request the one-time code bound to this finding, enter
 * it, authorise. Plain wording only: nothing here is part of the game.
 */
export function StampDialog({ snapshot, backend, finding: f, approved, notes, run, onClose, onAuthorised, onTextChanged }: Props) {
  const [stage, setStage] = useState<"confirm" | "code">("confirm");
  const [otp, setOtp] = useState<OtpChallenge | null>(null);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [isApproved, setApproved] = useState(approved);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !busy) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, busy]);

  const ids = [f.finding_id];
  const vonage = otp?.twofa_mode === "vonage";
  const codeOk = /^\d{4,8}$/.test(code);

  async function approveAndRequest() {
    setBusy(true);
    setError(null);
    try {
      if (!isApproved) {
        await run(() => backend.review(f.finding_id, "approved", undefined, f.fingerprint, notes.length ? notes : undefined));
        setApproved(true);
      }
      setCode("");
      setOtp(await backend.requestOtp(ids));
      setStage("code");
    } catch (e) {
      if (e instanceof ApiError && (e.code === "text_changed" || e.code === "review_notes_unacknowledged")) {
        onTextChanged();
      }
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function authorise() {
    setBusy(true);
    setError(null);
    try {
      await run(async () => {
        const result = await backend.accuse(ids, code);
        // The stamp lands before the reload, so the file stays on the desk under it.
        if (result.accusations.some((a) => a.finding_id === f.finding_id && /authorized/.test(a.status))) onAuthorised();
        else setError("The server did not authorise this finding.");
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div role="dialog" aria-modal="true" aria-label="Accuse: approve and authorise" className="desk-scrim" onClick={() => !busy && onClose()}>
      <div className="desk-dialog" onClick={(e) => e.stopPropagation()}>
        <div className="desk-dialog-head">
          <span>Approve and authorise this accusation</span>
          <button type="button" className="desk-btn-quiet" onClick={onClose} disabled={busy}>
            Close
          </button>
        </div>
        <div className="desk-dialog-body">
          <dl className="desk-dl">
            <dt>Finding</dt>
            <dd className="font-mono">{f.finding_id}</dd>
            <dt>Person</dt>
            <dd>
              {f.accusation.name} <span className="font-mono">{f.accusation.employee_id}</span>
            </dd>
            <dt>Entries</dt>
            <dd className="font-mono">{f.accusation.transaction_ids.join(", ")}</dd>
            <dt>Profile</dt>
            <dd>{snapshot.profile === "final" ? "Final" : "Practice"}</dd>
          </dl>

          {stage === "confirm" && (
            <>
              <p>
                {isApproved
                  ? "This finding is approved. Request the one-time code for it, then enter the code to authorise it."
                  : "Step 1 records your approval of the exact text you read. Step 2 sends a one-time code bound to this finding; entering it authorises the accusation."}
              </p>
              <p className="desk-muted">Nothing is sent from here. Your partner (the running loop) sends it after the authorisation.</p>
              <button type="button" className="desk-btn-red" disabled={busy} onClick={approveAndRequest}>
                {isApproved ? "Request the code" : "Approve and request the code"}
              </button>
            </>
          )}

          {stage === "code" && otp && (
            <>
              {vonage ? (
                <p>
                  Code sent by SMS{otp.sent_to ? ` to ${otp.sent_to}` : ""}
                  {otp.expires_at ? ` · expires at ${clock(otp.expires_at)}` : ""} · 3 attempts.
                </p>
              ) : (
                <div className="desk-offline">
                  <b>2FA bypassed: offline.</b> {otp.notice}
                  {otp.offline_code && (
                    <div>
                      Offline code <span className="font-mono font-semibold">{otp.offline_code}</span>
                      {otp.expires_at ? ` · expires at ${clock(otp.expires_at)}` : ""}. Type it below; the server checks it
                      against this finding.
                    </div>
                  )}
                </div>
              )}
              <label className="flex flex-col gap-1">
                <span>One-time code</span>
                <input
                  value={code}
                  autoFocus
                  onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 8))}
                  onKeyDown={(e) => e.key === "Enter" && codeOk && !busy && void authorise()}
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  aria-label="One-time code"
                  className="desk-code"
                />
              </label>
              <div className="flex items-center gap-3">
                <button type="button" className="desk-btn-red" disabled={!codeOk || busy} onClick={authorise}>
                  Authorise
                </button>
                <button type="button" className="desk-btn-quiet" disabled={busy} onClick={approveAndRequest}>
                  New code
                </button>
              </div>
            </>
          )}
          {error && (
            <p role="alert" className="desk-error">
              {error}
            </p>
          )}
        </div>
      </div>
    </div>
  );
}
