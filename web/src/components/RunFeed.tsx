"use client";

import { useState } from "react";
import { humanize, type StepCard } from "@/domain/view";
import { Caps, docStatus, smallButton, StateChip } from "./ui";

const KIND_LABEL: Record<StepCard["kind"], string> = {
  request: "request",
  control: "control request",
  rejected: "request rejected",
  limited: "request, rate limited",
  queued: "request queued",
};

const plural = (n: number) => `${n} unit${n === 1 ? "" : "s"}`;

function unitsLine(step: StepCard): string {
  if (step.kind === "control") return `Control request · ${plural(step.units)} of budget`;
  if (step.kind === "rejected" || step.kind === "queued") return "0 units charged";
  if (step.cacheHit) return "Cache hit · 0 units charged";
  return `${plural(step.units)} charged`;
}

function tickLabel(step: StepCard): string {
  if (step.kind === "control") return "control";
  if (step.kind === "rejected") return "✕ rejected";
  if (step.kind === "queued") return "⏸ queued";
  if (step.cacheHit) return "cache";
  return `${step.kind === "limited" ? "↻ " : ""}+${step.units}`;
}

interface Props {
  steps: StepCard[];
  live: boolean;
  /** Why the run ended, from `run_end`; null while it runs or if it never said. */
  stopReason: string | null;
  /** Units requested so far, as the backend counts them. */
  spent: number;
  current: number;
  onStep: (index: number) => void;
}

