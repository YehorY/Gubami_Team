"use client";

import { useState } from "react";
import type { Hypothesis, RunEvent, Snapshot } from "@/domain/contract";
import { findNode, humanize, money, pointsChange, scatterZones, stateLine, stateStyle } from "@/domain/view";
import { StateChip } from "./ui";

interface Props {
  snapshot: Snapshot;
  runlog: RunEvent[];
  hypotheses: Hypothesis[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}

type View = "list" | "scatter" | "graph";
const TABS: [View, string][] = [
  ["list", "Ranked list"],
  ["scatter", "Scatter"],
  ["graph", "Graph"],
];

const NO_TITLE = "(no title in ledger)";
const count = (hypotheses: Hypothesis[], state: string) =>
  hypotheses.filter((h) => h.state === state).length;

export function MainViews(props: Props) {
  const [view, setView] = useState<View>("list");
  const { snapshot, hypotheses } = props;

  return (
    <main className="flex min-w-0 flex-1 flex-col bg-surface">
      <div className="flex h-10 flex-none items-end gap-[22px] border-b border-line px-5">
        {TABS.map(([id, label]) => (
          <button
            key={id}
            type="button"
            onClick={() => setView(id)}
            aria-pressed={view === id}
            className={`border-b-2 py-[9px] text-[13.5px] font-semibold ${
              view === id ? "border-ink text-ink" : "border-transparent text-ink3"
            }`}
          >
            {label}
          </button>
        ))}
        <span className="flex-1" />
        <span className="py-2.5 text-[12.5px] text-ink3">
          {hypotheses.length} hypotheses · {count(hypotheses, "READY_FOR_REVIEW")} ready for review ·{" "}
          {count(hypotheses, "APPROVED_FOR_SUBMISSION")} approved · {count(hypotheses, "ACCUSED")} accused
        </span>
      </div>

      {hypotheses.length === 0 ? (
        <div className="flex flex-1 flex-col items-center justify-center gap-1.5 text-center">
          <span className="font-mono text-[44px] font-semibold">0</span>
          <span className="text-[17px] font-semibold">No hypotheses, no findings</span>
          <span className="max-w-[440px] text-[13.5px] text-pretty text-ink2">
            {snapshot.stage0.entries.toLocaleString("en-US")} entries were parsed and{" "}
            {snapshot.stage0.active_rules.length} rules ran. Nothing was flagged, so nothing was requested
            and nothing can be sent. Check Data health for disabled rules.
          </span>
        </div>
      ) : view === "list" ? (
        <RankedList {...props} />
      ) : view === "scatter" ? (
        <Scatter {...props} />
      ) : (
        <Graph {...props} />
      )}
    </main>
  );
}

/** The strongest supporting evidence: the shortest honest answer to "why is this here?". */
function strongestReason(h: Hypothesis): string | null {
  const top = h.supporting_evidence.reduce<Hypothesis["supporting_evidence"][number] | null>(
    (best, e) => (!best || e.level > best.level ? e : best),
    null,
  );
  return top ? `Why: ${top.summary}` : null;
}

const COLS = "grid grid-cols-[30px_minmax(180px,1.6fr)_190px_100px_130px] items-center gap-3 px-5";

function RankedList({ snapshot, runlog, hypotheses, selectedId, onSelect }: Props) {
  const currency = snapshot.labels.currency;
  return (
    <>
      <div
        className={`${COLS} h-[30px] flex-none whitespace-nowrap border-b border-line bg-surface2 text-[11px] uppercase tracking-[.07em] text-ink3`}
      >
        <span>#</span>
        <span>Subject · scheme</span>
        <span>State</span>
        <span className="text-right">Evidence pts</span>
        <span className="text-right">Exposure · loss</span>
      </div>
      <div className="flex-1 overflow-auto">
        {hypotheses.map((h) => {
          const subject = findNode(snapshot, h.subject_id);
          const selected = h.hypothesis_id === selectedId;
          const change = pointsChange(runlog, h.hypothesis_id);
          const delta = change ? change.after - change.before : 0;
          const loss = h.severity.verified_loss;
          return (
            <div
              key={h.hypothesis_id}
              role="button"
              tabIndex={0}
              aria-pressed={selected}
              onClick={() => onSelect(h.hypothesis_id)}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") onSelect(h.hypothesis_id);
              }}
              className={`${COLS} h-[74px] cursor-pointer border-b border-line ${
                selected ? "bg-sel shadow-[inset_3px_0_0_var(--ink)]" : "bg-surface"
              }`}
            >
              <span className={`font-mono text-sm font-semibold ${h.rank ? "text-ink" : "text-ink3"}`}>
                {h.rank ?? "—"}
              </span>
              <div className="flex min-w-0 flex-col">
                <span
                  className={`truncate text-[14.5px] font-semibold ${
                    subject?.label ? "" : "text-ink3 italic"
                  }`}
                >
                  {subject?.label ?? NO_TITLE}
                </span>
                <span className="truncate text-xs text-ink3">
                  <span className="font-mono">{h.hypothesis_id}</span> ·{" "}
                  {humanize(subject?.subject_kind ?? "unknown")} ·{" "}
                  <span className="text-ink2">{humanize(h.scheme)}</span>
                </span>
                <span className="truncate text-xs text-ink2">{strongestReason(h) ?? "no supporting evidence"}</span>
              </div>
              <div>
                <StateChip state={h.state} />
              </div>
              <div className="flex flex-col items-end">
                <span className="font-mono text-[17px] font-semibold">{h.evidence_points}</span>
                <span className="font-mono text-[11px] whitespace-nowrap text-ink3">
                  {change && delta !== 0
                    ? `${delta > 0 ? "+" : "−"}${Math.abs(delta)} · step ${change.step}`
                    : ""}
                </span>
              </div>
              <div className="flex flex-col items-end whitespace-nowrap">
                <span className="font-mono text-[13px]">
                  {money(h.severity.suspected_exposure, currency)}
                </span>
                <span
                  className={`font-mono text-xs ${
                    loss == null ? "text-ink3" : loss ? "font-semibold" : ""
                  }`}
                >
                  {loss == null ? "not verified" : `${money(loss, currency)} verified`}
                </span>
              </div>
            </div>
          );
        })}
      </div>
    </>
  );
}

