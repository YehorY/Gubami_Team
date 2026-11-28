"use client";

import { useState } from "react";
import type { Backend } from "@/data/backend";
import type { Evidence, Finding, Hypothesis, RunEvent, Snapshot } from "@/domain/contract";
import { ACCUSATION_LIMITS, schemeDescription } from "@/domain/schemes";
import {
  findNode,
  formatRef,
  humanize,
  money,
  pointsChange,
  roleLines,
  stateLine,
} from "@/domain/view";
import { Caps, docStatus, SectionTitle, StateChip, type ViewerTarget } from "./ui";

export interface PanelActions {
  review: (findingId: string, decision: "approved" | "rejected", reason?: string) => Promise<void>;
  openSource: (target: ViewerTarget) => void;
  openTray: () => void;
}

interface Props {
  snapshot: Snapshot;
  runlog: RunEvent[];
  hypothesis: Hypothesis | undefined;
  backend: Backend;
  actions: PanelActions;
}

export function Panel({ snapshot, runlog, hypothesis: h, backend, actions }: Props) {
  // Gaps and policies open on demand; the case itself is always on screen.
  const [details, setDetails] = useState(false);

  if (!h) {
    return (
      <aside className="flex w-[520px] flex-none items-center justify-center border-l border-line bg-bg p-10 text-center text-[13.5px] text-ink3">
        No hypothesis to show. The panel fills in when the investigation forms its first hypothesis.
      </aside>
    );
  }

  const currency = snapshot.labels.currency;
  const subject = findNode(snapshot, h.subject_id);
  const change = pointsChange(runlog, h.hypothesis_id);
  const loss = h.severity.verified_loss;
  const findings = snapshot.findings.filter((f) => f.hypothesis_id === h.hypothesis_id);
  const policies = h.policy_refs.map(
    (id) => snapshot.policies.find((p) => p.policy_id === id) ?? { policy_id: id, value: null, source: "unknown", ref: null },
  );
  const flagged = new Set([...(h.disclosure_refs ?? []), ...(h.delegation_refs ?? [])]);
  const tag = (e: Evidence) =>
    h.disclosure_refs?.includes(e.evidence_id)
      ? "declared interest"
      : h.delegation_refs?.includes(e.evidence_id)
        ? "delegation on record"
        : undefined;
  const fromData = h.supporting_evidence.filter((e) => e.source !== "document" && !flagged.has(e.evidence_id));
  const fromDocuments = h.supporting_evidence.filter((e) => e.source === "document" && !flagged.has(e.evidence_id));
  const against = [
    ...h.counter_evidence,
    ...h.supporting_evidence.filter((e) => flagged.has(e.evidence_id)),
  ];
  const description = schemeDescription(h.scheme);

  return (
    <aside className="flex min-h-0 w-[520px] flex-none flex-col border-l border-line bg-bg">
      <div className="flex-1 overflow-auto">
        <div className="flex flex-col gap-3.5 border-b border-line bg-surface px-5 py-4">
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <div className="text-xs text-ink3">
                <span className="font-mono">{h.hypothesis_id}</span> · hypothesis · rank {h.rank ?? "—"}
              </div>
              <div className={`text-[21px] leading-[1.2] font-semibold ${subject?.label ? "" : "italic"}`}>
                {subject?.label ?? "(no title in ledger)"}
              </div>
              <div className="text-[13px] text-ink2">
                {humanize(subject?.subject_kind ?? "unknown")}
                {subject?.in_registry === false ? ", not in the registry" : ""} · scheme:{" "}
                <strong className="font-semibold text-ink">{humanize(h.scheme)}</strong>
              </div>
            </div>
            <span className="flex-none">
              <StateChip state={h.state} large />
            </span>
          </div>
          <div className="grid grid-cols-[150px_1px_1fr] gap-4">
            <div className="flex flex-col gap-1">
              <Caps>Evidence points</Caps>
              <span className="font-mono text-[34px] leading-none font-semibold">{h.evidence_points}</span>
              <span className="text-xs text-ink3">
                {change ? `${change.before} → ${change.after} at step ${change.step}` : "from the data only"}
              </span>
              <details className="text-xs text-ink3">
                <summary className="cursor-pointer underline underline-offset-2">what is this?</summary>
                <p className="mt-1 text-pretty">
                  How well supported, not a probability. Each supporting item adds 1, 3, 9 or 27 points by
                  level; levels 1 and 2 are capped. Counter evidence adds nothing.
                </p>
              </details>
            </div>
            <div className="bg-line" />
            <div className="flex flex-col gap-1.5">
              <Caps>Severity · four numbers</Caps>
              <div className="grid grid-cols-2 gap-x-3.5 gap-y-1.5">
                <Num value={money(h.severity.suspected_exposure, currency)} label="suspected exposure" />
                <Num value={loss == null ? "not verified" : money(loss, currency)} label="verified loss" muted={loss == null} />
                <Num value={h.severity.duration_days ?? "—"} label="duration, days" />
                <Num value={h.severity.flagged_entry_count} label="flagged entries" />
              </div>
            </div>
          </div>
        </div>

        <div className="flex flex-col gap-[22px] px-5 pt-4 pb-7">
          <section className="flex flex-col gap-2">
            <SectionTitle title="What it is" />
            <div className="rounded border border-line2 bg-surface px-3 py-[9px] text-[13.5px] text-pretty">
              <strong className="font-semibold">{humanize(h.scheme)}</strong>
              {description ? `: ${description}` : ". No description on file for this scheme."}
            </div>
          </section>

          <section className="flex flex-col gap-2">
            <SectionTitle title="In the ledger" sub="What the data shows. A hint, not proof." />
            <EvidenceList items={fromData} open={actions.openSource} empty="No evidence from the data." />
            <Entries snapshot={snapshot} hypothesis={h} open={actions.openSource} />
          </section>

          <section className="flex flex-col gap-2">
            <SectionTitle
              title="What proves it"
              sub="From requested documents, in order. Only these can carry an accusation."
            />
            <EvidenceList
              items={fromDocuments}
              open={actions.openSource}
              numbered
              solid
              empty="No document evidence yet. Nothing here can carry an accusation."
            />
          </section>

          <section className="flex flex-col gap-2">
            <SectionTitle
              title="The innocent reading"
              sub="Counter evidence, declared interests and delegations on record. Same weight on screen."
            />
            <EvidenceList
              items={against}
              open={actions.openSource}
              accent="var(--green)"
              tag={tag}
              solid
              empty="Nothing found that speaks against this hypothesis."
            />
          </section>

          <People snapshot={snapshot} hypothesis={h} />

          {(h.gaps.length > 0 || policies.length > 0) && (
            <section className="flex flex-col gap-2">
              <button
                type="button"
                aria-expanded={details}
                onClick={() => setDetails(!details)}
                className="flex items-baseline justify-between text-left"
              >
                <SectionTitle
                  title="Gaps and policies"
                  sub={`${h.gaps.length} could not be checked · ${policies.length} policies referenced`}
                />
                <span className="text-[13px] text-ink2">{details ? "Hide ▴" : "Show ▾"}</span>
              </button>
              {details &&
                h.gaps.map((gap) => (
                  <div
                    key={gap}
                    className="flex gap-2 rounded border border-dotted border-ink3 bg-surface px-3 py-2 text-[13px]"
                  >
                    <span className="text-ink3">∅</span>
                    <span>{gap}</span>
                  </div>
                ))}
              {details &&
                policies.map((p) => (
                  <div
                    key={p.policy_id}
                    className="flex flex-col gap-[3px] rounded border border-line2 bg-surface px-3 py-[9px]"
                  >
                    <div className="flex justify-between gap-2.5 text-[13.5px]">
                      <span className="font-semibold">{humanize(p.policy_id.replace(":", ", "))}</span>
                      <span className={`font-mono font-semibold ${p.value == null ? "text-ink3" : ""}`}>
                        {p.value ?? "unknown"}
                      </span>
                    </div>
                    <div className={`text-[12.5px] text-ink2 ${p.ref?.passage ? "italic" : ""}`}>
                      {p.ref?.passage
                        ? `“${p.ref.passage}”`
                        : p.value == null
                          ? "No value found. Every check that needs it is off."
                          : ""}
                    </div>
                    <div className="text-xs text-ink3">
                      source: {p.source}
                      {p.ref && (
                        <button
                          type="button"
                          onClick={() => actions.openSource({ ref: p.ref })}
                          className="ml-1.5 font-mono underline underline-offset-2"
                        >
                          {formatRef({ ...p.ref, passage: undefined })} ↗
                        </button>
                      )}
                    </div>
                  </div>
                ))}
            </section>
          )}

          <section className="flex flex-col gap-2">
            <SectionTitle
              title="Finding"
              sub="One person held responsible under this hypothesis. Displayed as prepared; nothing here can be edited."
            />
            {noFindingLines(snapshot, h, findings).map((line) => (
              <div key={line} className="rounded border border-line bg-surface2 px-3 py-2 text-[13px] text-ink3">
                {line}
              </div>
            ))}
            {findings.map((f) => (
              <FindingCard key={f.finding_id} snapshot={snapshot} finding={f} backend={backend} review={actions.review} />
            ))}
          </section>
        </div>
      </div>
      <Tray snapshot={snapshot} open={actions.openTray} />
    </aside>
  );
}

