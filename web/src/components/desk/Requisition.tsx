"use client";

import { useState } from "react";
import { ApiError, type Backend } from "@/data/backend";
import type { Snapshot } from "@/domain/contract";
import {
  entriesWithoutDocument,
  oneLine,
  REASON_MAX,
  REASON_MIN,
  requisitionConfirmation,
  requisitionProblem,
  type DeskFile,
  type Requisition,
} from "@/domain/desk";

interface Props {
  snapshot: Snapshot;
  backend: Backend;
  file: DeskFile | null;
  unitsLeft: number | null;
  onSent: (req: Requisition) => void;
  /** An empty or too-short reason: a review exception, counted like an early stamp. */
  onException: (text: string) => void;
  onClose: () => void;
}

/**
 * Task 69: the requisition slip. One document, one reason, one unit: the slip asks the running loop (the partner)
 * to buy the documents of one entry. Plain wording in the form and the confirmation; the server re-checks all of it.
 */
export function RequisitionSlip({ snapshot, backend, file, unitsLeft, onSent, onException, onClose }: Props) {
  const choices = entriesWithoutDocument(snapshot, file?.finding ?? null, file?.hypothesis);
  const [entry, setEntry] = useState(choices[0] ?? "");
  const [reason, setReason] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const length = oneLine(reason).length;

  const check = () => {
    setError(null);
    const problem = requisitionProblem(entry, reason);
    if (problem) {
      onException(problem);
      return;
    }
    setConfirming(true);
  };

  const send = async () => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      if (!backend.operatorRequest) throw new Error("This backend takes no requests.");
      const r = await backend.operatorRequest(entry.trim(), oneLine(reason));
      onSent({ inboxId: r.inbox_id, entryId: r.entry_id, reason: r.reason, at: Date.now() });
    } catch (e) {
      setConfirming(false);
      setError(e instanceof ApiError || e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="desk-req" aria-label="Requisition slip" data-testid="requisition">
      <div className="desk-req-head">
        <span>REQUISITION</span>
        <span className="desk-req-sub">one document · one reason · one unit</span>
        <button type="button" className="desk-btn-quiet" onClick={onClose} disabled={busy}>
          Close
        </button>
      </div>
      <label className="desk-req-row">
        <span>Entry</span>
        <input
          list="desk-req-entries"
          value={entry}
          onChange={(e) => {
            setEntry(e.target.value);
            setConfirming(false);
          }}
          placeholder="GJ-…"
          className="desk-req-input font-mono"
          aria-label="Entry id"
          disabled={busy}
        />
        <datalist id="desk-req-entries">
          {choices.map((id) => (
            <option key={id} value={id} />
          ))}
        </datalist>
      </label>
      <div className="desk-req-hint">
        {choices.length
          ? `${choices.length} entr${choices.length === 1 ? "y" : "ies"} of this file have no document yet: ${choices.slice(0, 4).join(", ")}${choices.length > 4 ? ", …" : ""}`
          : "Every entry of this file already has a document; type another entry id if you need one."}
      </div>
      <label className="desk-req-row">
        <span>Reason</span>
        <textarea
          value={reason}
          onChange={(e) => {
            setReason(e.target.value);
            setConfirming(false);
          }}
          rows={2}
          maxLength={REASON_MAX * 2}
          placeholder="What this document should show, in one line"
          className="desk-req-input"
          aria-label="Reason"
          disabled={busy}
        />
      </label>
      <div className="desk-req-hint">
        {length}/{REASON_MAX} · at least {REASON_MIN} characters
      </div>
      {confirming ? (
        <div className="desk-req-confirm">
          <p data-testid="requisition-confirm">
            {requisitionConfirmation(entry, reason, snapshot.dataset, snapshot.profile, unitsLeft)}
          </p>
          <div className="flex gap-2">
            <button type="button" className="desk-btn-red" disabled={busy} onClick={send}>
              {busy ? "Sending…" : "Send to the loop"}
            </button>
            <button type="button" className="desk-btn-quiet" disabled={busy} onClick={() => setConfirming(false)}>
              Change it
            </button>
          </div>
        </div>
      ) : (
        <button type="button" className="desk-btn-quiet self-start" onClick={check} disabled={busy}>
          Check the slip
        </button>
      )}
      {error && (
        <p role="alert" className="desk-error">
          {error}
        </p>
      )}
    </section>
  );
}
