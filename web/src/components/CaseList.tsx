"use client";

import { useState } from "react";
import type { Hypothesis, Snapshot } from "@/domain/contract";
import { carriedBy, caseGroup, CASE_GROUPS, matchesSearch, orderBySeriousness, severityOf, type CaseGroupId } from "@/domain/cases";
import { findNode, humanize, money, sendNote } from "@/domain/view";
import { BandChip, Caps, SendNoteBox, StateChip } from "./ui";

interface Props {
  snapshot: Snapshot;
  hypotheses: Hypothesis[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}

/** The strongest supporting evidence: the shortest honest answer to "why is this here?". */
function strongestReason(h: Hypothesis): string {
  const top = h.supporting_evidence.reduce<Hypothesis["supporting_evidence"][number] | null>(
    (best, e) => (!best || e.level > best.level ? e : best),
    null,
  );
  return top?.summary ?? "No supporting evidence.";
}

/**
 * Grouped by what the auditor has to do, not by score: findings and ready cases first, then
 * strong candidates, then what is still open, then what is closed. A score of 0 on a ready or
 * accused case never sinks it to the bottom.
 */
export function CaseList({ snapshot, hypotheses, selectedId, onSelect }: Props) {
  const currency = snapshot.labels.currency;
  const [filter, setFilter] = useState<CaseGroupId | "all">("all");
  const [query, setQuery] = useState("");
  const [serious, setSerious] = useState(false);

  // `hypotheses` arrive in display order (orderCases); each is grouped once per render.
  const groupOf = new Map(hypotheses.map((h) => [h.hypothesis_id, caseGroup(snapshot, h)]));
  const counts = new Map<CaseGroupId, number>();
  for (const g of groupOf.values()) counts.set(g, (counts.get(g) ?? 0) + 1);
  const visible = hypotheses.filter(
    (h) => (filter === "all" || groupOf.get(h.hypothesis_id) === filter) && matchesSearch(snapshot, h, query),
  );
  const groups = serious
    ? [
        {
          id: "serious",
          title: "Most serious first",
          hint: "by band, then documented amount",
          items: orderBySeriousness(snapshot, visible),
        },
      ]
    : CASE_GROUPS.map((g) => ({
        ...g,
        items: visible.filter((h) => groupOf.get(h.hypothesis_id) === g.id),
      })).filter((g) => g.items.length > 0);
  const anySeverity = hypotheses.some((h) => severityOf(snapshot, h));

  const chip = (id: CaseGroupId | "all", label: string, n: number) => (
    <button
      key={id}
      type="button"
      aria-pressed={filter === id}
      onClick={() => setFilter(id)}
      className={`rounded-sm border px-2 py-0.5 text-xs font-semibold whitespace-nowrap ${
        filter === id ? "border-accent bg-accent text-on-accent" : "border-line2 bg-surface text-ink2 hover:text-ink"
      }`}
    >
      {label} <span className="font-mono">{n}</span>
    </button>
  );

  return (
    <nav
      aria-label="Cases"
      className="flex w-[340px] flex-none flex-col border-r border-line bg-surface 2xl:w-[430px]"
    >
      <div className="flex flex-none flex-col gap-2 border-b border-line bg-surface px-4 py-2.5">
        <input
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search a name, subject or ID"
          aria-label="Search cases"
          className="w-full rounded border border-line2 bg-surface px-2.5 py-1.5 text-sm"
        />
        <div className="flex flex-wrap gap-1">
          {chip("all", "All", hypotheses.length)}
          {CASE_GROUPS.filter((g) => counts.get(g.id)).map((g) => chip(g.id, g.filter, counts.get(g.id) ?? 0))}
        </div>
        {anySeverity && (
          <label className="flex cursor-pointer items-center gap-1.5 text-xs text-ink2">
            <input type="checkbox" checked={serious} onChange={(e) => setSerious(e.target.checked)} className="accent-ink" />
            Most serious first
          </label>
        )}
      </div>
      <div className="min-h-0 flex-1 overflow-auto">
      {groups.length === 0 && <div className="px-5 py-4 text-sm text-ink3">No case matches.</div>}
      {groups.map((group) => (
        <section key={group.id}>
          <div className="sticky top-0 z-[1] flex items-baseline gap-2 border-b border-line bg-surface2 px-5 py-2">
            <span className="text-sm font-semibold">{group.title}</span>
            <span className="font-mono text-sm text-ink2">{group.items.length}</span>
            <Caps className="ml-auto truncate normal-case tracking-normal">{group.hint}</Caps>
          </div>
          {group.items.map((h) => {
            const subject = findNode(snapshot, h.subject_id);
            const selected = h.hypothesis_id === selectedId;
            const severity = severityOf(snapshot, h);
            const people = snapshot.findings
              .filter((f) => f.hypothesis_id === h.hypothesis_id)
              .map((f) => f.accusation.name)
              .concat(
                (snapshot.candidates ?? [])
                  .filter((c) => c.hypothesis_id === h.hypothesis_id && !c.promoted)
                  .map((c) => {
                    const name = findNode(snapshot, c.person_id)?.label ?? c.person_id;
                    const with_ = c.accomplice_of ? findNode(snapshot, c.accomplice_of.person_id)?.label : null;
                    return with_ ? `${name} (acted together with ${with_})` : name;
                  }),
              );
            return (
              <button
                key={h.hypothesis_id}
                type="button"
                aria-current={selected ? "true" : undefined}
                onClick={() => onSelect(h.hypothesis_id)}
                className={`flex w-full flex-col gap-1.5 border-b border-line px-5 py-3 text-left transition-colors duration-150 ${
                  selected ? "bg-sel shadow-[inset_3px_0_0_var(--accent)]" : "hover:bg-surface2"
                }`}
              >
                <span className="flex items-baseline justify-between gap-3">
                  <span className={`truncate text-md font-semibold ${subject?.label ? "" : "text-ink3 italic"}`}>
                    {subject?.label ?? "(no title in ledger)"}
                  </span>
                  <span className="flex-none font-mono text-sm">
                    {money(h.severity.suspected_exposure, currency)}
                  </span>
                </span>
                <span className="text-xs text-ink3">
                  {humanize(h.scheme)} · <span className="font-mono">{h.hypothesis_id}</span>
                  {people.length > 0 && <span className="text-ink"> · {people.join(", ")}</span>}
                </span>
                {groupOf.get(h.hypothesis_id) === "merged" &&
                  carriedBy(snapshot, h).map((f) => (
                    <span key={f.finding_id} className="text-xs font-semibold text-ink">
                      Part of the finding on {f.accusation.name} ({f.finding_id})
                    </span>
                  ))}
                {/* Task 61: an unknown send outcome or a stale authorisation, on the row itself. */}
                {snapshot.findings
                  .filter((f) => f.hypothesis_id === h.hypothesis_id)
                  .flatMap((f) => {
                    const note = sendNote(f);
                    return note ? [<SendNoteBox key={f.finding_id} note={note} compact />] : [];
                  })}
                <span className="line-clamp-2 text-sm text-pretty text-ink2">{strongestReason(h)}</span>
                <span className="mt-0.5 flex items-center justify-between gap-3">
                  <span className="flex items-center gap-1.5">
                    <StateChip state={h.state} />
                    {severity && <BandChip band={severity.band} basis={severity.sentence} />}
                  </span>
                  <span className="font-mono text-xs text-ink3">{h.evidence_points} evidence pts</span>
                </span>
              </button>
            );
          })}
        </section>
      ))}
      </div>
    </nav>
  );
}
