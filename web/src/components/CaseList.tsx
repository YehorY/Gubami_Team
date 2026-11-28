"use client";

import type { Hypothesis, Snapshot } from "@/domain/contract";
import { findNode, humanize, money } from "@/domain/view";
import { Caps, StateChip } from "./ui";

interface Props {
  snapshot: Snapshot;
  hypotheses: Hypothesis[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}

// The list is grouped by what the auditor has to do, not by score.
const GROUPS: { title: string; hint: string; states: string[] }[] = [
  { title: "Needs your decision", hint: "verified and waiting for review", states: ["READY_FOR_REVIEW"] },
  { title: "Approved", hint: "in the tray, not sent", states: ["APPROVED_FOR_SUBMISSION"] },
  { title: "Still being investigated", hint: "not proven", states: ["SUSPICION", "EVIDENCE_REQUESTED"] },
  { title: "Closed", hint: "sent, cleared or withdrawn", states: ["ACCUSED", "CLEARED_FOR_HYPOTHESIS", "WITHDRAWN"] },
];
const KNOWN = new Set(GROUPS.flatMap((g) => g.states));

/** The strongest supporting evidence: the shortest honest answer to "why is this here?". */
function strongestReason(h: Hypothesis): string {
  const top = h.supporting_evidence.reduce<Hypothesis["supporting_evidence"][number] | null>(
    (best, e) => (!best || e.level > best.level ? e : best),
    null,
  );
  return top?.summary ?? "No supporting evidence.";
}

export function CaseList({ snapshot, hypotheses, selectedId, onSelect }: Props) {
  const currency = snapshot.labels.currency;
  // A state this build does not know still shows up, under investigation.
  const groups = GROUPS.map((g, i) => ({
    ...g,
    items: hypotheses.filter((h) => g.states.includes(h.state) || (i === 2 && !KNOWN.has(h.state))),
  })).filter((g) => g.items.length > 0);

  return (
    <nav aria-label="Cases" className="flex w-[430px] flex-none flex-col overflow-auto border-r border-line bg-surface">
      {groups.map((group) => (
        <section key={group.title}>
          <div className="sticky top-0 z-[1] flex items-baseline gap-2 border-b border-line bg-surface2 px-5 py-2">
            <span className="text-[13px] font-semibold">{group.title}</span>
            <span className="font-mono text-[12.5px] text-ink2">{group.items.length}</span>
            <Caps className="ml-auto normal-case tracking-normal">{group.hint}</Caps>
          </div>
          {group.items.map((h) => {
            const subject = findNode(snapshot, h.subject_id);
            const selected = h.hypothesis_id === selectedId;
            return (
              <button
                key={h.hypothesis_id}
                type="button"
                aria-current={selected ? "true" : undefined}
                onClick={() => onSelect(h.hypothesis_id)}
                className={`flex w-full flex-col gap-1.5 border-b border-line px-5 py-3 text-left transition-colors duration-150 ${
                  selected ? "bg-sel shadow-[inset_3px_0_0_var(--ink)]" : "hover:bg-surface2"
                }`}
              >
                <span className="flex items-baseline justify-between gap-3">
                  <span className={`truncate text-[15px] font-semibold ${subject?.label ? "" : "text-ink3 italic"}`}>
                    {subject?.label ?? "(no title in ledger)"}
                  </span>
                  <span className="flex-none font-mono text-[13px]">
                    {money(h.severity.suspected_exposure, currency)}
                  </span>
                </span>
                <span className="text-xs text-ink3">
                  {humanize(h.scheme)} · <span className="font-mono">{h.hypothesis_id}</span>
                </span>
                <span className="line-clamp-2 text-[13px] text-pretty text-ink2">{strongestReason(h)}</span>
                <span className="mt-0.5 flex items-center justify-between gap-3">
                  <StateChip state={h.state} />
                  <span className="font-mono text-[11.5px] text-ink3">{h.evidence_points} evidence pts</span>
                </span>
              </button>
            );
          })}
        </section>
      ))}
    </nav>
  );
}
