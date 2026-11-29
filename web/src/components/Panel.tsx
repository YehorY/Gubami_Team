"use client";

import { useState } from "react";
import { ApiError, type Backend } from "@/data/backend";
import { carriedBy, clearedIn, ownCaseElsewhere } from "@/domain/cases";
import type { Evidence, Finding, HiddenLink, Hypothesis, Ref, RunEvent, Snapshot } from "@/domain/contract";
import { ACCUSATION_LIMITS, schemeDescription } from "@/domain/schemes";
import {
  decisionOffers,
  findNode,
  formatRef,
  humanize,
  linkLabel,
  money,
  pointsChange,
  resultIsCurrent,
  roleLines,
  sendNote,
  stateLine,
  WAITING_HINT,
  WAITING_TEXT,
} from "@/domain/view";
import { CandidateCard } from "./Candidates";
import { Briefing } from "./Briefing";
import { LookupBox, SchemeBriefDrawer } from "./Research";
import { Caps, docStatus, HintMark, SectionTitle, SendNoteBox, SeverityLine, StateChip, type ViewerTarget } from "./ui";

export interface PanelActions {
  review: (
    findingId: string,
    decision: "approved" | "rejected",
    reason?: string,
    fingerprint?: string,
    acknowledgedNotes?: string[],
  ) => Promise<void>;
  /** Runs a backend action, then reloads the snapshot (also after a refusal). */
  run: (action: () => Promise<unknown>) => Promise<void>;
  openSource: (target: ViewerTarget) => void;
  /** Opens another case on the board (a merged case's finding, a person's own case). */
  select: (hypothesisId: string) => void;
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
      <section className="flex min-w-0 flex-1 items-center justify-center bg-bg p-10 text-center text-base text-ink3">
        No hypothesis to show. The panel fills in when the investigation forms its first hypothesis.
      </section>
    );
  }

  const currency = snapshot.labels.currency;
  const subject = findNode(snapshot, h.subject_id);
  const change = pointsChange(runlog, h.hypothesis_id);
  const loss = h.severity.verified_loss;
  const findings = snapshot.findings.filter((f) => f.hypothesis_id === h.hypothesis_id);
  // Task 40: a ready case merged into the person's finding on another hypothesis is decided there.
  const carriers = findings.length === 0 ? carriedBy(snapshot, h) : [];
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
  // The backend's own sentence (task 25) wins over the local table.
  const description = h.scheme_description ?? schemeDescription(h.scheme);

  return (
    <section aria-label="Case" className="flex min-h-0 min-w-0 flex-1 flex-col bg-bg">
      <div className="flex-1 overflow-auto">
        <header className="flex flex-col gap-3.5 border-b border-line bg-surface px-8 py-5">
          <div className="flex items-start justify-between gap-4">
            <div className="min-w-0">
              <div className="text-xs text-ink3">
                <span className="font-mono">{h.hypothesis_id}</span> · {humanize(subject?.subject_kind ?? "unknown")}
                {subject?.in_registry === false ? ", not in the registry" : ""}
                {h.rank ? ` · rank ${h.rank}` : ""}
              </div>
              <h2 className={`text-2xl leading-tight font-semibold ${subject?.label ? "" : "italic"}`}>
                {subject?.label ?? "(no title in ledger)"}
              </h2>
            </div>
            <span className="flex-none">
              <StateChip state={h.state} large />
            </span>
          </div>
          <p className="max-w-[780px] text-md text-pretty text-ink2">
            <strong className="font-semibold text-ink first-letter:uppercase inline-block">{humanize(h.scheme)}</strong>
            {description ? `. ${description}` : ""}
          </p>
          <SchemeBriefDrawer backend={backend} scheme={h.scheme} />
          <Briefing key={h.hypothesis_id} backend={backend} hypothesisId={h.hypothesis_id} openSource={actions.openSource} />
          <div className="flex flex-wrap items-start gap-x-10 gap-y-2">
            <dl className="contents">
              <Num value={money(h.severity.suspected_exposure, currency)} label="suspected exposure" />
              <Num
                value={h.evidence_points}
                label={change ? `evidence points · ${change.before} → ${change.after} at step ${change.step}` : "evidence points"}
                hint="How well supported, not a probability. Each supporting item adds 1, 3, 9 or 27 points by level; levels 1 and 2 are capped. Counter evidence adds nothing."
              />
            </dl>
            <p className="self-end pb-0.5 text-sm text-ink2">
              {loss == null ? (
                <span className="text-ink3">loss not verified</span>
              ) : (
                <>
                  verified loss <span className="font-mono text-ink">{money(loss, currency)}</span>
                </>
              )}
              {h.severity.duration_days != null && (
                <>
                  {" · "}over <span className="font-mono text-ink">{h.severity.duration_days}</span> days
                </>
              )}
              {" · "}
              <span className="font-mono text-ink">{h.severity.flagged_entry_count}</span> flagged{" "}
              {h.severity.flagged_entry_count === 1 ? "entry" : "entries"}
            </p>
          </div>
          {findings.map((f) => (
            <Decision key={f.finding_id} snapshot={snapshot} finding={f} backend={backend} review={actions.review} />
          ))}
          {carriers.map((f) => (
            <PartOf key={f.finding_id} snapshot={snapshot} finding={f} select={actions.select} />
          ))}
          {/* Task 37: a possible second person next to this case's finding or candidate. */}
          {(snapshot.candidates ?? [])
            .filter(
              (c) =>
                c.accomplice_of?.hypothesis_id === h.hypothesis_id,
            )
            .map((c) => (
              <button
                key={`${c.hypothesis_id}-${c.person_id}`}
                type="button"
                data-testid="possible-second"
                onClick={() =>
                  c.hypothesis_id !== h.hypothesis_id
                    ? actions.select(c.hypothesis_id)
                    : document.getElementById(`candidate-${c.person_id}`)?.scrollIntoView({ block: "center" })
                }
                className="self-start text-left text-sm font-semibold underline underline-offset-2"
              >
                Possible second person: {findNode(snapshot, c.person_id)?.label ?? c.person_id} →
              </button>
            ))}
          {(snapshot.candidates ?? [])
            .filter((c) => c.hypothesis_id === h.hypothesis_id)
            .map((c) => (
              <CandidateCard
                key={c.person_id}
                snapshot={snapshot}
                candidate={c}
                backend={backend}
                run={actions.run}
                select={actions.select}
              />
            ))}
        </header>

        {/* Two columns from 1280px (a projector), one below; nothing fixed wider than the screen. */}
        <div className="grid grid-cols-1 items-start gap-8 px-6 pt-6 pb-10 xl:grid-cols-[minmax(0,1fr)_380px] xl:px-8 2xl:grid-cols-[minmax(0,1fr)_420px]">
          <div className="flex min-w-0 flex-col gap-7">
          <section className="flex flex-col gap-2">
            <SectionTitle title="In the ledger" hint="What the data shows. A hint, not proof." />
            <EvidenceList items={fromData} open={actions.openSource} empty="No evidence from the data." />
            <details className="group">
              <summary className="cursor-pointer text-sm text-ink2 underline underline-offset-2">
                {h.severity.flagged_entry_count} flagged entries
              </summary>
              <div className="mt-2">
                <Entries snapshot={snapshot} hypothesis={h} open={actions.openSource} />
              </div>
            </details>
          </section>

          <section className="flex flex-col gap-2">
            <SectionTitle
              title="What proves it"
              hint="From requested documents, in order. Only these can carry an accusation."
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
              hint="Counter evidence, declared interests and delegations on record. Same weight on screen."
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

          {backend.kind !== "snapshot" && <LookupBox backend={backend} />}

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
                <span className="text-sm text-ink2">{details ? "Hide ▴" : "Show ▾"}</span>
              </button>
              {details &&
                h.gaps.map((gap, i) => (
                  <div
                    key={`${i}-${gap}`}
                    className="flex gap-2 rounded border border-dotted border-ink3 bg-surface px-3 py-2 text-sm"
                  >
                    <span className="text-ink3">∅</span>
                    <span>{gap}</span>
                  </div>
                ))}
              {details &&
                policies.map((p) => (
                  <div
                    key={p.policy_id}
                    className="flex flex-col gap-0.5 rounded border border-line2 bg-surface px-3 py-2"
                  >
                    <div className="flex justify-between gap-2.5 text-base">
                      <span className="font-semibold">{humanize(p.policy_id.replace(":", ", "))}</span>
                      <span className={`font-mono font-semibold ${p.value == null ? "text-ink3" : ""}`}>
                        {p.value ?? "unknown"}
                      </span>
                    </div>
                    <div className={`text-sm text-ink2 ${p.ref?.passage ? "italic" : ""}`}>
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

          </div>

          <div className="flex flex-col gap-7 xl:sticky xl:top-6">
          <People snapshot={snapshot} hypothesis={h} open={actions.openSource} select={actions.select} />
          <section className="flex flex-col gap-2">
            <SectionTitle
              title="Finding"
              hint="One person held responsible under this hypothesis. Displayed as prepared; nothing here can be edited."
            />
            {carriers.map((f) => (
              <PartOf key={f.finding_id} snapshot={snapshot} finding={f} select={actions.select} />
            ))}
            {noFindingLines(snapshot, h, [...findings, ...carriers]).map((line) => (
              <div
                key={line.person_id ?? line.text}
                className="rounded border border-line bg-surface2 px-3 py-2 text-sm text-ink3"
              >
                {line.text}
                {line.own && (
                  <button
                    type="button"
                    onClick={() => actions.select(line.own!.hypothesis_id)}
                    className="ml-1.5 font-semibold text-ink underline underline-offset-2"
                  >
                    see their own case ({line.own.finding_id}) →
                  </button>
                )}
              </div>
            ))}
            {[...findings, ...carriers].map((f) => (
              <FindingCard key={f.finding_id} finding={f} open={actions.openSource}>
                <NotToBlame snapshot={snapshot} hypothesis={h} finding={f} open={actions.openSource} />
              </FindingCard>
            ))}
          </section>
          </div>
        </div>
      </div>
    </section>
  );
}

function Num({ value, label, hint }: { value: React.ReactNode; label: string; hint?: string }) {
  return (
    <div>
      <dd className="font-mono text-2xl font-semibold">{value}</dd>
      <dt className="text-xs text-ink3">
        {hint ? (
          <details>
            <summary className="flex cursor-pointer list-none items-center gap-1.5 [&::-webkit-details-marker]:hidden">
              {label}
              <HintMark />
            </summary>
            <p className="mt-1 max-w-[300px] text-pretty">{hint}</p>
          </details>
        ) : (
          label
        )}
      </dt>
    </div>
  );
}

function People({
  snapshot,
  hypothesis: h,
  open,
  select,
}: {
  snapshot: Snapshot;
  hypothesis: Hypothesis;
  open: (target: ViewerTarget) => void;
  select: (hypothesisId: string) => void;
}) {
  const evidence = [...h.supporting_evidence, ...h.counter_evidence];
  return (
    <section className="flex flex-col gap-2">
      <SectionTitle
        title="Who is tied to it, and the trap"
        hint="Role and state per person. A name on the ledger lines is not responsibility."
      />
      {h.persons.length === 0 && (
        <div className="rounded border border-dashed border-line2 bg-surface px-3.5 py-3 text-sm text-ink2">
          {snapshot.labels.person_level
            ? "No person is tied to these entries."
            : "This dataset has no person-level data. Hypotheses only: no person can be flagged and no finding can be prepared."}
        </div>
      )}
      <div className="grid grid-cols-2 items-start gap-2.5">
        {h.persons.map((p) => {
          const node = findNode(snapshot, p.person_id);
          const edge = snapshot.edges.find((e) => e.person_id === p.person_id && e.subject_id === h.subject_id);
          // Task 40: cleared by the accusation text itself, or the subject of their own finding elsewhere.
          const cleared = clearedIn(snapshot, h, p.person_id);
          const own = ownCaseElsewhere(snapshot, h, p.person_id);
          const rawState = edge?.state ?? node?.state ?? "UNFLAGGED";
          const state = cleared.length > 0 && !own ? "NOT_TO_BLAME" : rawState;
          const grey = rawState === "UNFLAGGED" || state === "NOT_TO_BLAME";
          const roles = edge ? roleLines(edge.roles) : p.roles.map(humanize);
          const hasFinding = snapshot.findings.some(
            (f) => f.hypothesis_id === h.hypothesis_id && f.person_id === p.person_id,
          );
          // The evidence itself is in the lists on the left; a card says who, in what role, and how far.
          // The accusation's own sentence wins, then the backend's; the generic line is only a fallback,
          // and never for someone with a finding of their own.
          const note =
            cleared[0]?.text ??
            p.not_responsible_reason ??
            (rawState === "UNFLAGGED" && !hasFinding && !own
              ? "The trap: named on the ledger lines, no finding against them."
              : "");
          const reasons = p.not_responsible_evidence_ids ?? [];
          const links = edge?.hidden_links ?? [];
          return (
            <div
              key={p.person_id}
              className={`flex flex-col gap-2 rounded px-3 py-2.5 ${
                grey ? "bg-surface2 text-ink3" : "bg-surface"
              }`}
              style={{
                border: grey
                  ? "1px solid var(--line)"
                  : `2px ${state === "SUSPICION" ? "dashed" : "solid"} ${stateLine(state)}`,
              }}
            >
              <div>
                <div className="text-base font-semibold">{node?.label ?? p.person_id}</div>
                <div className="text-xs text-ink3">
                  {node?.title ?? "no title on record"} ·{" "}
                  <span className="font-mono whitespace-nowrap">{p.person_id}</span>
                </div>
              </div>
              {state === "NOT_TO_BLAME" ? (
                <span className="self-start rounded-sm border border-green px-2 py-px text-xs font-semibold text-green">
                  ✓ Not to blame · per the finding
                </span>
              ) : (
                state !== h.state && (
                  <span className="self-start">
                    <StateChip state={state} />
                  </span>
                )
              )}
              {own && (
                <button
                  type="button"
                  onClick={() => select(own.hypothesis_id)}
                  className="self-start text-left text-sm font-semibold text-ink underline underline-offset-2"
                >
                  Has their own finding ({own.finding_id}): see their own case →
                </button>
              )}
              <div className="flex flex-col gap-0.5 text-sm">
                {roles.map((role) => (
                  <span key={role}>{role}</span>
                ))}
              </div>
              {links.map((link) => (
                <LinkLine key={`${link.type}-${link.evidence_id ?? ""}`} link={link} evidence={evidence} open={open} />
              ))}
              {note && (
                <div className="text-sm text-pretty">
                  {(cleared.length > 0 || p.not_responsible_reason) && <Caps className="block">Why not this person</Caps>}
                  {note}
                </div>
              )}
              {cleared[0] && <RefLinks refs={cleared[0].refs} open={open} />}
              <EvidenceIds ids={cleared.length ? [] : reasons} evidence={evidence} open={open} />
            </div>
          );
        })}
      </div>
    </section>
  );
}

/** Evidence IDs as links to the record each one cites. An ID with no source to open stays plain. */
function EvidenceIds({ ids, evidence, open }: { ids: string[]; evidence: Evidence[]; open: (target: ViewerTarget) => void }) {
  if (ids.length === 0) return null;
  return (
    <div className="flex flex-col items-start gap-0.5">
      {ids.map((id) => {
        const e = evidence.find((x) => x.evidence_id === id);
        if (!e?.ref) {
          return (
            <span key={id} className="font-mono text-xs text-ink3">
              {id}
            </span>
          );
        }
        return (
          <button
            key={id}
            type="button"
            title={e.summary}
            onClick={() => open({ ref: e.ref, summary: e.summary, level: e.level, source: e.source })}
            className="text-left font-mono text-xs underline underline-offset-2"
          >
            {id} · {formatRef(e.ref)} ↗
          </button>
        );
      })}
    </div>
  );
}

/** A person–subject link, read tri-state: declared on a date (late or not), hidden, or not checked. */
function LinkLine({ link, evidence, open }: { link: HiddenLink; evidence: Evidence[]; open: (target: ViewerTarget) => void }) {
  const label = linkLabel(link);
  const tone =
    label.kind === "declared" ? (label.late ? "text-amber" : "text-green") : label.kind === "hidden" ? "text-ink" : "text-ink3";
  return (
    <div className={`flex flex-col gap-0.5 text-sm ${label.kind === "unchecked" ? "" : "font-semibold"} ${tone}`}>
      <span>{label.text}</span>
      {label.late && <span className="text-xs font-normal text-ink2">A late declaration clears no one.</span>}
      {link.evidence_id && <EvidenceIds ids={[link.evidence_id]} evidence={evidence} open={open} />}
    </div>
  );
}

/**
 * On the finding: everyone else on the hypothesis and why they are not the one accused, with the
 * records that say so. Same sentences as on the person cards.
 */
function NotToBlame({
  snapshot,
  hypothesis: h,
  finding: f,
  open,
}: {
  snapshot: Snapshot;
  hypothesis: Hypothesis;
  finding: Finding;
  open: (target: ViewerTarget) => void;
}) {
  const evidence = [...h.supporting_evidence, ...h.counter_evidence];
  // Task 40: the accusation's own "Not to blame" sentences come first, one line per person they name.
  const fromText = (f.not_to_blame ?? []).flatMap((row) =>
    row.person_ids.filter((id) => id !== f.person_id).map((id) => ({ id, row })),
  );
  const named = new Set(fromText.map((x) => x.id));
  const others = h.persons.filter(
    (p) => p.person_id !== f.person_id && p.not_responsible_reason && !named.has(p.person_id),
  );
  if (others.length === 0 && fromText.length === 0) return null;
  return (
    <div className="flex flex-col gap-2 border-t border-line px-3 py-2.5" data-testid="not-to-blame">
      <Caps>Not to blame · as the accusation says</Caps>
      {fromText.map(({ id, row }) => (
        <div key={`${id}-${row.text}`} className="flex flex-col gap-0.5">
          <span className="text-sm">
            <span className="font-semibold">{findNode(snapshot, id)?.label ?? id}</span>
            {findNode(snapshot, id)?.title && <span className="text-ink3"> · {findNode(snapshot, id)?.title}</span>}
          </span>
          <span className="text-sm text-pretty">{row.text}</span>
          {row.refs.length > 0 ? (
            <RefLinks refs={row.refs} open={open} />
          ) : (
            <span className="text-xs text-ink3">No document is cited for this sentence.</span>
          )}
        </div>
      ))}
      {others.map((p) => (
        <div key={p.person_id} className="flex flex-col gap-0.5">
          <span className="text-sm">
            <span className="font-semibold">{findNode(snapshot, p.person_id)?.label ?? p.person_id}</span>
            <span className="text-ink3"> · {p.roles.map(humanize).join(", ")}</span>
          </span>
          <span className="text-sm text-pretty">{p.not_responsible_reason}</span>
          <EvidenceIds ids={p.not_responsible_evidence_ids ?? []} evidence={evidence} open={open} />
        </div>
      ))}
    </div>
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
      <div className="rounded border border-dashed border-line2 bg-surface px-3 py-2 text-sm text-ink3">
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
          <li key={e.evidence_id} className="grid grid-cols-[58px_1fr] gap-2.5 border-line px-3 py-2 not-first:border-t">
            <div className="flex flex-col gap-0.5">
              {props.numbered && <span className="font-mono text-xs font-semibold">Step {i + 1}</span>}
              <span className="flex gap-0.5">
                {[1, 2, 3, 4].map((n) => (
                  <span
                    key={n}
                    className="size-2.5"
                    style={{ border: `1px solid ${accent}`, background: n <= e.level ? accent : "transparent" }}
                  />
                ))}
              </span>
              <span className="text-xs text-ink2">Level {e.level}</span>
            </div>
            <div className="flex min-w-0 flex-col gap-0.5">
              <span className="text-base text-pretty">{e.summary}</span>
              <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs">
                <span className="text-ink3">{humanize(e.source)}</span>
                {label && (
                  <span className="rounded-sm border px-1.5 font-semibold" style={{ color: accent, borderColor: accent }}>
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
      <div className="text-sm text-ink3">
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
          <div key={e.entry_id} className="flex flex-col gap-0.5 border-line px-3 py-2 not-first:border-t">
            <button
              type="button"
              aria-expanded={open}
              onClick={() => setExpanded(open ? null : e.entry_id)}
              className="flex items-baseline gap-2.5 text-left"
            >
              <span className="text-2xs text-ink3">{open ? "▾" : "▸"}</span>
              <span className="font-mono text-sm font-semibold">{e.entry_id}</span>
              <span className="text-sm text-ink2">{e.date}</span>
              <span className="flex-1" />
              <span className="font-mono text-sm font-semibold">{money(e.amount, currency, true)}</span>
            </button>
            {e.memo && <div className="pl-5 text-sm text-pretty text-ink">“{e.memo}”</div>}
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
                    onClick={() => props.open({ entryId: e.entry_id, documentId: d.document_id ?? undefined, document: d })}
                    className="font-semibold text-ink underline"
                  >
                    {status.mark} {d.document_id ?? "document"} {status.label} ↗
                  </button>
                );
              })}
            </div>
            {open && e.lines && (
              <div className="mt-1 mb-0.5 ml-5 grid grid-cols-[34px_1fr_auto] gap-x-2.5 gap-y-0.5 border border-line bg-surface2 px-2.5 py-1.5 font-mono text-xs">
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

interface NoFindingLine {
  text: string;
  person_id?: string;
  /** Task 40: this person's own finding on another case. */
  own?: Finding | null;
}

function noFindingLines(snapshot: Snapshot, h: Hypothesis, findings: Finding[]): NoFindingLine[] {
  if (!snapshot.labels.person_level) {
    return [{ text: "No finding can be prepared: this dataset has no person-level data." }];
  }
  if (h.persons.length === 0) return [{ text: "No finding. No person is tied to these entries." }];
  if (findings.length === 0 && h.state === "CLEARED_FOR_HYPOTHESIS") {
    return [{ text: "No finding. Counter evidence cleared this hypothesis." }];
  }
  return h.persons
    .filter((p) => !findings.some((f) => f.person_id === p.person_id))
    .map((p) => {
      const label = findNode(snapshot, p.person_id)?.label ?? p.person_id;
      const own = ownCaseElsewhere(snapshot, h, p.person_id);
      if (own) return { person_id: p.person_id, own, text: `${label}: no finding on this case.` };
      if (clearedIn(snapshot, h, p.person_id).length > 0) {
        return { person_id: p.person_id, text: `${label}: not to blame, as the finding says.` };
      }
      const preparerOnly = p.roles.length === 1 && p.roles[0] === "preparer";
      return { person_id: p.person_id, text: `${label}: no finding.${preparerOnly ? " Preparer only." : ""}` };
    });
}

/** The auditor's one action on a case, kept at the top where it cannot be missed. */
function Decision(props: {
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
  // 409 text_changed: the text the auditor read is not the text that would be sent any more.
  const [changed, setChanged] = useState<Finding["accusation"] | null>(null);

  const passed = f.verification_status === "passed";
  const accusation = snapshot.accusations.find((a) => a.finding_id === f.finding_id);
  const withdrawn = f.external_status === "withdrawn" || accusation?.status === "withdrawn";
  const sent = f.external_status === "accused";
  const decision = f.review.decision;
  // Task 61: an unknown send outcome or an authorisation for an earlier text, said on the card.
  const note = sendNote(f);
  const blocked = note?.kind === "blocked";
  const offers = decisionOffers(snapshot, f, backend.readOnly);
  // Task 46: a withdrawn finding can be approved again; only decisions after the withdrawal are shown.
  const withdrawnIdle = withdrawn && decision == null && !f.authorization && !blocked;
  const done = offers.done;
  const reconsider = done && offers.reject;
  // Task 46: review notes (a superior's written instruction) must each be acknowledged before approving.
  // After a 409 the server's current notes replace the ones this snapshot carried.
  const [serverNotes, setNotes] = useState<string[] | null>(null);
  const notes = serverNotes ?? f.review_notes ?? [];
  const [ticked, setTicked] = useState<string[]>([]);
  const notesOk = notes.every((n) => ticked.includes(n));

  async function submit(kind: "approved" | "rejected") {
    setBusy(true);
    setError(null);
    try {
      // The fingerprint of the text on screen: a decision is never recorded against other text.
      await props.review(
        f.finding_id,
        kind,
        kind === "rejected" ? reason.trim() : undefined,
        f.fingerprint,
        kind === "approved" && notes.length ? notes : undefined,
      );
      setPending(null);
      setChanged(null);
    } catch (e) {
      if (e instanceof ApiError && e.code === "review_notes_unacknowledged") {
        // The notes changed since this page loaded: show the server's current ones, nothing ticked.
        const current = e.details?.review_notes;
        if (Array.isArray(current)) setNotes(current.map(String));
        setTicked([]);
        setPending(null);
      }
      if (e instanceof ApiError && e.code === "text_changed") {
        const current = e.details?.accusation as Finding["accusation"] | undefined;
        setChanged(current ?? f.accusation);
        setPending(null);
      }
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  // Task 40: a result counts for this payload only when it belongs to it.
  const result = resultIsCurrent(accusation, f) ? accusation?.practice_result : null;
  const earlier = !result && accusation?.practice_result ? accusation.practice_result : null;
  const auth = f.authorization;
  const doneBox = blocked
    ? { text: "⚠ Blocked · outcome unknown", color: "var(--red)", bg: "var(--red-bg)", strike: false }
    : withdrawnIdle
    ? { text: "Withdrawn · accusation recalled", color: "var(--ink3)", bg: "transparent", strike: true }
    : sent
      ? {
          text: `■ Accused · sent${
            accusation?.withdrawal_requested_at
              ? " · withdrawal requested, sent with the next pipeline run"
              : result
                ? ` · ${result.correct ? "correct" : "wrong"} · ${result.entries_matched} of ${result.entries_cited} entries matched`
                : earlier
                  ? ` · result of an earlier version (${earlier.correct ? "correct" : "wrong"}, ${earlier.entries_matched} of ${earlier.entries_cited})`
                  : " · result after the event"
          }`,
          color: "var(--red)",
          bg: "var(--red-bg)",
          strike: false,
        }
      : auth
        ? {
            text: `▲ ${WAITING_TEXT} · ${
              auth.twofa_verified ? "Vonage Verify checked" : auth.twofa_mode === "offline" ? "2FA bypassed: offline" : "no code checked"
            }`,
            color: "var(--orange)",
            bg: "var(--orange-bg)",
            strike: false,
          }
        : decision === "approved"
          ? { text: "▲ Approved for submission · in the tray, not authorized", color: "var(--orange)", bg: "var(--orange-bg)", strike: false }
          : { text: `Rejected · reason: ${f.review.reason ?? "not given"}`, color: "var(--ink2)", bg: "transparent", strike: false };

  const primary = "rounded-md border-[1.5px] px-4 py-1.5 text-base font-semibold";
  const plain = "rounded-md border border-line2 bg-surface px-3.5 py-1.5 text-base";

  return (
    <div className="flex flex-col gap-2.5 rounded-md border border-line2 bg-surface2 px-4 py-3">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <div className="min-w-0 flex-1">
          <Caps>Your decision</Caps>
          <div className="text-base">
            <span className="font-semibold">
              <span className="font-mono">{f.finding_id}</span> · against {f.accusation.name}
            </span>
            <span className={passed ? "text-green" : f.verification_status === "failed" ? "text-red" : "text-ink3"}>
              {" · "}
              {passed ? "✓ " : f.verification_status === "failed" ? "✕ " : ""}verification {humanize(f.verification_status)}
            </span>
          </div>
          {f.severity && (
            <div className="mt-1">
              <SeverityLine severity={f.severity} />
            </div>
          )}
        </div>
        {done ? (
          <div className="flex items-center gap-2.5">
            <div
              className="rounded border-[1.5px] px-3 py-1.5 text-base font-semibold"
              style={{
                color: doneBox.color,
                borderColor: doneBox.color,
                background: doneBox.bg,
                textDecoration: doneBox.strike ? "line-through" : "none",
              }}
            >
              {doneBox.text}
            </div>
            {/* Approved but not sent: rejecting it still stops it (and revokes a pending authorisation). */}
            {reconsider && pending !== "reject" && (
              <button
                type="button"
                onClick={() => {
                  setReason("");
                  setPending("reject");
                }}
                className={`${primary} border-ink bg-surface`}
              >
                Reject…
              </button>
            )}
          </div>
        ) : (
          !pending && (
            <div className="flex items-center gap-2.5">
              <span className="text-sm text-ink3">
                {!passed
                  ? `Disabled: verification ${humanize(f.verification_status)}.`
                  : backend.readOnly
                    ? "Disabled: read-only snapshot."
                    : "Each asks for confirmation."}
              </span>
              <button
                type="button"
                disabled={!offers.reject}
                onClick={() => {
                  setReason("");
                  setPending("reject");
                }}
                className={`${primary} border-ink bg-surface`}
              >
                Reject…
              </button>
              <button
                type="button"
                disabled={!offers.approve || !notesOk}
                title={notesOk ? undefined : "Acknowledge every review note first"}
                onClick={() => setPending("approve")}
                className={`${primary} border-accent bg-accent text-on-accent`}
              >
                {note?.kind === "stale" ? "Approve current text…" : "Approve…"}
              </button>
            </div>
          )
        )}
      </div>
      {note && <SendNoteBox note={note} />}
      {auth && !sent && !blocked && (
        <div className="text-sm text-pretty text-ink2" data-testid="waiting-hint">
          {WAITING_HINT}
        </div>
      )}
      {blocked && (
        <div className="text-sm text-pretty text-ink2">
          Nothing to approve or authorise here: the loop sends it again only if the organisers&apos; list shows it
          was not received, or after the operator checks by hand and marks it not sent.
        </div>
      )}
      {!done && withdrawn && (
        <div className="border-t border-line pt-2.5 text-sm font-semibold text-pretty">
          Withdrawn{f.withdrawn_at ? ` at ${new Date(f.withdrawn_at).toLocaleString()}` : ""} — approve again to
          re-send. The earlier approval no longer counts: a new approval of the text below is needed, and it is sent
          once more only after it is authorised.
        </div>
      )}
      {!done && notes.length > 0 && (
        <fieldset
          data-testid="review-notes"
          className="flex flex-col gap-1.5 rounded border-[1.5px] px-3 py-2"
          style={{ borderColor: "var(--amber-line)" }}
        >
          <legend className="px-1 text-sm font-semibold">Review notes · acknowledge each before approving</legend>
          {notes.map((note) => (
            <label key={note} className="flex cursor-pointer items-start gap-2 text-sm text-pretty">
              <input
                type="checkbox"
                checked={ticked.includes(note)}
                onChange={(e) => setTicked((t) => (e.target.checked ? [...t, note] : t.filter((x) => x !== note)))}
                className="mt-0.5 size-4 flex-none accent-ink"
              />
              <span>{note}</span>
            </label>
          ))}
        </fieldset>
      )}
      {!done && pending === "approve" && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-line pt-2.5">
          <span className="min-w-0 flex-1 text-base">
            Approve <strong>{f.finding_id}</strong> for submission? It moves to the tray. Nothing is sent yet.
          </span>
          <div className="flex gap-2.5">
            <button type="button" onClick={() => setPending(null)} className={plain}>
              Cancel
            </button>
            <button
              type="button"
              disabled={busy || !notesOk}
              onClick={() => submit("approved")}
              className={`${primary} border-orange bg-orange text-on-orange`}
            >
              Confirm approve
            </button>
          </div>
        </div>
      )}
      {(!done || reconsider) && pending === "reject" && (
        <div className="flex flex-col gap-2 border-t border-line pt-2.5">
          <label htmlFor={`reason-${f.finding_id}`} className="text-base">
            Reject <strong>{f.finding_id}</strong>. A reason is required.
          </label>
          {/* Task 40: the server refuses a second decision on a finding in this run (409 already_decided). */}
          <p role="note" className="max-w-[720px] text-sm font-semibold text-pretty text-red">
            This cannot be undone in this run: once rejected, {f.finding_id} cannot be approved again here.
            {auth
              ? " It is authorised: rejecting it revokes the authorisation, and the pipeline will not send it."
              : decision === "approved"
                ? " It leaves the tray."
                : ""}
          </p>
          <textarea
            id={`reason-${f.finding_id}`}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="Reason for rejection"
            className="min-h-14 max-w-[720px] resize-y rounded border border-line2 bg-surface px-2 py-1.5 text-base"
          />
          <div className="flex gap-2.5">
            <button
              type="button"
              disabled={busy || !reason.trim()}
              onClick={() => submit("rejected")}
              className={`${primary} border-accent bg-accent text-on-accent`}
            >
              Confirm reject
            </button>
            <button type="button" onClick={() => setPending(null)} className={plain}>
              Cancel
            </button>
          </div>
        </div>
      )}
      {changed && (
        <div className="flex flex-col gap-1.5 border-t border-line pt-2.5">
          <span className="text-base font-semibold text-red">
            The text changed after you read it. Nothing was recorded. This is the text that would be sent now:
          </span>
          <dl className="grid max-w-[780px] grid-cols-[96px_1fr] gap-x-2.5 gap-y-1 rounded border border-ink bg-surface px-2.5 py-2 text-sm">
            <dt className="text-ink3">Name</dt>
            <dd className="font-semibold">{changed.name}</dd>
            <dt className="text-ink3">Employee ID</dt>
            <dd className="font-mono">{changed.employee_id}</dd>
            <dt className="text-ink3">Entry IDs</dt>
            <dd className="font-mono">{changed.transaction_ids.join(", ")}</dd>
            <dt className="text-ink3">Document IDs</dt>
            <dd className="font-mono">{changed.document_ids.join(", ") || "none"}</dd>
            <dt className="text-ink3">Reasoning</dt>
            <dd className="text-pretty">{changed.reasoning}</dd>
          </dl>
          <span className="text-sm text-ink2">Read it, then approve or reject again.</span>
        </div>
      )}
      {error && <div className="text-sm font-semibold text-red">{error}</div>}
    </div>
  );
}

/** The prepared accusation, read-only. The decision on it sits in the case header. */
/** IDs as links to their source, comma-separated, so the text reads exactly as it will be sent. */
export function IdLinks({ ids, title, onOpen }: { ids: string[]; title: string; onOpen: (id: string) => void }) {
  return (
    <>
      {ids.map((id, i) => (
        <span key={id}>
          {i > 0 && ", "}
          <button
            type="button"
            title={title}
            onClick={() => onOpen(id)}
            className="font-mono underline decoration-line2 underline-offset-2 hover:decoration-ink"
          >
            {id}
          </button>
        </span>
      ))}
    </>
  );
}

function FindingCard({
  finding: f,
  open,
  children,
}: {
  finding: Finding;
  open: (target: ViewerTarget) => void;
  children?: React.ReactNode;
}) {
  const passed = f.verification_status === "passed";
  const note = sendNote(f);

  return (
    <div
      className="rounded border-[1.5px] bg-surface"
      style={{ borderColor: note?.kind === "blocked" ? "var(--red)" : "var(--ink)" }}
    >
      <div className="flex items-center justify-between gap-2.5 border-b border-line px-3 py-2">
        <span className="text-base font-semibold">
          <span className="font-mono">{f.finding_id}</span> · against {f.accusation.name}
        </span>
        <span
          className="rounded-sm border px-2 py-px text-xs font-semibold whitespace-nowrap"
          style={{
            color: passed ? "var(--green)" : f.verification_status === "failed" ? "var(--red)" : "var(--ink3)",
            borderColor: "currentColor",
          }}
        >
          Verification: {humanize(f.verification_status)}
        </span>
      </div>
      <div className="flex flex-col gap-2.5 px-3 py-2.5">
        {note && <SendNoteBox note={note} compact />}
        <div>
          <Caps>Basis for responsibility</Caps>
          <div className="text-base text-pretty">{f.responsibility_basis.map(humanize).join(", ")}</div>
        </div>
        {f.promoted && f.promotion && (
          <div className="flex flex-col gap-1 rounded border-[1.5px] border-dashed px-2.5 py-2" style={{ borderColor: "var(--amber-line)" }}>
            <span className="text-sm font-semibold">
              Promoted by {f.promotion.promoted_by} · the gate did not make this ready
            </span>
            {f.missing_elements && f.missing_elements.length > 0 && (
              <span className="text-sm text-pretty">No document shows {f.missing_elements.join("; ")}.</span>
            )}
            <span className="text-sm text-pretty text-ink2">Auditor&apos;s reason: {f.promotion.reason}</span>
          </div>
        )}
        <div className="flex flex-col gap-0.5 text-sm">
          {passed && <span className="text-ink2">✓ All verification checks passed</span>}
          {f.failed_checks.map((check) => (
            <span key={check} className="font-semibold text-red">
              ✕ {check}
            </span>
          ))}
        </div>
        <div className="border border-ink bg-surface2">
          <div className="bg-ink px-2.5 py-1 text-2xs font-semibold uppercase tracking-caps text-surface">
            Exactly what will be sent
          </div>
          <dl className="grid grid-cols-[96px_minmax(0,1fr)] [&_dd]:break-words gap-x-2.5 gap-y-1 px-2.5 py-2 text-sm">
            <dt className="text-ink3">Name</dt>
            <dd className="font-semibold">{f.accusation.name}</dd>
            <dt className="text-ink3">Employee ID</dt>
            <dd className="font-mono">{f.accusation.employee_id}</dd>
            <dt className="text-ink3">Entry IDs</dt>
            <dd className="font-mono">
              <IdLinks
                ids={f.accusation.transaction_ids}
                title="Open the ledger lines"
                onOpen={(id) => open({ ref: { type: "entries", entry_ids: [id] } })}
              />
              <Within n={f.accusation.transaction_ids.length} range={ACCUSATION_LIMITS.entries} unit="entries" />
            </dd>
            <dt className="text-ink3">Document IDs</dt>
            <dd className="font-mono">
              {f.accusation.document_ids.length === 0 ? (
                "none"
              ) : (
                <IdLinks
                  ids={f.accusation.document_ids}
                  title="Open the document"
                  onOpen={(id) => open({ documentId: id })}
                />
              )}
              <Within n={f.accusation.document_ids.length} range={ACCUSATION_LIMITS.documents} unit="documents" />
            </dd>
            <dt className="text-ink3">Reasoning</dt>
            <dd className="text-pretty">
              {f.accusation.reasoning}
              <Within n={f.accusation.reasoning.length} range={ACCUSATION_LIMITS.reasoning} unit="characters" />
            </dd>
          </dl>
        </div>
      </div>
      {children}
    </div>
  );
}

/** Shows a count against the range the organisers accept; red when it would be rejected. */
function Within({ n, range, unit }: { n: number; range: readonly [number, number]; unit: string }) {
  const ok = n >= range[0] && n <= range[1];
  return (
    <span className={`mt-0.5 block font-sans text-xs ${ok ? "text-ink3" : "font-semibold text-red"}`}>
      {n} {n === 1 ? unit.replace(/(ie)?s$/, (m) => (m === "ies" ? "y" : "")) : unit} · allowed {range[0]}–{range[1]}
      {ok ? "" : " · would be rejected"}
    </span>
  );
}

/** Task 40: the clearing sources an accusation sentence cites, each opening in the viewer. */
function RefLinks({ refs, open }: { refs: Ref[]; open: (target: ViewerTarget) => void }) {
  if (refs.length === 0) return null;
  return (
    <div className="flex flex-col items-start gap-0.5">
      {refs.map((ref) => (
        <button
          key={JSON.stringify(ref)}
          type="button"
          onClick={() => open({ ref })}
          className="text-left font-mono text-xs underline underline-offset-2"
        >
          {formatRef(ref)} ↗
        </button>
      ))}
    </div>
  );
}

/** Task 40: a ready case merged into the person's finding on another hypothesis: decided there. */
function PartOf({
  snapshot,
  finding: f,
  select,
}: {
  snapshot: Snapshot;
  finding: Finding;
  select: (hypothesisId: string) => void;
}) {
  const subject = findNode(snapshot, snapshot.hypotheses.find((x) => x.hypothesis_id === f.hypothesis_id)?.subject_id ?? "");
  return (
    <div
      data-testid="part-of"
      className="flex flex-wrap items-center justify-between gap-3 rounded border-[1.5px] border-ink bg-surface2 px-4 py-3"
    >
      <div className="flex min-w-0 flex-col gap-0.5">
        <span className="text-base font-semibold">Part of the finding on {f.accusation.name}</span>
        <span className="text-sm text-pretty text-ink2">
          This case is covered by {f.finding_id}, one accusation for all of {f.accusation.name}&apos;s ready cases.
          Review, approve or reject it there; nothing is decided here.
        </span>
      </div>
      <button
        type="button"
        onClick={() => select(f.hypothesis_id)}
        className="flex-none rounded-md border-[1.5px] border-ink bg-surface px-3 py-1.5 text-sm font-semibold"
      >
        Open the finding{subject?.label ? ` (${subject.label})` : ""} →
      </button>
    </div>
  );
}