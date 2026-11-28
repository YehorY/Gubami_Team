"use client";

import Link from "next/link";
import { useState } from "react";
import type { Backend } from "@/data/backend";
import type { Snapshot } from "@/domain/contract";
import { humanize } from "@/domain/view";
import { Caps } from "./ui";

export type View = "cases" | "scatter" | "graph";
const VIEWS: [View, string][] = [
  ["cases", "Cases"],
  ["scatter", "Scatter"],
  ["graph", "Graph"],
];

export function ProfileStrip({ snapshot, mock }: { snapshot: Snapshot; mock?: boolean }) {
  const practice = snapshot.profile !== "final";
  return (
    <div
      className="flex h-[22px] flex-none items-center justify-center border-b border-ink text-[11.5px] font-semibold uppercase tracking-widest"
      style={
        practice
          ? {
              background: "repeating-linear-gradient(135deg,var(--surface) 0 8px,var(--line) 8px 16px)",
              color: "var(--ink)",
            }
          : { background: "var(--ink)", color: "var(--surface)" }
      }
    >
      {mock ? "Mock data · " : ""}
      {practice
        ? "Practice profile · instant results"
        : "Final profile · accusations are real · results after the event"}
    </div>
  );
}

/** How many culprits the organisers have confirmed so far, as they last reported it. */
function Culprits({ snapshot }: { snapshot: Snapshot }) {
  const sent = snapshot.accusations.filter((a) => a.status !== "not_sent").length;
  const results = snapshot.accusations.flatMap((a) => (a.practice_result ? [a.practice_result] : []));
  const latest = results.length ? results.reduce((a, b) => (b.found >= a.found ? b : a)) : null;

  if (!latest) {
    return (
      <div className="flex flex-col items-end">
        <Caps>Accusations</Caps>
        <span className="text-[14.5px] font-semibold">
          {sent === 0
            ? "none sent yet"
            : `${sent} sent · ${snapshot.profile === "final" ? "results after the event" : "no result yet"}`}
        </span>
      </div>
    );
  }
  return (
    <div className="flex items-center gap-3" aria-label={`Culprits found: ${latest.found} of ${latest.culprits}`}>
      <div className="flex flex-col items-end">
        <Caps>Culprits found</Caps>
        <span className="text-[14.5px] font-semibold">
          {latest.found} of {latest.culprits}
          {latest.wrong > 0 && <span className="text-red"> · {latest.wrong} wrong</span>}
        </span>
      </div>
      <div className="flex gap-1.5">
        {Array.from({ length: latest.culprits }, (_, i) => (
          <span
            key={i}
            className={`flex size-[22px] items-center justify-center rounded-full border-[1.5px] text-[11px] font-semibold transition-colors duration-500 ${
              i < latest.found ? "border-red bg-red text-on-red" : "border-dashed border-line2 text-ink3"
            }`}
          >
            {i < latest.found ? "✓" : ""}
          </span>
        ))}
      </div>
    </div>
  );
}

interface Props {
  snapshot: Snapshot;
  backend: Backend;
  view: View;
  onView: (view: View) => void;
  onOpenTray: () => void;
}