function Num({ value, label, muted }: { value: React.ReactNode; label: string; muted?: boolean }) {
  return (
    <div>
      <div className={`font-mono text-base font-semibold ${muted ? "text-ink3" : ""}`}>{value}</div>
      <div className="text-[11.5px] text-ink3">{label}</div>
    </div>
  );
}

function People({ snapshot, hypothesis: h }: { snapshot: Snapshot; hypothesis: Hypothesis }) {
  return (
    <section className="flex flex-col gap-2">
      <SectionTitle
        title="Who is tied to it, and the trap"
        sub="Role and state per person. A name on the ledger lines is not responsibility."
      />
      {h.persons.length === 0 && (
        <div className="rounded border border-dashed border-line2 bg-surface px-3.5 py-3 text-[13px] text-ink2">
          {snapshot.labels.person_level
            ? "No person is tied to these entries."
            : "This dataset has no person-level data. Hypotheses only: no person can be flagged and no finding can be prepared."}
        </div>
      )}
      <div className="grid grid-cols-2 gap-2.5">
        {h.persons.map((p) => {
          const node = findNode(snapshot, p.person_id);
          const edge = snapshot.edges.find((e) => e.person_id === p.person_id && e.subject_id === h.subject_id);
          const state = edge?.state ?? node?.state ?? "UNFLAGGED";
          const grey = state === "UNFLAGGED";
          const roles = edge ? roleLines(edge.roles) : p.roles.map(humanize);
          const hasFinding = snapshot.findings.some(
            (f) => f.hypothesis_id === h.hypothesis_id && f.person_id === p.person_id,
          );
          const note = edge?.hidden_links.length
            ? `Link: ${edge.hidden_links.map((l) => humanize(l.type)).join(", ")}.`
            : grey && !hasFinding
              ? "The trap: named on the ledger lines, no finding against them."
              : "";
          return (
            <div
              key={p.person_id}
              className={`flex flex-col gap-[7px] rounded px-3 py-[11px] ${
                grey ? "bg-surface2 text-ink3" : "bg-surface"
              }`}
              style={{
                border: grey
                  ? "1px solid var(--line)"
                  : `2px ${state === "SUSPICION" ? "dashed" : "solid"} ${stateLine(state)}`,
              }}
            >
              <div>
                <div className="text-[14.5px] font-semibold">{node?.label ?? p.person_id}</div>
                <div className="text-xs text-ink3">
                  {node?.title ?? "no title on record"} ·{" "}
                  <span className="font-mono whitespace-nowrap">{p.person_id}</span>
                </div>
              </div>
              <span className="self-start">
                <StateChip state={state} />
              </span>
              <div className="flex flex-col gap-0.5 text-[13px]">
                {roles.map((role) => (
                  <span key={role}>{role}</span>
                ))}
              </div>
              {note && (
                <div className={`text-[12.5px] text-pretty ${grey ? "" : "font-semibold text-ink"}`}>{note}</div>
              )}
            </div>
          );
        })}
      </div>
    </section>
  );
}

