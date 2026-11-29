"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import type { Backend, EngineView } from "@/data/backend";
import type { Snapshot } from "@/domain/contract";
import { humanize, sendCounts, sentSummary, trayLabel } from "@/domain/view";
import { NoirToggle } from "./NoirToggle";
import { backendSearch, Caps, useLocationSearch } from "./ui";

export type View = "cases" | "scatter" | "graph";
const VIEWS: [View, string][] = [
  ["cases", "Cases"],
  ["scatter", "Scatter"],
  ["graph", "Graph"],
];

/**
 * Always on screen: which profile, which dataset and which backend this board is connected to. The
 * Final is red and spelled out, so it cannot be mistaken for practice (task 35 B1).
 */
export function ProfileStrip({ snapshot, backend }: { snapshot: Snapshot; backend: Pick<Backend, "kind" | "address"> }) {
  const practice = snapshot.profile !== "final";
  const source =
    backend.kind === "live"
      ? `backend ${backend.address}`
      : backend.kind === "snapshot"
        ? `read-only snapshot ${backend.address}`
        : backend.address;
  return (
    <div
      data-testid="profile-strip"
      data-profile={practice ? "practice" : "final"}
      className={`flex flex-none items-center justify-center gap-3 overflow-hidden border-b border-ink px-4 text-xs font-semibold whitespace-nowrap ${
        practice ? "h-6" : "h-8 text-sm"
      }`}
      style={
        practice
          ? {
              background: "repeating-linear-gradient(135deg,var(--surface) 0 8px,var(--line) 8px 16px)",
              color: "var(--ink)",
            }
          : { background: "var(--red)", color: "var(--on-red)" }
      }
    >
      <span className="uppercase tracking-widest">
        {backend.kind === "mock" ? "Mock data · " : ""}
        {practice
          ? "Practice profile · instant results"
          : "FINAL · accusations are real · results after the event"}
      </span>
      <span aria-hidden>|</span>
      <span className="min-w-0 truncate font-mono normal-case tracking-normal" title={source}>
        dataset {snapshot.dataset} · {source}
      </span>
    </div>
  );
}