export function Header({ snapshot, backend, view, onView, onOpenTray }: Props) {
  const [healthOpen, setHealthOpen] = useState(false);
  const { budget, stage0, labels } = snapshot;
  const practice = snapshot.profile !== "final";
  const percent = (rate: number) => `${(rate * 100).toFixed(1).replace(/\.0$/, "")}%`;
  const approved = snapshot.findings.filter(
    (f) => f.review.decision === "approved" && f.external_status === "not_accused",
  ).length;
  const sent = snapshot.accusations.filter((a) => a.status !== "not_sent").length;
  const quiet = "flex-none rounded-[5px] border border-line2 bg-surface px-2.5 py-1.5 text-[12.5px] text-ink2";

  return (
    <>
      <ProfileStrip snapshot={snapshot} mock={backend.kind === "mock"} />
      <header className="relative flex h-[68px] flex-none items-center gap-6 whitespace-nowrap border-b border-line bg-surface px-6">
        <div className="flex flex-col gap-0.5">
          <div className="flex items-center gap-2.5">
            <span className="text-[17px] font-semibold">{labels.company}</span>
            <span
              className="rounded-[3px] px-2 py-px text-[11.5px] font-semibold uppercase tracking-[.08em]"
              style={
                practice
                  ? { border: "1.5px dashed var(--ink)" }
                  : { border: "1.5px solid var(--ink)", background: "var(--ink)", color: "var(--surface)" }
              }
            >
              {practice ? "Practice" : "Final"}
            </span>
          </div>
          <div className="text-[12.5px] text-ink3">
            {snapshot.dataset} · {stage0.entries.toLocaleString("en-US")} entries · {labels.currency}
            {labels.person_level ? "" : " · no person-level data"}
          </div>
        </div>

        <nav aria-label="Views" className="flex gap-1 rounded-md border border-line bg-surface2 p-[3px]">
          {VIEWS.map(([id, label]) => (
            <button
              key={id}
              type="button"
              aria-pressed={view === id}
              onClick={() => onView(id)}
              className={`rounded px-3 py-1 text-[13px] font-semibold transition-colors duration-150 ${
                view === id ? "bg-ink text-surface" : "text-ink2 hover:text-ink"
              }`}
            >
              {label}
            </button>
          ))}
        </nav>

        <div className="flex-1" />
        <Culprits snapshot={snapshot} />
        <button
          type="button"
          disabled={!approved && !sent}
          onClick={onOpenTray}
          className={`flex-none rounded-[5px] border-[1.5px] px-3.5 py-[7px] text-[13.5px] font-semibold ${
            approved ? "border-orange bg-orange text-white" : "border-line2 bg-surface text-ink"
          }`}
        >
          {approved ? `Send ${approved} approved…` : sent ? "Sent accusations" : "Nothing to send"}
        </button>
        <Link href="/guide" className={quiet}>
          Guide
        </Link>
        <button type="button" onClick={() => setHealthOpen(!healthOpen)} aria-expanded={healthOpen} className={quiet}>
          Data health {healthOpen ? "▴" : "▾"}
        </button>
        {healthOpen && (
          <div className="absolute top-[60px] right-6 z-[15] flex w-[400px] flex-col gap-2.5 whitespace-normal rounded-[5px] border border-line2 bg-surface px-4 py-3.5 text-[13px] shadow-[0_10px_30px_rgba(0,0,0,.14)]">
            <div className="flex justify-between">
              <span>Entries parsed</span>
              <span className="font-mono font-semibold">{stage0.entries.toLocaleString("en-US")}</span>
            </div>
            <div className="grid grid-cols-[1fr_auto] gap-x-3 gap-y-[3px] text-ink2">
              {Object.entries(stage0.parse_rate_by_source).map(([source, rate]) => (
                <div key={source} className="contents">
                  <span>{source}</span>
                  <span className="font-mono">{percent(rate)}</span>
                </div>
              ))}
            </div>
            <div className="flex justify-between border-t border-line pt-2">
              <span>Documents requested, in {budget.unit}</span>
              <span className="font-mono font-semibold">{budget.spent}</span>
            </div>
            <div className="grid grid-cols-[1fr_auto] gap-x-3 gap-y-[3px] text-ink2">
              <span>Fewest possible: one per accusation</span>
              <span className="font-mono">{budget.floor}</span>
              <span>Our own ceiling</span>
              <span className="font-mono">{budget.cap}</span>
              <span>Control requests on unflagged entries</span>
              <span className="font-mono">
                {budget.control_spent} of {budget.control_reserved}
              </span>
            </div>
            <div className="flex justify-between border-t border-line pt-2">
              <span>Active rules</span>
              <span className="font-mono font-semibold">{stage0.active_rules.length}</span>
            </div>
            <div className="flex flex-col gap-[3px]">
              <span>Disabled rules · {stage0.disabled_rules.length}</span>
              {stage0.disabled_rules.map((rule) => (
                <span key={rule.rule_id} className="text-ink2">
                  {humanize(rule.rule_id)} · missing field{" "}
                  <span className="font-mono">{rule.missing.join(", ")}</span>
                </span>
              ))}
            </div>
            <Caps>
              {backend.kind === "mock" ? "mock data" : backend.kind === "live" ? "live backend" : "read-only snapshot"}{" "}
              · run {snapshot.run_id}
            </Caps>
          </div>
        )}
      </header>
    </>
  );
}