function Scatter({ snapshot, hypotheses, selectedId, onSelect }: Props) {
  const currency = snapshot.labels.currency;
  const xMax = Math.max(50, Math.ceil(Math.max(...hypotheses.map((h) => h.evidence_points)) / 10) * 10);
  const exposures = hypotheses.map((h) => Math.max(1, h.severity.suspected_exposure));
  const lo = Math.floor(Math.log10(Math.min(...exposures)));
  const hi = Math.max(lo + 1, Math.ceil(Math.log10(Math.max(...exposures))));
  const yTicks = Array.from({ length: hi - lo + 1 }, (_, i) => lo + i);
  const xTicks = Array.from({ length: 6 }, (_, i) => (xMax / 5) * i);
  const y = (exposure: number) => ((Math.log10(Math.max(1, exposure)) - lo) / (hi - lo)) * 100;
  const zones = scatterZones(hypotheses);
  const zx = zones.points === null ? null : (zones.points / xMax) * 100;
  const zy = zones.exposure === null ? null : y(zones.exposure);

  return (
    <div className="grid min-h-0 flex-1 grid-cols-[72px_1fr] grid-rows-[1fr_44px] pt-5 pr-7 pb-2 pl-3">
      <div className="relative font-mono text-[11.5px] text-ink3">
        {yTicks.map((t) => (
          <span
            key={t}
            className="absolute right-2 translate-y-1/2"
            style={{ bottom: `${((t - lo) / (hi - lo)) * 100}%` }}
          >
            {money(10 ** t, currency)}
          </span>
        ))}
        <span className="absolute top-[28%] left-0 rotate-180 font-sans [writing-mode:vertical-rl]">
          Suspected exposure · log
        </span>
      </div>
      <div className="relative border-b border-l border-line2">
        {yTicks.slice(1).map((t) => (
          <div
            key={t}
            className="absolute inset-x-0 border-t border-dashed border-line"
            style={{ bottom: `${((t - lo) / (hi - lo)) * 100}%` }}
          />
        ))}
        {zx !== null && zy !== null && (
          <>
            <div
              className="absolute top-0 left-0 bg-orange-bg/60"
              style={{ width: `${zx}%`, height: `${100 - zy}%` }}
            />
            <div
              className="absolute top-0 right-0 bg-green-bg/50"
              style={{ width: `${100 - zx}%`, height: `${100 - zy}%` }}
            />
            <ZoneLabel className="top-2 left-3" tone="text-orange">
              Worth digging · high stakes, weak support
            </ZoneLabel>
            <ZoneLabel className="top-2 right-3 text-right" tone="text-green">
              Ready for review · high stakes
            </ZoneLabel>
            <ZoneLabel className="bottom-2 left-3" tone="text-ink3">
              Low priority
            </ZoneLabel>
            <ZoneLabel className="right-3 bottom-2 text-right" tone="text-ink3">
              Supported · small amounts
            </ZoneLabel>
          </>
        )}
        {zx !== null && (
          <div className="absolute inset-y-0 border-l border-dashed border-ink3" style={{ left: `${zx}%` }}>
            <span className="absolute bottom-8 left-1.5 bg-surface px-1 font-mono text-[11px] whitespace-nowrap text-ink2">
              {zones.points} pts · weakest that reached review
            </span>
          </div>
        )}
        {zy !== null && zones.exposure !== null && (
          <div className="absolute inset-x-0 border-t border-dashed border-ink3" style={{ bottom: `${zy}%` }}>
            <span className="absolute right-1.5 bottom-1 bg-surface px-1 font-mono text-[11px] whitespace-nowrap text-ink2">
              median exposure {money(zones.exposure, currency)}
            </span>
          </div>
        )}
        {hypotheses.map((h) => {
          const s = stateStyle(h.state);
          const right = h.evidence_points > xMax / 2;
          const selected = h.hypothesis_id === selectedId;
          return (
            <button
              key={h.hypothesis_id}
              type="button"
              onClick={() => onSelect(h.hypothesis_id)}
              className={`absolute flex items-center gap-[7px] whitespace-nowrap ${
                right ? "flex-row-reverse" : ""
              }`}
              style={{
                left: `${(h.evidence_points / xMax) * 100}%`,
                bottom: `${y(h.severity.suspected_exposure)}%`,
                transform: right ? "translate(calc(-100% + 9px), 9px)" : "translate(-9px, 9px)",
              }}
            >
              <span
                className="flex size-[18px] items-center justify-center rounded-full text-[10px]"
                style={{
                  background: s.bg,
                  color: s.fg,
                  border: `1.5px ${s.borderStyle} ${s.border}`,
                  boxShadow: selected ? "0 0 0 3px var(--surface), 0 0 0 5px var(--ink)" : "none",
                }}
              >
                {s.glyph}
              </span>
              <span
                className="bg-surface px-1 text-xs"
                style={{ textDecoration: s.strike ? "line-through" : "none" }}
              >
                <span className="font-mono font-semibold">{h.hypothesis_id}</span>{" "}
                {findNode(snapshot, h.subject_id)?.label ?? "(no title)"}{" "}
                <span className="text-ink3">· {s.label}</span>
              </span>
            </button>
          );
        })}
      </div>
      <div />
      <div className="relative font-mono text-[11.5px] text-ink3">
        {xTicks.map((t) => (
          <span key={t} className="absolute top-1.5 -translate-x-1/2" style={{ left: `${(t / xMax) * 100}%` }}>
            {t}
          </span>
        ))}
        <span className="absolute top-6 left-1/2 -translate-x-1/2 font-sans whitespace-nowrap">
          Evidence points: how well supported. Height: how much is at stake. Two separate axes.
        </span>
      </div>
    </div>
  );
}

