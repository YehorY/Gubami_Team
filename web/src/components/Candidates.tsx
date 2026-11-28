"use client";

import { useState } from "react";
import type { Backend } from "@/data/backend";
import type { Candidate, Snapshot } from "@/domain/contract";
import { REASON_LIMITS, REASON_RULES, reasonProblems } from "@/domain/promotion";
import { findNode } from "@/domain/view";
import { Caps, SeverityLine } from "./ui";

interface Props {
  snapshot: Snapshot;
  candidate: Candidate;
  backend: Backend;
  /** Runs a backend action, then reloads the snapshot. */
  run: (action: () => Promise<unknown>) => Promise<void>;
  /** Opens another case (an accomplice's primary). */
  select?: (hypothesisId: string) => void;
}

const field = "rounded border border-line2 bg-surface px-2 py-1.5 text-base";
const primary = "rounded-md border-[1.5px] px-4 py-1.5 text-base font-semibold";

const when = (iso: string) => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
};

/**
 * A strong candidate (task 19a): never accused automatically. The auditor sees what no document
 * shows, acknowledges every open check, and may promote it by a recorded, reasoned decision.
 * Promoting sends nothing and authorises nothing.
 */
export function CandidateCard({ snapshot, candidate: c, backend, run, select }: Props) {
  const name = findNode(snapshot, c.person_id)?.label ?? c.person_id;
  const promotion = c.promotion;
  const standing = !!promotion?.current;

  return (
    <div
      id={`candidate-${c.person_id}`}
      className="flex flex-col gap-2.5 rounded-md border-[1.5px] border-dashed bg-surface px-4 py-3"
      style={{ borderColor: "var(--amber-line)" }}
    >
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <Caps>
          {c.kind === "accomplice" ? "Possible accomplice" : "Strong candidate"} · not accused automatically
        </Caps>
        <span className="text-base font-semibold">{name}</span>
        <span className="font-mono text-xs text-ink3">{c.person_id}</span>
        {standing && (
          <span className="rounded-sm border border-ink px-1.5 text-2xs font-semibold uppercase">promoted</span>
        )}
      </div>
      {c.accomplice_of && <ActedWith snapshot={snapshot} candidate={c} select={select} />}
      {c.severity && <SeverityLine severity={c.severity} />}
      <div className="flex flex-col gap-0.5">
        <span className="text-sm font-semibold">No document shows</span>
        <ul className="list-disc pl-5 text-sm">
          {c.missing_elements.map((m) => (
            <li key={m}>{m}</li>
          ))}
          {c.missing_elements.length === 0 && <li className="text-ink3">nothing named</li>}
        </ul>
      </div>
      {c.refusals.length > 0 && (
        <div className="flex flex-col gap-0.5 rounded border border-line2 bg-surface2 px-3 py-2">
          <span className="text-sm font-semibold">Cannot be promoted as it stands</span>
          <ul className="list-disc pl-5 text-sm text-ink2">
            {c.refusals.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        </div>
      )}
      {promotion && (
        <div className={`flex flex-col gap-0.5 text-sm ${promotion.current ? "" : "text-ink3"}`}>
          <span>
            <span className="font-semibold">
              {promotion.current ? "Promoted" : "Promotion lapsed: the evidence changed"}
            </span>{" "}
            by {promotion.promoted_by} · {when(promotion.at)}
          </span>
          <span className="text-pretty">Reason: {promotion.reason}</span>
        </div>
      )}
      {!backend.readOnly && c.promotable && !standing && <PromoteForm {...{ snapshot, candidate: c, backend, run, name }} />}
      {!backend.readOnly && standing && <RevokeForm {...{ candidate: c, backend, run }} />}
      {backend.readOnly && c.promotable && !standing && (
        <span className="text-sm text-ink3">Promotion needs a live backend (read-only snapshot).</span>
      )}
    </div>
  );
}

function PromoteForm({ snapshot, candidate: c, backend, run, name }: Props & { name: string }) {
  const [open, setOpen] = useState(false);
  const [acked, setAcked] = useState<Set<string>>(new Set());
  const [by, setBy] = useState("");
  const [reason, setReason] = useState("");
  const [employeeNo, setEmployeeNo] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const others = snapshot.nodes
    .filter((n) => n.kind === "person" && n.person_id !== c.person_id && n.label)
    .map((n) => n.label!);
  const problems = reason ? reasonProblems(reason, others) : [];
  const ready =
    acked.size === c.checks.length && by.trim() !== "" && employeeNo.trim() !== "" && reason !== "" && problems.length === 0;

  if (!open) {
    return (
      <div className="flex items-center gap-3">
        <button type="button" onClick={() => setOpen(true)} className={`${primary} border-ink bg-surface`}>
          Promote to a finding…
        </button>
        <span className="text-sm text-ink3">A recorded decision of yours. It sends nothing and authorises nothing.</span>
      </div>
    );
  }

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      await run(async () => {
        const answer = await backend.promote(c.hypothesis_id, {
          person_id: c.person_id,
          promoted_by: by.trim(),
          reason,
          acknowledged_checks: c.checks,
          case_fingerprint: c.case_fingerprint,
          employee_no: employeeNo.trim(),
        });
        setNotice(answer.notice ?? "Promotion recorded. The finding appears after the next export.");
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col gap-3 border-t border-line pt-2.5">
      {c.checks.length > 0 && (
        <fieldset className="flex flex-col gap-1">
          <legend className="text-sm font-semibold">Acknowledge every open check</legend>
          {c.checks.map((check) => (
            <label key={check} className="flex cursor-pointer items-start gap-2 text-sm">
              <input
                type="checkbox"
                checked={acked.has(check)}
                onChange={(e) => {
                  const next = new Set(acked);
                  if (e.target.checked) next.add(check);
                  else next.delete(check);
                  setAcked(next);
                }}
                className="mt-0.5 size-4 flex-none accent-ink"
              />
              <span className="text-pretty">{check}</span>
            </label>
          ))}
        </fieldset>
      )}
      <div className="flex flex-col gap-1">
        <label htmlFor={`reason-${c.hypothesis_id}`} className="text-sm font-semibold">
          Your reason, in your own words. It is quoted at the end of the accusation.
        </label>
        <ul className="list-disc pl-5 text-xs text-ink2">
          {REASON_RULES.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
        <textarea
          id={`reason-${c.hypothesis_id}`}
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          placeholder={`Why ${name} is responsible, from what the documents above show`}
          className={`${field} min-h-20 max-w-[720px] resize-y`}
        />
        <span className={`text-xs ${problems.length ? "text-red" : "text-ink3"}`}>
          {reason.length} of {REASON_LIMITS[0]}–{REASON_LIMITS[1]} characters
          {problems.length > 0 && ` · ${problems.join(" ")}`}
        </span>
      </div>
      <div className="flex flex-wrap gap-3">
        <label className="flex flex-col gap-1 text-sm">
          <span className="font-semibold">Your name</span>
          <input value={by} onChange={(e) => setBy(e.target.value)} autoComplete="name" className={field} />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          <span className="font-semibold">Employee number of {name}, typed from the staff directory</span>
          <input
            value={employeeNo}
            onChange={(e) => setEmployeeNo(e.target.value)}
            inputMode="numeric"
            autoComplete="off"
            className={`${field} w-48 font-mono`}
          />
        </label>
      </div>
      <div className="flex items-center gap-3">
        <button type="button" onClick={() => setOpen(false)} className="rounded-md border border-line2 bg-surface px-3.5 py-1.5 text-base">
          Cancel
        </button>
        <button
          type="button"
          disabled={!ready || busy}
          onClick={submit}
          className={`${primary} border-accent bg-accent text-on-accent`}
        >
          Record the promotion
        </button>
        {!ready && (
          <span className="text-sm text-ink3">
            {acked.size < c.checks.length ? `${c.checks.length - acked.size} checks not acknowledged. ` : ""}
            Every field is required.
          </span>
        )}
      </div>
      {notice && <div className="text-sm font-semibold text-green">{notice}</div>}
      {error && <div className="text-sm font-semibold text-red">{error}</div>}
    </div>
  );
}

function RevokeForm({ candidate: c, backend, run }: Omit<Props, "snapshot">) {
  const [open, setOpen] = useState(false);
  const [by, setBy] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!open) {
    return (
      <button type="button" onClick={() => setOpen(true)} className="self-start text-sm underline underline-offset-2">
        Revoke the promotion…
      </button>
    );
  }
  return (
    <div className="flex flex-col gap-2 border-t border-line pt-2.5">
      <span className="text-sm">Revoking also revokes a pending authorisation of its finding.</span>
      <div className="flex flex-wrap gap-3">
        <input value={by} onChange={(e) => setBy(e.target.value)} placeholder="Your name" aria-label="Your name" className={field} />
        <input
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          placeholder="Reason"
          aria-label="Reason for revoking"
          className={`${field} min-w-[320px] flex-1`}
        />
      </div>
      <div className="flex gap-3">
        <button type="button" onClick={() => setOpen(false)} className="rounded-md border border-line2 bg-surface px-3.5 py-1.5 text-base">
          Cancel
        </button>
        <button
          type="button"
          disabled={busy || !by.trim() || !reason.trim()}
          onClick={async () => {
            setBusy(true);
            setError(null);
            try {
              await run(() =>
                backend.revokePromotion(c.hypothesis_id, { person_id: c.person_id, revoked_by: by.trim(), reason: reason.trim() }),
              );
              setOpen(false);
            } catch (e) {
              setError(e instanceof Error ? e.message : String(e));
            } finally {
              setBusy(false);
            }
          }}
          className={`${primary} border-ink bg-surface`}
        >
          Revoke
        </button>
      </div>
      {error && <div className="text-sm font-semibold text-red">{error}</div>}
    </div>
  );
}

/** Task 37: "acted together with <primary>", with a link to the primary's case. */
function ActedWith({
  snapshot,
  candidate: c,
  select,
}: {
  snapshot: Snapshot;
  candidate: Candidate;
  select?: (hypothesisId: string) => void;
}) {
  const link = c.accomplice_of!;
  const primary = findNode(snapshot, link.person_id)?.label ?? link.person_id;
  const elsewhere = link.hypothesis_id !== c.hypothesis_id;
  return (
    <div className="flex flex-wrap items-baseline gap-x-2 text-sm" data-testid="acted-with">
      <span>
        Acted together with <strong>{primary}</strong>
        {link.relation === "instructing_superior" ? " (their superior, who instructed it)" : ""}. Promoting needs the
        auditor&apos;s own judgement that the two acted together.
      </span>
      {elsewhere && select && (
        <button
          type="button"
          onClick={() => select(link.hypothesis_id)}
          className="font-semibold underline underline-offset-2"
        >
          {primary}&apos;s case →
        </button>
      )}
    </div>
  );
}
