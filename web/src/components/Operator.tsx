"use client";

/**
 * Task 64: the board while an AI agent operates the tool. The strip says what the agent's loop is doing
 * (red when its heartbeat is stale); "Needs you now" lists every alert for a human with one click to the
 * case; the "Agent" drawer shows the agent's notes (its speech, never an approval), its last actions, the
 * next planned batch, the efficiency per tier and the opening verdict. Nothing here approves or promotes.
 */
import { useEffect, useState } from "react";
import type { Snapshot } from "@/domain/contract";
import {
  agentFeed,
  countdown,
  efficiencyRows,
  hhmmss,
  needsYou,
  nextBatch,
  operatorStrip,
  toFind,
  type OperatorStatus,
} from "@/domain/operator";

const LEVEL_STYLE: Record<string, string> = {
  urgent: "bg-red text-on-red",
  action: "bg-amber-fill text-on-amber",
  info: "bg-surface2 text-ink2",
};

function useNow(ms = 1000): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const t = window.setInterval(() => setNow(new Date()), ms);
    return () => window.clearInterval(t);
  }, [ms]);
  return now;
}

export function OperatorBar({
  snapshot,
  status,
  onSelect,
}: {
  snapshot: Snapshot;
  status: OperatorStatus | null;
  onSelect: (hypothesisId: string) => void;
}) {
  const now = useNow();
  const [open, setOpen] = useState(false);
  const strip = operatorStrip(status);
  const counts = toFind(snapshot, status);
  const rows = needsYou(snapshot, status);
  const units = status?.units;
  const cap = units?.cap ?? snapshot.budget.cap;
  const spent = units?.local ?? snapshot.budget.spent;
  const pct = cap ? Math.min(100, Math.round((100 * spent) / cap)) : 0;
  const next = countdown(now);
  return (
    <section data-testid="operator-bar" className="flex-none border-b border-line bg-surface text-sm">
      <div
        data-testid="operator-strip"
        data-stale={strip.stale ? "true" : "false"}
        className={`flex items-center gap-3 px-4 py-1 font-semibold ${strip.stale ? "bg-red text-on-red" : "bg-surface2 text-ink"}`}
      >
        <span aria-hidden>🤖</span>
        <span className="truncate">{strip.text}</span>
        <span className="ml-auto font-normal">
          The agent runs the tool; only you approve, authorise and promote.
        </span>
        <button
          type="button"
          data-testid="agent-drawer-toggle"
          className="rounded border border-line bg-paper px-2 py-0.5 text-ink"
          onClick={() => setOpen((v) => !v)}
        >
          {open ? "Hide agent" : "What the agent is doing"}
        </button>
      </div>
      <div data-testid="run-bar" className="flex flex-wrap items-center gap-x-5 gap-y-1 px-4 py-1.5">
        <span className="font-mono">{now.toTimeString().slice(0, 8)}</span>
        <span className="text-ink2">
          {next.length
            ? next.map((p) => `${p.label} ${p.at} in ${Math.floor(p.minutes / 60)}:${String(p.minutes % 60).padStart(2, "0")}`).join(" · ")
            : "after 14:00: accusations are frozen"}
        </span>
        <span className="flex items-center gap-2">
          units {spent} of {cap}
          <span className="inline-block h-2 w-28 overflow-hidden rounded bg-line">
            <span className="block h-2 bg-accent" style={{ width: `${pct}%` }} />
          </span>
          {units && (
            <span className="text-ink2">
              {Object.entries(units.per_tier)
                .map(([t, n]) => `${t} ${n}`)
                .join(" · ")}
            </span>
          )}
          {units?.server && !units.server.matches && (
            <span className="rounded bg-red px-1 text-on-red">server counts {units.server.transaction_units}</span>
          )}
        </span>
        <span data-testid="to-find">
          {counts.toFind ?? "?"} to find: {counts.sent} sent · {counts.authorisedWaiting} authorised waiting ·{" "}
          <b>{counts.readyForYou} ready for you</b> · <b>{counts.candidatesForYou} candidates for you</b> · {counts.held} held
        </span>
      </div>
      <div data-testid="needs-you" className="max-h-36 overflow-y-auto border-t border-line px-4 py-1">
        <div className="font-semibold">Needs you now ({rows.length})</div>
        {rows.length === 0 && <div className="text-ink2">Nothing waits for a human.</div>}
        {rows.map((r) => (
          <button
            key={r.id}
            type="button"
            data-testid="need-row"
            disabled={!r.hypothesisId}
            onClick={() => r.hypothesisId && onSelect(r.hypothesisId)}
            className="flex w-full items-baseline gap-3 py-0.5 text-left hover:bg-sel disabled:cursor-default"
          >
            <span className={`w-16 flex-none rounded px-1 text-center text-[13px] font-semibold uppercase ${LEVEL_STYLE[r.level]}`}>
              {r.level}
            </span>
            <span className="w-48 flex-none truncate font-semibold">{r.person}</span>
            <span className="w-48 flex-none">{r.ask}</span>
            <span className="min-w-0 flex-1 truncate text-ink2" title={r.message}>
              {r.scale || r.message}
            </span>
            {r.hypothesisId && <span className="flex-none underline">open case</span>}
          </button>
        ))}
      </div>
      {open && <AgentDrawer snapshot={snapshot} status={status} />}
    </section>
  );
}