/** How many culprits the organisers have confirmed so far, as they last reported it. */
function Culprits({ snapshot }: { snapshot: Snapshot }) {
  // Task 61 (L6): counted by accusation status; a withdrawn accusation is not "sent".
  const summary = sentSummary(sendCounts(snapshot));
  const results = snapshot.accusations.flatMap((a) => (a.practice_result ? [a.practice_result] : []));
  const latest = results.length ? results.reduce((a, b) => (b.found >= a.found ? b : a)) : null;

  if (!latest) {
    return (
      <div className="flex flex-none flex-col items-end">
        <Caps>Accusations</Caps>
        <span className="text-base font-semibold">
          {summary == null
            ? "none sent yet"
            : `${summary} · ${snapshot.profile === "final" ? "results after the event" : "no result yet"}`}
        </span>
      </div>
    );
  }
  return (
    <div className="flex flex-none items-center gap-3" aria-label={`Culprits found: ${latest.found} of ${latest.culprits}`}>
      <div className="flex flex-col items-end">
        <Caps>Culprits found</Caps>
        <span className="text-base font-semibold">
          {latest.found} of {latest.culprits}
          {latest.wrong > 0 && <span className="text-red"> · {latest.wrong} wrong</span>}
        </span>
      </div>
      <div className="flex gap-1.5">
        {Array.from({ length: latest.culprits }, (_, i) => (
          <span
            key={i}
            className={`flex size-6 items-center justify-center rounded-full border-[1.5px] text-2xs font-semibold transition-colors duration-500 ${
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

/** "Powered by ClickHouse: 107,930 ledger lines · 166 queries · 19.0 s" — only the parts it has. */
export function engineLine(e: EngineView): string | null {
  const parts = [
    e.ledger_lines != null ? `${e.ledger_lines.toLocaleString("en-US")} ledger lines` : null,
    e.queries.count > 0 ? `${e.queries.count.toLocaleString("en-US")} queries` : null,
    e.queries.total_ms > 0 ? `${(e.queries.total_ms / 1000).toFixed(1)} s` : null,
  ].filter(Boolean);
  return parts.length ? `Powered by ClickHouse: ${parts.join(" · ")}` : null;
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
  const search = useLocationSearch();
  // GET /engine: cheap but it re-reads the query journal, so once a minute is plenty.
  const [engine, setEngine] = useState<EngineView | null>(null);
  useEffect(() => {
    let alive = true;
    const pull = () =>
      backend.engine().then(
        (e) => alive && setEngine(e),
        () => undefined, // the pill is decoration; an error leaves the last value
      );
    void pull();
    const timer = window.setInterval(pull, 60_000);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [backend]);
  const engineText = engine ? engineLine(engine) : null;
  useEffect(() => {
    if (!healthOpen) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setHealthOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [healthOpen]);
  const { budget, stage0, labels } = snapshot;
  const practice = snapshot.profile !== "final";
  const percent = (rate: number) => `${(rate * 100).toFixed(1).replace(/\.0$/, "")}%`;
  // Authorised findings wait for the running loop; they never go into the next batch again. One whose
  // earlier send has an unknown outcome is counted apart, never as "waiting to send" (task 61).
  const counts = sendCounts(snapshot);
  const tray = trayLabel(counts);
  const quiet = "flex-none rounded-md border border-line2 bg-surface px-2.5 py-1.5 text-sm text-ink2";

  return (
    <>
      <ProfileStrip snapshot={snapshot} backend={backend} />
      {/* Task 40: only the company block shrinks (its second line truncates); the actions never leave the screen. */}
      <header className="relative flex h-16 flex-none items-center gap-4 whitespace-nowrap border-b border-line bg-surface px-6 2xl:gap-6">
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          <div className="flex min-w-0 items-center gap-2.5">
            <span className="truncate text-lg font-semibold">{labels.company}</span>
            <span
              className="rounded-sm px-2 py-px text-xs font-semibold uppercase tracking-caps"
              style={
                practice
                  ? { border: "1.5px dashed var(--ink)" }
                  : { border: "1.5px solid var(--ink)", background: "var(--ink)", color: "var(--surface)" }
              }
            >
              {practice ? "Practice" : "Final"}
            </span>
          </div>
          <div className="truncate text-sm text-ink3">
            {snapshot.dataset}
            {engineText ? (
              <span
                className="ml-1.5 rounded-sm border border-line2 px-1.5 py-px text-xs text-ink2"
                title={`${engine?.engine ?? "ClickHouse"}${engine?.version ? ` ${engine.version}` : ""}: the ledger is loaded and queried before any document is bought.`}
              >
                {engineText}
              </span>
            ) : (
              stage0.ledger_lines != null && (
                <span title="The ledger is loaded and queried in embedded ClickHouse (chDB) before any document is bought.">
                  {" "}· {stage0.ledger_lines.toLocaleString("en-US")} ledger lines · ClickHouse (chDB)
                </span>
              )
            )}{" "}
            · {stage0.entries.toLocaleString("en-US")} entries · {labels.currency}
            {labels.person_level ? "" : " · no person-level data"}
          </div>
        </div>

        <nav aria-label="Views" className="flex flex-none gap-1 rounded-md border border-line bg-surface2 p-1">
          {VIEWS.map(([id, label]) => (
            <button
              key={id}
              type="button"
              aria-pressed={view === id}
              onClick={() => onView(id)}
              className={`rounded px-3 py-1 text-sm font-semibold transition-colors duration-150 ${
                view === id ? "bg-accent text-on-accent" : "text-ink2 hover:text-ink"
              }`}
            >
              {label}
            </button>
          ))}
        </nav>

        {/* What the run has paid, always beside what it has found. */}
        <div
          className="flex flex-none flex-col items-end"
          title={`Our count ${budget.spent}${budget.metered_units != null ? ` · metered by the organisers ${budget.metered_units}` : ""}${
            budget.floor != null ? ` · fewest possible ${budget.floor}` : ""
          } · our ceiling ${budget.cap}`}
        >
          <Caps>{budget.metered_units != null ? "Units metered" : "Units spent"}</Caps>
          <span className="text-base font-semibold">
            {/* The organisers' metered figure is the one that counts; ours only when they gave none. */}
            <span className="font-mono">{budget.metered_units ?? budget.spent}</span>
            <span className="text-sm font-normal text-ink3">
              {" "}
              of {budget.cap}
              {budget.floor != null ? ` · floor ${budget.floor}` : ""}
            </span>
          </span>
        </div>
        <Culprits snapshot={snapshot} />
        <button
          type="button"
          disabled={!tray.enabled}
          onClick={onOpenTray}
          data-testid="tray-button"
          className={`flex-none rounded-md border-[1.5px] px-3.5 py-1.5 text-base font-semibold ${
            counts.approved
              ? "border-orange bg-orange text-on-orange"
              : counts.blocked
                ? "border-red bg-red-bg text-red"
                : "border-line2 bg-surface text-ink"
          }`}
        >
          {counts.blocked && !counts.approved ? "⚠ " : ""}
          {tray.text}
        </button>
        <Link href={`/guide${backendSearch(search)}`} className={quiet}>
          Guide
        </Link>
        <Link href={`/desk${backendSearch(search)}`} className={quiet} data-testid="desk-link">Desk</Link>
        <NoirToggle />
        <button type="button" onClick={() => setHealthOpen(!healthOpen)} aria-expanded={healthOpen} className={quiet}>
          Data health {healthOpen ? "▴" : "▾"}
        </button>
        {healthOpen && (
          <div className="absolute top-14 right-6 z-[15] flex w-[400px] flex-col gap-2.5 whitespace-normal rounded-md border border-line2 bg-surface px-4 py-3.5 text-sm shadow-popover">
            <div className="flex justify-between">
              <span>Entries parsed</span>
              <span className="font-mono font-semibold">{stage0.entries.toLocaleString("en-US")}</span>
            </div>
            <div className="grid grid-cols-[1fr_auto] gap-x-3 gap-y-0.5 text-ink2">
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
            <div className="grid grid-cols-[1fr_auto] gap-x-3 gap-y-0.5 text-ink2">
              {budget.metered_units != null && (
                <>
                  <span>Metered by the organisers</span>
                  <span className="font-mono">{budget.metered_units}</span>
                </>
              )}
              {budget.floor != null && (
                <>
                  <span>Fewest possible: one per accusation</span>
                  <span className="font-mono">{budget.floor}</span>
                </>
              )}
              <span>Our own ceiling</span>
              <span className="font-mono">{budget.cap}</span>
              {((budget.control_reserved ?? 0) > 0 || budget.control_spent > 0) && (
                <>
                  <span>Control requests on unflagged entries</span>
                  <span className="font-mono">
                    {budget.control_spent}
                    {budget.control_reserved != null ? ` of ${budget.control_reserved}` : ""}
                  </span>
                </>
              )}
            </div>
            {stage0.ledger_lines != null && (
              <div className="flex justify-between border-t border-line pt-2">
                <span>Ledger lines, in embedded ClickHouse (chDB)</span>
                <span className="font-mono font-semibold">{stage0.ledger_lines.toLocaleString("en-US")}</span>
              </div>
            )}
            <div className="flex justify-between border-t border-line pt-2">
              <span>Active rules</span>
              <span className="font-mono font-semibold">{stage0.active_rules.length}</span>
            </div>
            <div className="flex flex-col gap-0.5">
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