export function RunFeed({ steps, live, stopReason, spent, current, onStep }: Props) {
  // Collapsed, the feed is one line of summary. The stepper and the step card open on demand.
  const [open, setOpen] = useState(false);
  const step = steps[current];

  return (
    <footer
      className="flex flex-none flex-col border-t border-line2 bg-surface"
      style={{ height: open && steps.length ? 220 : 45 }}
    >
      <div className="flex h-11 flex-none items-center gap-3.5 whitespace-nowrap border-b border-line px-6">
        <span className="text-base font-semibold">Run feed</span>
        <span className="text-sm text-ink3">
          {steps.length === 0
            ? "no steps"
            : live
              ? "● live · new steps arrive here"
              : `${stopReason ? `stopped: ${humanize(stopReason)}` : "finished"} · ${steps.length} steps · ${spent} ${spent === 1 ? "unit" : "units"} requested`}
        </span>
        {open && step ? (
          <>
            <button type="button" className={smallButton} disabled={current <= 0} onClick={() => onStep(current - 1)}>
              ← Back
            </button>
            <div className="flex min-w-0 gap-1 overflow-x-auto">
              {steps.map((s, i) => (
                <button
                  key={s.n}
                  type="button"
                  onClick={() => onStep(i)}
                  aria-pressed={i === current}
                  className={`flex flex-none items-center gap-1.5 rounded border-[1.5px] px-2 py-0.5 ${
                    i === current
                      ? "border-accent bg-accent text-on-accent"
                      : `border-line2 bg-surface ${s.kind === "control" ? "text-ink3" : "text-ink"}`
                  }`}
                >
                  <span className="font-mono text-sm font-semibold">{s.n}</span>
                  <span className="text-xs">{tickLabel(s)}</span>
                </button>
              ))}
            </div>
            <button
              type="button"
              className={smallButton}
              disabled={current >= steps.length - 1}
              onClick={() => onStep(current + 1)}
            >
              Next →
            </button>
            <span className="flex-1" />
            <span className="truncate text-sm text-ink2">Replay only. Nothing here requests documents.</span>
          </>
        ) : (
          <>
            <span className="flex-1" />
            <span className="truncate text-sm text-ink2">
              {!step
                ? "The run made no request."
                : [
                    `Last step ${step.n} of ${steps.length}`,
                    step.hypothesisIds.join(", ") || "no hypothesis",
                    unitsLine(step),
                    step.points && `${step.points.before} → ${step.points.after} evidence points`,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
            </span>
          </>
        )}
        {step && (
          <button type="button" className={smallButton} aria-expanded={open} onClick={() => setOpen(!open)}>
            {open ? "Hide replay ▾" : "Replay steps ▴"}
          </button>
        )}
      </div>
      {open && step && <Card step={step} />}
    </footer>
  );
}

function Card({ step }: { step: StepCard }) {
  const cmp = step.comparison;
  const tone = cmp?.tone === "bad" ? "var(--red)" : cmp?.tone === "good" ? "var(--green)" : "var(--ink)";
  const column = "flex min-w-0 flex-col gap-1 border-l border-line px-3.5";

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {step.banner && (
        <div className="flex-none bg-ink px-6 py-1 text-sm font-semibold text-surface">{step.banner}</div>
      )}
      <div className="grid min-h-0 flex-1 grid-cols-[150px_minmax(220px,1.4fr)_232px_minmax(200px,1.1fr)_170px_150px] overflow-hidden px-6 py-2.5">
        <div className="flex flex-col gap-1 pr-3.5">
          <Caps>Ranking before</Caps>
          {step.before.slice(0, 5).map((r) => (
            <span key={r.id} className={`truncate text-sm ${r.active ? "font-semibold" : ""}`}>
              <span className="font-mono text-ink3">{r.n}</span> <span className="font-mono">{r.id}</span>{" "}
              {r.name}
            </span>
          ))}
        </div>
        <div className={column}>
          <Caps>
            Step {step.n} · {KIND_LABEL[step.kind]} · {step.hypothesisIds.join(", ") || "no hypothesis"}
          </Caps>
          <span className="font-mono text-sm font-semibold">{step.entryIds.join(" · ")}</span>
          <span className="text-sm text-pretty text-ink2">{step.reason}</span>
          <span className={`text-sm font-semibold ${step.units ? "" : "text-ink3"}`}>{unitsLine(step)}</span>
        </div>
        <div className={column}>
          <Caps>Documents</Caps>
          {step.docs.map((d, i) => {
            const status = docStatus(d.status);
            return (
              <span key={`${i}-${d.id}`} className="text-sm whitespace-nowrap">
                <span className="font-mono">{d.id}</span>{" "}
                <span className="font-semibold" style={{ color: status.color }}>
                  {status.mark} {status.label}
                </span>
              </span>
            );
          })}
          {step.docs.length === 0 && (
            <span className="text-sm text-ink3">
              {step.kind === "queued" ? "No documents yet. The request has not been sent." : "No documents. The request was not accepted."}
            </span>
          )}
        </div>
        {/* The adapter writes no comparison events today: an empty block is left out, not labelled. */}
        <div className={cmp ? column : "px-3.5"}>
          {cmp && (
            <>
              <Caps>Field comparison</Caps>
              <span className="text-sm font-semibold">{cmp.field}</span>
              <div className="grid grid-cols-[62px_1fr] gap-x-2 gap-y-0.5 text-sm">
                <span className="text-ink3">ledger</span>
                <span className="font-mono">{cmp.ledger}</span>
                <span className="text-ink3">document</span>
                <span
                  className="font-mono font-semibold"
                  style={{ color: tone, background: cmp.tone === "bad" ? "var(--red-bg)" : "transparent" }}
                >
                  {cmp.document}
                </span>
              </div>
              <span className="text-sm font-semibold" style={{ color: tone }}>
                {cmp.verdict}
              </span>
            </>
          )}
        </div>
        <div className={column}>
          <Caps>Evidence points</Caps>
          <span
            className="font-mono text-2xl leading-tight font-semibold whitespace-nowrap"
            style={{ color: step.points && step.points.after < step.points.before ? "var(--green)" : "var(--ink)" }}
          >
            {step.points ? (
              <>
                <span className="text-md font-normal text-ink3">{step.points.before} → </span>
                {step.points.after}
              </>
            ) : (
              "n/a"
            )}
          </span>
          <Caps className="mt-0.5">State</Caps>
          {step.state ? (
            <>
              <span className="text-sm whitespace-nowrap text-ink3">
                {step.state.from === step.state.to ? "unchanged" : "changed to"}
              </span>
              <span className="self-start">
                <StateChip state={step.state.to} />
              </span>
            </>
          ) : (
            <span className="text-sm text-ink3">no hypothesis</span>
          )}
        </div>
        <div className="flex flex-col gap-1 border-l border-line pl-3.5">
          <Caps>Ranking after</Caps>
          {step.after.slice(0, 5).map((r) => (
            <span key={r.id} className={`truncate text-sm ${r.active ? "font-semibold" : ""}`}>
              <span className="font-mono text-ink3">{r.n}</span> <span className="font-mono">{r.id}</span>{" "}
              <span className="font-mono text-2xs">{r.move}</span>
            </span>
          ))}
          {step.after.length === 0 && <span className="text-sm text-ink3">not recorded yet</span>}
        </div>
      </div>
    </div>
  );
}
