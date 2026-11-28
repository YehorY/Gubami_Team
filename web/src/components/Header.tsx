"use client";

import Link from "next/link";
import { useState } from "react";
import type { Backend } from "@/data/backend";
import type { Snapshot } from "@/domain/contract";
import { humanize } from "@/domain/view";
import { Caps } from "./ui";

/** The organisers' latest answer on practice, as they reported it. */
export function practiceLine(snapshot: Snapshot): string {
  const results = snapshot.accusations.flatMap((a) => (a.practice_result ? [a.practice_result] : []));
  if (results.length === 0) return "no accusations sent yet";
  const latest = results.reduce((a, b) => (b.found >= a.found ? b : a));
  return `found ${latest.found} of ${latest.culprits} · ${latest.wrong} wrong`;
}

export function ProfileStrip({ snapshot, mock }: { snapshot: Snapshot; mock?: boolean }) {
  const practice = snapshot.profile !== "final";
  const prefix = mock ? "Mock data · " : "";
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
      {prefix}
      {practice
        ? `Practice profile · ${practiceLine(snapshot)} · instant results`
        : "Final profile · accusations are real · results after the event"}
    </div>
  );
}

export function Header({ snapshot, backend }: { snapshot: Snapshot; backend: Backend }) {
  const [healthOpen, setHealthOpen] = useState(false);
  const { budget, stage0, labels } = snapshot;
  const practice = snapshot.profile !== "final";
  const share = (n: number) => `${Math.min(100, budget.cap > 0 ? (n / budget.cap) * 100 : 0)}%`;
  const percent = (rate: number) => `${(rate * 100).toFixed(1).replace(/\.0$/, "")}%`;

  return (
    <>
      <ProfileStrip snapshot={snapshot} mock={backend.kind === "mock"} />
      <header className="relative flex h-20 flex-none items-center gap-[22px] whitespace-nowrap border-b border-line bg-surface px-6">
        <div className="flex flex-col gap-[3px]">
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
        <div className="flex-1" />
        <div className="flex flex-none items-center gap-3.5 rounded-md border-[1.5px] border-ink px-4 py-[7px]">
          <span className="font-mono text-5xl leading-none font-semibold tracking-[-.02em]">
            {budget.spent}
          </span>
          <div className="flex flex-col gap-1">
            <span className="text-[19px] font-medium">
              spent · floor {budget.floor} · cap {budget.cap}
            </span>
            <div className="relative h-[7px] w-[250px] bg-line">
              <div className="absolute inset-y-0 left-0 bg-ink" style={{ width: share(budget.spent) }} />
              <div
                className="absolute -inset-y-[3px] w-0.5 bg-ink2"
                style={{ left: share(budget.floor) }}
                title={`floor ${budget.floor}`}
              />
            </div>
            <span className="text-[12.5px] text-ink2">
              budget in {budget.unit} · control requests{" "}
              <strong className="font-semibold text-ink">
                {budget.control_spent} of {budget.control_reserved}
              </strong>
            </span>
          </div>
        </div>
        <Link
          href="/guide"
          className="flex-none rounded-[5px] border border-line2 bg-surface px-2.5 py-1.5 text-[12.5px] text-ink2"
        >
          Guide
        </Link>
        <button
          type="button"
          onClick={() => setHealthOpen(!healthOpen)}
          aria-expanded={healthOpen}
          className="flex-none rounded-[5px] border border-line2 bg-surface px-2.5 py-1.5 text-[12.5px] text-ink2"
        >
          Data health {healthOpen ? "▴" : "▾"}
        </button>
        {healthOpen && (
          <div className="absolute top-[72px] right-6 z-[15] flex w-[400px] flex-col gap-2.5 whitespace-normal rounded-[5px] border border-line2 bg-surface px-4 py-3.5 text-[13px] shadow-[0_10px_30px_rgba(0,0,0,.14)]">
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