function EvidenceList(props: {
  items: Evidence[];
  open: (target: ViewerTarget) => void;
  empty: string;
  accent?: string;
  /** Solid border: this evidence can decide something. Dashed: a hint from the data. */
  solid?: boolean;
  numbered?: boolean;
  tag?: (e: Evidence) => string | undefined;
}) {
  const accent = props.accent ?? "var(--ink)";
  if (props.items.length === 0) {
    return (
      <div className="rounded border border-dashed border-line2 bg-surface px-3 py-2 text-[13px] text-ink3">
        {props.empty}
      </div>
    );
  }
  return (
    <ol
      className="rounded bg-surface"
      style={{ border: props.solid ? `1.5px solid ${accent}` : "1px dashed var(--line2)" }}
    >
      {props.items.map((e, i) => {
        const label = props.tag?.(e);
        return (
          <li key={e.evidence_id} className="grid grid-cols-[58px_1fr] gap-2.5 border-line px-3 py-[9px] not-first:border-t">
            <div className="flex flex-col gap-[3px]">
              {props.numbered && <span className="font-mono text-[11.5px] font-semibold">Step {i + 1}</span>}
              <span className="flex gap-0.5">
                {[1, 2, 3, 4].map((n) => (
                  <span
                    key={n}
                    className="size-[9px]"
                    style={{ border: `1px solid ${accent}`, background: n <= e.level ? accent : "transparent" }}
                  />
                ))}
              </span>
              <span className="text-[11.5px] text-ink2">Level {e.level}</span>
            </div>
            <div className="flex min-w-0 flex-col gap-[3px]">
              <span className="text-[13.5px] text-pretty">{e.summary}</span>
              <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11.5px]">
                <span className="text-ink3">{humanize(e.source)}</span>
                {label && (
                  <span className="rounded-[3px] border px-1.5 font-semibold" style={{ color: accent, borderColor: accent }}>
                    {label}
                  </span>
                )}
                {e.ref && (
                  <button
                    type="button"
                    onClick={() => props.open({ ref: e.ref, summary: e.summary, level: e.level, source: e.source })}
                    className="text-left font-mono underline underline-offset-2"
                  >
                    {formatRef(e.ref)} · view ↗
                  </button>
                )}
              </span>
            </div>
          </li>
        );
      })}
    </ol>
  );
}