function ZoneLabel({ className, tone, children }: { className: string; tone: string; children: string }) {
  return (
    <span
      className={`pointer-events-none absolute text-[11px] font-semibold tracking-[0.06em] uppercase ${tone} ${className}`}
    >
      {children}
    </span>
  );
}

const GH = 420;
const NODE_SPACING = 172;

function Graph({ snapshot, hypotheses, selectedId, onSelect }: Props) {
  const currency = snapshot.labels.currency;
  const linked = new Set(snapshot.edges.flatMap((e) => [e.person_id, e.subject_id]));
  const subjects = snapshot.nodes.filter(
    (n) => n.kind === "subject" && (linked.has(n.node_id) || hypotheses.some((h) => h.subject_id === n.node_id)),
  );
  const people = snapshot.nodes.filter((n) => n.kind === "person" && linked.has(n.node_id));
  // Wide enough that neighbouring nodes never overlap; the view scrolls sideways if needed.
  const GW = Math.max(880, Math.max(people.length, subjects.length) * NODE_SPACING);
  const position = new Map<string, [number, number]>();
  people.forEach((n, i) => position.set(n.node_id, [((i + 0.5) / people.length) * GW, 0.13 * GH]));
  subjects.forEach((n, i) => position.set(n.node_id, [((i + 0.5) / subjects.length) * GW, 0.86 * GH]));
  const hypothesisOf = (subjectId: string) => hypotheses.find((h) => h.subject_id === subjectId);
  const edges = snapshot.edges.filter((e) => position.has(e.person_id) && position.has(e.subject_id));

  return (
    <div className="flex min-h-0 flex-1 flex-col items-start gap-2 overflow-auto px-5 py-3.5">
      <div className="relative flex-none" style={{ width: GW, height: GH }}>
        <svg width={GW} height={GH} className="absolute inset-0">
          {edges.map((e) => {
            const [x1, y1] = position.get(e.person_id)!;
            const [x2, y2] = position.get(e.subject_id)!;
            const hidden = e.hidden_links.length > 0;
            return (
              <line
                key={e.edge_id}
                x1={x1}
                y1={y1}
                x2={x2}
                y2={y2}
                stroke={stateLine(e.state)}
                strokeWidth={hidden ? 4 : e.state === "UNFLAGGED" ? 1.5 : 2.5}
                strokeDasharray={
                  e.state === "SUSPICION" ? "6 5" : e.state === "CLEARED_FOR_HYPOTHESIS" ? "1 5" : undefined
                }
              />
            );
          })}
        </svg>
        {edges.map((e, i) => {
          const [x1, y1] = position.get(e.person_id)!;
          const [x2, y2] = position.get(e.subject_id)!;
          const t = i % 2 ? 0.36 : 0.62;
          const roles = (["preparer", "approver", "beneficiary"] as const)
            .filter((r) => e.roles[r] > 0)
            .map((r) => `${r} ×${e.roles[r]}`);
          if (e.roles.interested_party) roles.push("interested party");
          return (
            <div
              key={e.edge_id}
              className="absolute -translate-x-1/2 -translate-y-1/2 bg-surface px-[5px] py-px text-center text-[11px] leading-[1.3] whitespace-nowrap"
              style={{ left: x1 + (x2 - x1) * t, top: y1 + (y2 - y1) * t }}
            >
              <div>{roles.join(" · ")}</div>
              <div className="font-mono text-ink2">{money(e.total_amount, currency)}</div>
              {e.hidden_links.map((link) => (
                <div key={link.type} className="max-w-[180px] font-semibold whitespace-normal">
                  ⚑ hidden: {humanize(link.type)}
                </div>
              ))}
            </div>
          );
        })}
        {[...people, ...subjects].map((n) => {
          const s = stateStyle(n.state);
          const [left, top] = position.get(n.node_id)!;
          const isSubject = n.kind === "subject";
          const hypothesis = isSubject
            ? hypothesisOf(n.node_id)
            : (hypotheses.find((h) =>
                snapshot.edges.some(
                  (e) => e.person_id === n.node_id && e.subject_id === h.subject_id && e.state !== "UNFLAGGED",
                ),
              ) ?? hypotheses.find((h) => h.persons.some((p) => p.person_id === n.node_id)));
          const selected = isSubject && hypothesis?.hypothesis_id === selectedId;
          return (
            <button
              key={n.node_id}
              type="button"
              disabled={!hypothesis}
              onClick={() => hypothesis && onSelect(hypothesis.hypothesis_id)}
              className={`absolute max-w-[164px] -translate-x-1/2 -translate-y-1/2 px-3 py-[5px] text-center disabled:opacity-100 ${
                isSubject ? "rounded-[3px]" : "rounded-full"
              }`}
              style={{
                left,
                top,
                background: s.bg === "transparent" ? "var(--surface)" : s.bg,
                color: s.fg,
                border: `1.5px ${s.borderStyle} ${s.border}`,
                boxShadow: selected ? "0 0 0 3px var(--surface), 0 0 0 5px var(--ink)" : "none",
              }}
            >
              <div className="truncate text-[12.5px] font-semibold">
                <span className="text-[9px]">{s.glyph}</span> {n.label ?? "(no title)"}
              </div>
              <div className="truncate text-[10.5px]">
                {isSubject
                  ? hypothesis
                    ? `${hypothesis.hypothesis_id} · ${humanize(hypothesis.scheme)}`
                    : humanize(n.subject_kind ?? "")
                  : (n.title ?? "")}
              </div>
            </button>
          );
        })}
      </div>
      <div className="flex gap-[18px] text-xs text-ink2">
        <span>Round: person</span>
        <span>Square: subject</span>
        <span>Link label: role × entries, total amount</span>
        <span className="font-semibold text-ink">⚑ hidden link found in a document</span>
        <span>Colour and glyph: state</span>
      </div>
    </div>
  );
}