function AgentDrawer({ snapshot, status }: { snapshot: Snapshot; status: OperatorStatus | null }) {
  const feed = agentFeed(snapshot, status);
  const plan = nextBatch(snapshot, status);
  const eff = efficiencyRows(status);
  const opening = snapshot.opening;
  return (
    <div data-testid="agent-drawer" className="grid max-h-[50vh] grid-cols-3 gap-4 overflow-y-auto border-t border-line bg-paper px-4 py-2 text-sm">
      <div data-testid="agent-feed">
        <h3 className="font-semibold">What the agent is doing</h3>
        {feed.map((l, i) => (
          <div
            key={i}
            data-kind={l.kind}
            className={
              l.speech
                ? "my-1 rounded-lg border border-line bg-surface px-2 py-1"
                : l.kind === "tool"
                  ? "truncate py-0.5 text-[13px] text-ink2 opacity-70"
                  : "py-0.5 text-ink2"
            }
            title={l.kind === "tool" ? l.text : undefined}
          >
            <span className="font-mono text-[13px]">{hhmmss(l.at)}</span>{" "}
            {l.speech ? <span>🤖 “{l.text}”</span> : <span>{l.tier ? `${l.tier} ` : ""}{l.text}</span>}
          </div>
        ))}
        <h3 className="mt-2 font-semibold">Next batch (before it is bought)</h3>
        {plan.length === 0 && <div className="text-ink2">no entry planned</div>}
        {plan.map((p) => (
          <div key={p.entry_id} className="py-0.5">
            <span className="font-mono">{p.tier} {p.entry_id}</span> — {p.why}
          </div>
        ))}
      </div>
      <div data-testid="efficiency">
        <h3 className="font-semibold">What each unit bought</h3>
        <table className="w-full text-left">
          <thead>
            <tr className="text-ink2">
              <th>tier</th><th>units</th><th>useful</th><th>dry</th><th>ready</th><th>strong</th><th>cleared</th><th>contra.</th>
            </tr>
          </thead>
          <tbody>
            {eff.map((r) => (
              <tr key={r.tier}>
                <td className="font-mono">{r.tier}</td><td>{r.units}</td><td>{r.productive}</td><td>{r.dry}</td>
                <td>{r.ready}</td><td>{r.strong}</td><td>{r.cleared}</td><td>{r.contradictions}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {status?.efficiency && (
          <p className="mt-1">
            {status.efficiency.units} units · {status.efficiency.ready} ready ·{" "}
            {status.efficiency.units_per_ready ?? "–"} units per ready case · {status.efficiency.seconds_per_batch ?? "–"} s per
            batch (last {status.efficiency.last_batch_seconds ?? "–"} s)
          </p>
        )}
        {status?.reader && (
          <p>
            documents read {status.reader.read} · pending {status.reader.pending} · unreadable {status.reader.unreadable.length} ·
            Gemini calls {status.reader.llm_calls}, failures {status.reader.llm_failures}
          </p>
        )}
      </div>
      <div data-testid="opening">
        <h3 className="font-semibold">Opening verdict</h3>
        {!opening && <div className="text-ink2">no opening report exported yet</div>}
        {opening && (
          <>
            <p>{opening.interpretation}</p>
            {opening.worlds.map((w) => (
              <div key={w.world} className="mt-1">
                <b>{w.name}</b>: {w.fired} of {w.available} available signals fired ({w.of - w.available} not available)
                <ul className="ml-4 list-disc">
                  {w.signals.map((s) => (
                    <li key={s.signal_id} className={s.fired ? "font-semibold" : "text-ink2"}>
                      {s.fired ? "FIRED" : s.fired === null ? "n/a" : "no"}: {s.text}
                      {s.why ? ` (${s.why})` : ""}
                    </li>
                  ))}
                </ul>
              </div>
            ))}
            <p className="mt-1">
              recommended split: {Object.entries(opening.split).map(([t, n]) => `${t} ${n}`).join(" · ")}
            </p>
          </>
        )}
      </div>
    </div>
  );
}