function Entries(props: { snapshot: Snapshot; hypothesis: Hypothesis; open: (target: ViewerTarget) => void }) {
  const { snapshot, hypothesis: h } = props;
  const [expanded, setExpanded] = useState<string | null>(null);
  const currency = snapshot.labels.currency;
  const entries = snapshot.entries.filter((e) => h.entry_ids.includes(e.entry_id));
  const name = (id: string | null | undefined) => (id ? (findNode(snapshot, id)?.label ?? id) : "missing");

  if (entries.length === 0) {
    return (
      <div className="text-[12.5px] text-ink3">
        {h.severity.flagged_entry_count} flagged entries. Their detail is not in this snapshot.
      </div>
    );
  }
  return (
    <div className="rounded border border-line2 bg-surface">
      {entries.map((e) => {
        const open = expanded === e.entry_id;
        const docs = snapshot.documents.filter((d) => d.entry_id === e.entry_id);
        return (
          <div key={e.entry_id} className="flex flex-col gap-[3px] border-line px-3 py-2 not-first:border-t">
            <button
              type="button"
              aria-expanded={open}
              onClick={() => setExpanded(open ? null : e.entry_id)}
              className="flex items-baseline gap-2.5 text-left"
            >
              <span className="text-[10px] text-ink3">{open ? "▾" : "▸"}</span>
              <span className="font-mono text-[13px] font-semibold">{e.entry_id}</span>
              <span className="text-[12.5px] text-ink2">{e.date}</span>
              <span className="flex-1" />
              <span className="font-mono text-[13px] font-semibold">{money(e.amount, currency, true)}</span>
            </button>
            <div className="flex flex-wrap items-center gap-x-2.5 gap-y-0.5 pl-5 text-xs text-ink2">
              {e.invoice_no && <span className="font-mono">{e.invoice_no}</span>}
              <span>preparer {name(e.preparer_id)}</span>
              <span>approver {name(e.approver_id)}</span>
              {e.rule_ids && e.rule_ids.length > 0 && (
                <span className="text-ink3">flagged by: {e.rule_ids.map(humanize).join(", ")}</span>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 pl-5 text-xs">
              {docs.length === 0 && <span className="text-ink3">no document requested</span>}
              {docs.map((d, i) => {
                const status = docStatus(d.status);
                return (
                  <button
                    key={d.document_id ?? `${e.entry_id}-${i}`}
                    type="button"
                    onClick={() => props.open({ entryId: e.entry_id, documentId: d.document_id ?? undefined })}
                    className="font-semibold text-ink underline"
                  >
                    {status.mark} {d.document_id ?? "document"} {status.label} ↗
                  </button>
                );
              })}
            </div>
            {open && e.lines && (
              <div className="mt-[5px] mb-0.5 ml-5 grid grid-cols-[34px_1fr_auto] gap-x-2.5 gap-y-0.5 border border-line bg-surface2 px-2.5 py-[7px] font-mono text-xs">
                {e.lines.map((line) => (
                  <div key={line.line_id} className="contents">
                    <span className="text-ink3">{line.debit != null ? "Dr" : "Cr"}</span>
                    <span>{line.account}</span>
                    <span>{money(line.debit ?? line.credit, currency, true)}</span>
                  </div>
                ))}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

function noFindingLines(snapshot: Snapshot, h: Hypothesis, findings: Finding[]): string[] {
  if (!snapshot.labels.person_level) {
    return ["No finding can be prepared: this dataset has no person-level data."];
  }
  if (h.persons.length === 0) return ["No finding. No person is tied to these entries."];
  const lines = h.persons
    .filter((p) => !findings.some((f) => f.person_id === p.person_id))
    .map((p) => {
      const label = findNode(snapshot, p.person_id)?.label ?? p.person_id;
      const preparerOnly = p.roles.length === 1 && p.roles[0] === "preparer";
      return `${label}: no finding.${preparerOnly ? " Preparer only." : ""}`;
    });
  return findings.length === 0 && h.state === "CLEARED_FOR_HYPOTHESIS"
    ? ["No finding. Counter evidence cleared this hypothesis."]
    : lines;
}

function FindingCard(props: {
  snapshot: Snapshot;
  finding: Finding;
  backend: Backend;
  review: PanelActions["review"];
}) {
  const { snapshot, finding: f, backend } = props;
  const [pending, setPending] = useState<"approve" | "reject" | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const passed = f.verification_status === "passed";
  const accusation = snapshot.accusations.find((a) => a.finding_id === f.finding_id);
  const withdrawn = f.external_status === "withdrawn" || accusation?.status === "withdrawn";
  const sent = f.external_status === "accused";
  const decision = f.review.decision;
  const done = sent || withdrawn || decision != null;
  const canReview = passed && !backend.readOnly;

  async function submit(kind: "approved" | "rejected") {
    setBusy(true);
    setError(null);
    try {
      await props.review(f.finding_id, kind, kind === "rejected" ? reason.trim() : undefined);
      setPending(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  const result = accusation?.practice_result;
  const doneBox = withdrawn
    ? { text: "Withdrawn · accusation recalled", color: "var(--ink3)", bg: "transparent", strike: true }
    : sent
      ? {
          text: `■ Accused · sent${result ? ` · ${result.correct ? "correct" : "wrong"} · ${result.entries_matched} of ${result.entries_cited} entries matched` : " · result after the event"}`,
          color: "var(--red)",
          bg: "var(--red-bg)",
          strike: false,
        }
      : decision === "approved"
        ? { text: "▲ Approved for submission · in the tray, not sent", color: "var(--orange)", bg: "var(--orange-bg)", strike: false }
        : { text: `Rejected · reason: ${f.review.reason ?? "not given"}`, color: "var(--ink2)", bg: "transparent", strike: false };

  return (
    <div className="rounded border-[1.5px] border-ink bg-surface">
      <div className="flex items-center justify-between gap-2.5 border-b border-line px-3 py-2">
        <span className="text-sm font-semibold">
          <span className="font-mono">{f.finding_id}</span> · against {f.accusation.name}
        </span>
        <span
          className="rounded-[3px] border px-2 py-px text-xs font-semibold whitespace-nowrap"
          style={{
            color: passed ? "var(--green)" : f.verification_status === "failed" ? "var(--red)" : "var(--ink3)",
            borderColor: "currentColor",
          }}
        >
          Verification: {humanize(f.verification_status)}
        </span>
      </div>
      <div className="flex flex-col gap-2.5 px-3 py-2.5">
        <div>
          <Caps>Basis for responsibility</Caps>
          <div className="text-[13.5px] text-pretty">{f.responsibility_basis.map(humanize).join(", ")}</div>
        </div>
        <div className="flex flex-col gap-0.5 text-[12.5px]">
          {passed && <span className="text-ink2">✓ All verification checks passed</span>}
          {f.failed_checks.map((check) => (
            <span key={check} className="font-semibold text-red">
              ✕ {check}
            </span>
          ))}
        </div>
        <div className="border border-ink bg-surface2">
          <div className="bg-ink px-2.5 py-1 text-[11px] font-semibold uppercase tracking-[.07em] text-surface">
            Exactly what will be sent
          </div>
          <dl className="grid grid-cols-[96px_1fr] gap-x-2.5 gap-y-[5px] px-2.5 py-[9px] text-[12.5px]">
            <dt className="text-ink3">Name</dt>
            <dd className="font-semibold">{f.accusation.name}</dd>
            <dt className="text-ink3">Employee ID</dt>
            <dd className="font-mono">{f.accusation.employee_id}</dd>
            <dt className="text-ink3">Entry IDs</dt>
            <dd className="font-mono">
              {f.accusation.transaction_ids.join(", ")}
              <Within n={f.accusation.transaction_ids.length} range={ACCUSATION_LIMITS.entries} unit="entries" />
            </dd>
            <dt className="text-ink3">Document IDs</dt>
            <dd className="font-mono">
              {f.accusation.document_ids.join(", ") || "none"}
              <Within n={f.accusation.document_ids.length} range={ACCUSATION_LIMITS.documents} unit="documents" />
            </dd>
            <dt className="text-ink3">Reasoning</dt>
            <dd className="text-pretty">
              {f.accusation.reasoning}
              <Within n={f.accusation.reasoning.length} range={ACCUSATION_LIMITS.reasoning} unit="characters" />
            </dd>
          </dl>
        </div>
        <div className="flex flex-col gap-2 border-t border-dashed border-line2 pt-2.5">
          <Caps>Review · your decision</Caps>
          {done ? (
            <div
              className="rounded border-[1.5px] px-3 py-[9px] text-[13.5px] font-semibold"
              style={{
                color: doneBox.color,
                borderColor: doneBox.color,
                background: doneBox.bg,
                textDecoration: doneBox.strike ? "line-through" : "none",
              }}
            >
              {doneBox.text}
            </div>
          ) : pending === "approve" ? (
            <div className="flex flex-col gap-2 rounded border-[1.5px] border-orange bg-orange-bg px-3 py-2.5">
              <span className="text-[13.5px]">
                Approve <strong>{f.finding_id}</strong> for submission? It moves to the tray. Nothing is sent yet.
              </span>
              <div className="flex gap-2.5">
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => submit("approved")}
                  className="rounded-[5px] bg-orange px-3.5 py-2 text-sm font-semibold text-white"
                >
                  Confirm approve
                </button>
                <button type="button" onClick={() => setPending(null)} className="rounded-[5px] border border-line2 bg-surface px-3.5 py-2 text-sm">
                  Cancel
                </button>
              </div>
            </div>
          ) : pending === "reject" ? (
            <div className="flex flex-col gap-2 rounded border-[1.5px] border-ink px-3 py-2.5">
              <label htmlFor={`reason-${f.finding_id}`} className="text-[13.5px]">
                Reject <strong>{f.finding_id}</strong>. A reason is required.
              </label>
              <textarea
                id={`reason-${f.finding_id}`}
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                placeholder="Reason for rejection"
                className="min-h-[54px] resize-y rounded border border-line2 bg-surface px-[9px] py-[7px] text-[13.5px]"
              />
              <div className="flex gap-2.5">
                <button
                  type="button"
                  disabled={busy || !reason.trim()}
                  onClick={() => submit("rejected")}
                  className="rounded-[5px] border-[1.5px] border-ink bg-ink px-3.5 py-2 text-sm font-semibold text-surface"
                >
                  Confirm reject
                </button>
                <button type="button" onClick={() => setPending(null)} className="rounded-[5px] border border-line2 bg-surface px-3.5 py-2 text-sm">
                  Cancel
                </button>
              </div>
            </div>
          ) : (
            <div className="flex items-center gap-2.5">
              <button
                type="button"
                disabled={!canReview}
                onClick={() => setPending("approve")}
                className="rounded-[5px] border-[1.5px] border-ink bg-ink px-4 py-[9px] text-sm font-semibold text-surface"
              >
                Approve…
              </button>
              <button
                type="button"
                disabled={!canReview}
                onClick={() => {
                  setReason("");
                  setPending("reject");
                }}
                className="rounded-[5px] border-[1.5px] border-ink bg-surface px-4 py-[9px] text-sm font-semibold"
              >
                Reject…
              </button>
              <span className="text-[12.5px] text-ink3">
                {!passed
                  ? `Disabled: verification ${humanize(f.verification_status)}.`
                  : backend.readOnly
                    ? "Disabled: read-only snapshot."
                    : "Not reviewed. Each asks for confirmation."}
              </span>
            </div>
          )}
          {error && <div className="text-[12.5px] font-semibold text-red">{error}</div>}
        </div>
      </div>
    </div>
  );
}

/** Shows a count against the range the organisers accept; red when it would be rejected. */
function Within({ n, range, unit }: { n: number; range: readonly [number, number]; unit: string }) {
  const ok = n >= range[0] && n <= range[1];
  return (
    <span className={`mt-0.5 block font-sans text-[11.5px] ${ok ? "text-ink3" : "font-semibold text-red"}`}>
      {n} {n === 1 ? unit.replace(/(ie)?s$/, (m) => (m === "ies" ? "y" : "")) : unit} · allowed {range[0]}–{range[1]}
      {ok ? "" : " · would be rejected"}
    </span>
  );
}

function Tray({ snapshot, open }: { snapshot: Snapshot; open: () => void }) {
  const approved = snapshot.findings.filter(
    (f) => f.review.decision === "approved" && f.external_status === "not_accused",
  ).length;
  const sent = snapshot.accusations.filter((a) => a.status !== "not_sent").length;
  const s = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;
  return (
    <div
      className="flex flex-none items-center gap-3 border-t-[1.5px] bg-surface px-5 py-2.5"
      style={{ borderColor: approved ? "var(--orange)" : "var(--line2)" }}
    >
      <Caps>Tray</Caps>
      <span className={`text-[13.5px] font-semibold ${approved ? "text-orange" : "text-ink3"}`}>
        {approved
          ? `${s(approved, "finding")} approved for submission`
          : sent
            ? `${s(sent, "accusation")} sent`
            : "0 findings approved"}
      </span>
      <span className="flex-1" />
      <button
        type="button"
        disabled={!approved && !sent}
        onClick={open}
        className={`rounded-[5px] border-[1.5px] bg-surface px-3.5 py-[7px] text-[13.5px] font-semibold ${
          approved ? "border-orange text-orange" : "border-ink text-ink"
        }`}
      >
        {approved ? "Review batch…" : "View results"}
      </button>
    </div>
  );
}
