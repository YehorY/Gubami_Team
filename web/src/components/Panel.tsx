"use client";

import { useState } from "react";
import type { Backend } from "@/data/backend";
import type { Evidence, Finding, Hypothesis, RunEvent, Snapshot } from "@/domain/contract";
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
  // Variant 3 ("calm"): evidence, gaps, policies and entries open on demand.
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
  const entries = snapshot.entries.filter((e) => h.entry_ids.includes(e.entry_id));
  const served = entries.filter((e) =>
    snapshot.documents.some((d) => d.entry_id === e.entry_id && d.status === "served"),
  ).length;
  const top = (items: Evidence[]) =>
    items.length ? `· highest level ${Math.max(...items.map((e) => e.level))}` : "";
  const unknownPolicies = policies.filter((p) => p.value == null).length;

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
          <People snapshot={snapshot} hypothesis={h} />

          {details ? (
            <>
              <EvidenceSection
                title="Supporting evidence"
                sub="Grouped by source. Dashed: from the data. Solid: from a requested document."
                items={h.supporting_evidence}
                accent="var(--ink)"
                open={actions.openSource}
              />
              <EvidenceSection
                title="Counter evidence"
                sub="Speaks against the hypothesis. Same format, same weight on screen."
                items={h.counter_evidence}
                accent="var(--green)"
                open={actions.openSource}
              />
              {h.gaps.length > 0 && (
                <section className="flex flex-col gap-2">
                  <SectionTitle title="Gaps" sub="What could not be checked." />
                  {h.gaps.map((gap) => (
                    <div
                      key={gap}
                      className="flex gap-2 rounded border border-dotted border-ink3 bg-surface px-3 py-2 text-[13px]"
                    >
                      <span className="text-ink3">∅</span>
                      <span>{gap}</span>
                    </div>
                  ))}
                </section>
              )}
              {policies.length > 0 && (
                <section className="flex flex-col gap-2">
                  <SectionTitle title="Policies referenced" />
                  {policies.map((p) => (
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
              <Entries snapshot={snapshot} hypothesis={h} open={actions.openSource} />
              <button
                type="button"
                onClick={() => setDetails(false)}
                className="self-start rounded border border-line2 bg-surface px-3 py-1.5 text-[13px] text-ink2"
              >
                Hide details ▴
              </button>
            </>
          ) : (
            <section className="flex flex-col rounded border border-line2 bg-surface">
              {[
                ["Supporting evidence", h.supporting_evidence.length, top(h.supporting_evidence)],
                ["Counter evidence", h.counter_evidence.length, top(h.counter_evidence)],
                ["Gaps", h.gaps.length, ""],
                ["Policies referenced", policies.length, unknownPolicies ? `· ${unknownPolicies} unknown value` : ""],
                ["Entries", h.severity.flagged_entry_count, served ? `· ${served} document served` : ""],
              ].map(([label, n, note]) => (
                <div key={label} className="flex justify-between gap-3 border-b border-line px-3 py-[9px] text-[13.5px]">
                  <span>{label}</span>
                  <span className="whitespace-nowrap text-ink2">
                    <span className="font-mono font-semibold text-ink">{n}</span> {note}
                  </span>
                </div>
              ))}
              <button
                type="button"
                onClick={() => setDetails(true)}
                className="px-3 py-[9px] text-left text-[13.5px] font-semibold"
              >
                Show evidence, gaps, policies and entries ▾
              </button>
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
        title="People on this hypothesis"
        sub="Role and state per person. Preparing an entry is not responsibility."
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
          const note = edge?.hidden_links.length
            ? `Hidden link: ${edge.hidden_links.map((l) => humanize(l.type)).join(", ")}.`
            : p.roles.length === 1 && p.roles[0] === "preparer"
              ? "Preparer only."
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

const SOURCES: [string, string, string][] = [
  ["registry", "Registry", "from the data"],
  ["history", "History", "from the data"],
  ["document", "Document", "requested document · can carry an accusation"],
];

function EvidenceSection(props: {
  title: string;
  sub: string;
  items: Evidence[];
  accent: string;
  open: (target: ViewerTarget) => void;
}) {
  if (props.items.length === 0) return null;
  const known = new Set(SOURCES.map((s) => s[0]));
  const groups: [string, string, string][] = [
    ...SOURCES,
    ...[...new Set(props.items.map((e) => e.source))]
      .filter((s) => !known.has(s))
      .map((s): [string, string, string] => [s, humanize(s), ""]),
  ];
  return (
    <section className="flex flex-col gap-2">
      <SectionTitle title={props.title} sub={props.sub} />
      {groups.map(([source, label, note]) => {
        const items = props.items.filter((e) => e.source === source);
        if (items.length === 0) return null;
        const isDocument = source === "document";
        return (
          <div
            key={source}
            className="rounded bg-surface"
            style={{ border: isDocument ? `1.5px solid ${props.accent}` : "1px dashed var(--line2)" }}
          >
            <div
              className="flex items-center gap-2 px-3 py-1 text-[11.5px] font-semibold uppercase tracking-wider"
              style={
                isDocument
                  ? { background: props.accent, color: "var(--surface)" }
                  : { background: "var(--surface2)", color: "var(--ink2)" }
              }
            >
              <span>{label}</span>
              <span className="font-normal tracking-normal normal-case">{note}</span>
            </div>
            {items.map((e) => (
              <div key={e.evidence_id} className="grid grid-cols-[58px_1fr] gap-2.5 border-t border-line px-3 py-[9px]">
                <div className="flex flex-col gap-[3px]">
                  <span className="flex gap-0.5">
                    {[1, 2, 3, 4].map((i) => (
                      <span
                        key={i}
                        className="size-[9px]"
                        style={{
                          border: `1px solid ${props.accent}`,
                          background: i <= e.level ? props.accent : "transparent",
                        }}
                      />
                    ))}
                  </span>
                  <span className="text-[11.5px] text-ink2">Level {e.level}</span>
                </div>
                <div className="flex min-w-0 flex-col gap-[3px]">
                  <span className="text-[13.5px] text-pretty">{e.summary}</span>
                  {e.ref && (
                    <button
                      type="button"
                      onClick={() => props.open({ ref: e.ref, summary: e.summary, level: e.level, source: e.source })}
                      className="self-start text-left font-mono text-[11.5px] underline underline-offset-2"
                    >
                      {formatRef(e.ref)} ↗
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        );
      })}
    </section>
  );
}

function Entries(props: { snapshot: Snapshot; hypothesis: Hypothesis; open: (target: ViewerTarget) => void }) {
  const { snapshot, hypothesis: h } = props;
  const [expanded, setExpanded] = useState<string | null>(null);
  const currency = snapshot.labels.currency;
  const entries = snapshot.entries.filter((e) => h.entry_ids.includes(e.entry_id));
  const name = (id: string | null | undefined) => (id ? (findNode(snapshot, id)?.label ?? id) : "missing");

  return (
    <section className="flex flex-col gap-2">
      <SectionTitle
        title="Entries"
        sub={
          entries.length
            ? "Click a row for its debit and credit lines."
            : `${h.severity.flagged_entry_count} flagged entries. Their detail is not in this snapshot.`
        }
      />
      {entries.length > 0 && (
        <div className="rounded border border-line2 bg-surface">
          {entries.map((e) => {
            const open = expanded === e.entry_id;
            const doc = snapshot.documents.find((d) => d.entry_id === e.entry_id);
            const status = doc ? docStatus(doc.status) : null;
            return (
              <div key={e.entry_id} className="flex flex-col gap-[3px] border-b border-line px-3 py-2">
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
                <div className="flex flex-wrap items-center gap-x-2.5 gap-y-0.5 pl-5 text-xs whitespace-nowrap text-ink2">
                  {e.invoice_no && <span className="font-mono">{e.invoice_no}</span>}
                  <span>preparer {name(e.preparer_id)}</span>
                  <span>approver {name(e.approver_id)}</span>
                  {status ? (
                    <button
                      type="button"
                      onClick={() => props.open({ entryId: e.entry_id })}
                      className="font-semibold text-ink underline"
                    >
                      {status.mark} document {status.label} ↗
                    </button>
                  ) : (
                    <span className="text-ink3">no document requested</span>
                  )}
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
      )}
    </section>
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
            <dd className="font-mono">{f.accusation.transaction_ids.join(", ")}</dd>
            <dt className="text-ink3">Document IDs</dt>
            <dd className="font-mono">{f.accusation.document_ids.join(", ") || "none"}</dd>
            <dt className="text-ink3">Reasoning</dt>
            <dd className="text-pretty">{f.accusation.reasoning}</dd>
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
