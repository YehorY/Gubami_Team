"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Caps, StateChip } from "./ui";

// A walkthrough of the board for an auditor. Every figure in the scenes is an
// invented example; the wording follows CONTEXT.md.

const delay = (ms: number) => ({ animationDelay: `${ms}ms` });

interface Step {
  title: string;
  lead: string;
  points: string[];
  where: string;
  Scene: () => React.ReactNode;
}

const STEPS: Step[] = [
  {
    title: "From a ledger to a few hypotheses",
    lead: "The investigation reads every entry in the ledger and keeps only what looks wrong. Each thing it keeps is a hypothesis: one counterparty, one scheme, a set of entries.",
    points: [
      "An odd entry is not fraud. A hypothesis is a question to check, not an answer.",
      "The list is ranked, so the best place to look next is at the top.",
    ],
    where: "Ranked list, left side of the board",
    Scene: LedgerScene,
  },
  {
    title: "A state tells you how far each hypothesis has come",
    lead: "Every hypothesis, person and link carries one state. The colour and the glyph always say the same thing, so you never depend on colour alone.",
    points: [
      "Yellow: still being worked out. Orange: you approved it. Red: it has been sent.",
      "Cleared means cleared for this hypothesis only, not that the person is innocent of everything.",
    ],
    where: "State column in the list and the chip at the top of the panel",
    Scene: StatesScene,
  },
  {
    title: "Two separate questions: how sure, and how serious",
    lead: "Evidence points say how well a hypothesis is supported. Severity says how much is at stake. They are never blended into one score.",
    points: [
      "A large amount with weak support is a reason to look closer, not to accuse.",
      "Severity is four plain numbers: suspected exposure, verified loss, duration and flagged entries.",
    ],
    where: "Scatter tab, and the header of the hypothesis panel",
    Scene: AxesScene,
  },
  {
    title: "Evidence from the data is not the same as a document",
    lead: "Evidence comes from three sources. The registry and the ledger history can raise a hypothesis. Only a requested document can reach level 4 and carry an accusation.",
    points: [
      "Dashed cards come from the data. The solid card comes from a document.",
      "Counter evidence is shown with the same weight as supporting evidence.",
      "Every item links to its exact source: a row, a page, a field.",
    ],
    where: "Panel → In the ledger, What proves it, The innocent reading",
    Scene: EvidenceScene,
  },
  {
    title: "Who keyed the entry, and who gains from it",
    lead: "People are shown side by side with their roles. Preparing an entry is not responsibility: the clerk who keyed every payment stays grey next to the person with a hidden interest.",
    points: [
      "Roles are preparer, approver, beneficiary and interested party.",
      "A hidden link, such as a supplier paid into an employee's account, is what turns a role into responsibility.",
    ],
    where: "Panel → Who is tied to it, and the trap",
    Scene: PeopleScene,
  },
  {
    title: "Every document costs budget",
    lead: "Documents are requested for a few entries at a time, and each entry costs one unit. The organisers count them, so the investigation asks only where a document will decide something.",
    points: [
      "The floor is the fewest units possible: every accusation must cite at least one requested document.",
      "Nothing you click on the board requests a document. Looking is free.",
    ],
    where: "Run feed at the bottom, and Data health in the header",
    Scene: BudgetScene,
  },
  {
    title: "Review a finding before anything is sent",
    lead: "A finding holds one person responsible under one hypothesis. You see exactly what would be sent: the name, the entries, the documents and the reasoning. Then you approve or reject it.",
    points: [
      "You can review only a finding that passed verification.",
      "Approving moves it to the tray. Nothing is sent yet.",
      "Rejecting asks for a reason, and the reason is kept.",
    ],
    where: "Finding, bottom of the panel",
    Scene: ReviewScene,
  },
  {
    title: "Send accusations as one batch",
    lead: "Approved findings wait in the tray. You read the batch once more and send it. The organisers check the evidence, not only the name.",
    points: [
      "Practice: no code, and the answer comes back at once.",
      "Final: one one-time code per batch, the answer comes after the event, and an accusation can be withdrawn.",
    ],
    where: "Tray, under the panel",
    Scene: AccuseScene,
  },
  {
    title: "Replay how the investigation got here",
    lead: "The run feed keeps every request in order. Open a step to see what was requested and why, what came back, and how the evidence points and the ranking moved.",
    points: [
      "A document that clears a hypothesis is a result too: it saved a wrong accusation.",
      "Rejected and unreadable requests are shown, with what they cost.",
    ],
    where: "Run feed, bottom of the board → Show step card",
    Scene: ReplayScene,
  },
];

export function Guide() {
  const [index, setIndex] = useState(0);
  const step = STEPS[index];
  const last = index === STEPS.length - 1;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "ArrowRight") setIndex((i) => Math.min(STEPS.length - 1, i + 1));
      if (e.key === "ArrowLeft") setIndex((i) => Math.max(0, i - 1));
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  return (
    <div className="guide flex h-screen min-w-[1100px] flex-col bg-bg text-ink">
      <header className="flex h-16 flex-none items-center gap-4 border-b border-line bg-surface px-6">
        <div className="flex flex-col">
          <span className="text-[17px] font-semibold">How to read an investigation</span>
          <span className="text-[12.5px] text-ink3">
            A nine-step tour for the auditor. Figures in the pictures are invented examples.
          </span>
        </div>
        <span className="flex-1" />
        <Link
          href="/"
          className="rounded-[5px] border-[1.5px] border-ink bg-ink px-4 py-2 text-[13.5px] font-semibold text-surface"
        >
          Open the board →
        </Link>
      </header>

      <div className="flex min-h-0 flex-1">
        <nav aria-label="Steps" className="w-[290px] flex-none overflow-auto border-r border-line bg-surface py-4">
          <ol className="flex flex-col">
            {STEPS.map((s, i) => {
              const current = i === index;
              return (
                <li key={s.title}>
                  <button
                    type="button"
                    onClick={() => setIndex(i)}
                    aria-current={current ? "step" : undefined}
                    className={`flex w-full items-start gap-3 px-5 py-2.5 text-left transition-colors duration-200 ${
                      current ? "bg-sel shadow-[inset_3px_0_0_var(--ink)]" : "hover:bg-surface2"
                    }`}
                  >
                    <span
                      className={`mt-px flex size-[22px] flex-none items-center justify-center rounded-full border-[1.5px] font-mono text-[11.5px] font-semibold transition-colors duration-200 ${
                        current
                          ? "border-ink bg-ink text-surface"
                          : i < index
                            ? "border-ink text-ink"
                            : "border-line2 text-ink3"
                      }`}
                    >
                      {i < index ? "✓" : i + 1}
                    </span>
                    <span className={`text-[13.5px] ${current ? "font-semibold" : "text-ink2"}`}>{s.title}</span>
                  </button>
                </li>
              );
            })}
          </ol>
        </nav>

        <main className="flex min-w-0 flex-1 flex-col overflow-auto">
          <div className="mx-auto flex w-full max-w-[980px] flex-1 flex-col gap-6 px-10 py-8">
            {/* Keyed so the scene and the text replay their entrance on every step. */}
            <div
              key={`scene-${index}`}
              className="relative flex h-[340px] flex-none animate-fade-in items-center justify-center overflow-hidden rounded-md border border-line2 bg-surface"
            >
              <step.Scene />
            </div>
            <div key={`text-${index}`} className="flex flex-col gap-3">
              <Caps className="animate-rise">
                Step {index + 1} of {STEPS.length}
              </Caps>
              <h1 className="animate-rise text-[26px] leading-[1.2] font-semibold text-balance" style={delay(60)}>
                {step.title}
              </h1>
              <p className="max-w-[720px] animate-rise text-[15.5px] text-pretty text-ink2" style={delay(140)}>
                {step.lead}
              </p>
              <ul className="flex max-w-[720px] flex-col gap-1.5">
                {step.points.map((point, i) => (
                  <li
                    key={point}
                    className="flex animate-rise gap-2.5 text-[14px] text-pretty"
                    style={delay(240 + i * 90)}
                  >
                    <span className="mt-[7px] size-[5px] flex-none rounded-full bg-ink" />
                    {point}
                  </li>
                ))}
              </ul>
              <div
                className="flex animate-rise items-center gap-2 self-start rounded border border-dashed border-line2 bg-surface px-3 py-1.5 text-[13px]"
                style={delay(240 + step.points.length * 90)}
              >
                <Caps>On the board</Caps>
                <span className="font-semibold">{step.where}</span>
              </div>
            </div>
          </div>

          <footer className="flex flex-none items-center gap-4 border-t border-line bg-surface px-10 py-3">
            <button
              type="button"
              disabled={index === 0}
              onClick={() => setIndex(index - 1)}
              className="rounded-[5px] border border-line2 bg-surface px-4 py-2 text-[13.5px]"
            >
              ← Back
            </button>
            <div className="relative h-[5px] flex-1 overflow-hidden rounded-full bg-line">
              <div
                className="absolute inset-y-0 left-0 rounded-full bg-ink transition-[width] duration-500 ease-out"
                style={{ width: `${((index + 1) / STEPS.length) * 100}%` }}
              />
            </div>
            <span className="text-[12.5px] text-ink3">← → keys also work</span>
            {last ? (
              <Link
                href="/"
                className="rounded-[5px] border-[1.5px] border-ink bg-ink px-4 py-2 text-[13.5px] font-semibold text-surface"
              >
                Open the board →
              </Link>
            ) : (
              <button
                type="button"
                onClick={() => setIndex(index + 1)}
                className="rounded-[5px] border-[1.5px] border-ink bg-ink px-4 py-2 text-[13.5px] font-semibold text-surface"
              >
                Next →
              </button>
            )}
          </footer>
        </main>
      </div>
    </div>
  );
}

/* ───────────────────────── scenes ───────────────────────── */

const FLAGGED = new Set([9, 22, 23, 41, 57, 58, 59, 76, 93, 104]);

function LedgerScene() {
  return (
    <div className="flex items-center gap-9">
      <div className="flex flex-col gap-2">
        <Caps>Ledger entries</Caps>
        <div className="grid grid-cols-[repeat(16,10px)] gap-[5px]">
          {Array.from({ length: 112 }, (_, i) => {
            const flagged = FLAGGED.has(i);
            return (
              <span
                key={i}
                className={`size-[10px] rounded-[2px] ${flagged ? "animate-pop" : "animate-fade-in"}`}
                style={{
                  ...delay(flagged ? 900 + (i % 7) * 70 : (i % 16) * 25 + Math.floor(i / 16) * 40),
                  background: flagged ? "var(--amber-fill)" : "var(--line2)",
                }}
              />
            );
          })}
        </div>
        <span className="animate-fade-in font-mono text-[12.5px] text-ink3" style={delay(700)}>
          45,165 entries read
        </span>
      </div>
      <svg width="70" height="24" viewBox="0 0 70 24" className="flex-none" aria-hidden>
        <path
          d="M2 12 H62 M52 4 L64 12 L52 20"
          pathLength={1}
          className="animate-draw"
          style={{ ...delay(1500), strokeDasharray: 1 }}
          fill="none"
          stroke="var(--ink)"
          strokeWidth="2"
        />
      </svg>
      <div className="flex w-[330px] flex-col gap-2">
        <Caps>Hypotheses</Caps>
        {[
          ["1", "Mockvale Supply Co", "phantom supplier", "READY_FOR_REVIEW"],
          ["2", "Brightwell Staffing LLC", "duplicate payments", "EVIDENCE_REQUESTED"],
          ["3", "Employee p-99917", "ghost payroll", "SUSPICION"],
        ].map(([rank, subject, scheme, state], i) => (
          <div
            key={rank}
            className="flex animate-rise items-center gap-3 rounded border border-line bg-surface px-3 py-2"
            style={delay(1900 + i * 180)}
          >
            <span className="font-mono text-sm font-semibold">{rank}</span>
            <div className="flex min-w-0 flex-1 flex-col">
              <span className="truncate text-[13.5px] font-semibold">{subject}</span>
              <span className="text-xs text-ink3">{scheme}</span>
            </div>
            <StateChip state={state} />
          </div>
        ))}
      </div>
    </div>
  );
}

function Arrow({ at }: { at: number }) {
  return (
    <span className="animate-fade-in text-ink3" style={delay(at)}>
      →
    </span>
  );
}

function StatesScene() {
  const path = ["SUSPICION", "EVIDENCE_REQUESTED", "READY_FOR_REVIEW", "APPROVED_FOR_SUBMISSION", "ACCUSED"];
  const who = ["the data", "a request", "verification", "you", "sent"];
  return (
    <div className="flex flex-col items-center gap-7">
      <div className="flex items-start gap-3">
        {path.map((state, i) => (
          <div key={state} className="flex items-start gap-3">
            <div className="flex animate-pop flex-col items-center gap-1.5" style={delay(200 + i * 420)}>
              <StateChip state={state} large />
              <span className="text-[11.5px] text-ink3">{who[i]}</span>
            </div>
            {i < path.length - 1 && <Arrow at={420 + i * 420} />}
          </div>
        ))}
      </div>
      <div className="flex items-center gap-10 border-t border-dashed border-line2 pt-5">
        {[
          ["CLEARED_FOR_HYPOTHESIS", "a document explained it"],
          ["WITHDRAWN", "an accusation you recalled"],
          ["UNFLAGGED", "nothing points here"],
        ].map(([state, note], i) => (
          <div key={state} className="flex animate-rise items-center gap-2.5" style={delay(2500 + i * 200)}>
            <StateChip state={state} />
            <span className="text-[12.5px] text-ink3">{note}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

function AxesScene() {
  const dots: [string, number, number, string, string][] = [
    ["H-008", 30, 84, "SUSPICION", "much at stake, weakly supported"],
    ["H-021", 76, 58, "READY_FOR_REVIEW", "well supported"],
    ["H-017", 48, 46, "EVIDENCE_REQUESTED", ""],
    ["H-019", 10, 34, "CLEARED_FOR_HYPOTHESIS", ""],
    ["H-026", 14, 12, "SUSPICION", ""],
  ];
  return (
    <div className="relative h-[250px] w-[640px]">
      <div className="absolute inset-y-0 left-0 w-px origin-bottom bg-line2" />
      <div className="absolute inset-x-0 bottom-0 h-px origin-left animate-grow bg-line2" />
      <span className="absolute -bottom-7 left-1/2 -translate-x-1/2 animate-fade-in text-[12.5px] text-ink2" style={delay(500)}>
        Evidence points → how sure
      </span>
      <span
        className="absolute top-1/2 -left-9 -translate-y-1/2 rotate-180 animate-fade-in text-[12.5px] text-ink2 [writing-mode:vertical-rl]"
        style={delay(500)}
      >
        Exposure → how serious
      </span>
      {dots.map(([id, x, y, state, note], i) => (
        <div
          key={id}
          className="absolute flex -translate-x-1/2 translate-y-1/2 animate-pop items-center gap-2 whitespace-nowrap"
          style={{ left: `${x}%`, bottom: `${y}%`, ...delay(700 + i * 220) }}
        >
          <StateChip state={state} />
          <span className="font-mono text-xs font-semibold">{id}</span>
          {note && <span className="text-xs text-ink3">{note}</span>}
        </div>
      ))}
    </div>
  );
}

function Pips({ level, at, color = "var(--ink)" }: { level: number; at: number; color?: string }) {
  return (
    <span className="flex gap-0.5">
      {[1, 2, 3, 4].map((i) => (
        <span key={i} className="size-[9px]" style={{ border: `1px solid ${color}` }}>
          {i <= level && (
            <span className="block size-full animate-pop" style={{ background: color, ...delay(at + i * 130) }} />
          )}
        </span>
      ))}
    </span>
  );
}

function EvidenceScene() {
  const cards: [string, string, number, string, boolean][] = [
    ["Registry", "from the data", 3, "Supplier paid 11 times but absent from the supplier list", false],
    ["History", "from the data", 2, "Paid 3 days after invoice against 30-day terms", false],
    ["Document", "requested · can carry an accusation", 4, "Supplier bank account equals an employee's payroll account", true],
  ];
  return (
    <div className="flex w-[560px] flex-col gap-2.5">
      {cards.map(([source, note, level, summary, solid], i) => (
        <div key={source} className="animate-rise" style={delay(300 + i * 450)}>
        <div
          className={`rounded bg-surface ${solid ? "animate-ring" : ""}`}
          style={{
            border: solid ? "1.5px solid var(--ink)" : "1px dashed var(--line2)",
            ...(solid ? delay(1900) : {}),
          }}
        >
          <div
            className="flex items-center gap-2 px-3 py-1 text-[11.5px] font-semibold uppercase tracking-wider"
            style={
              solid
                ? { background: "var(--ink)", color: "var(--surface)" }
                : { background: "var(--surface2)", color: "var(--ink2)" }
            }
          >
            {source}
            <span className="font-normal tracking-normal normal-case">{note}</span>
          </div>
          <div className="flex items-center gap-3 px-3 py-2.5">
            <div className="flex w-[58px] flex-none flex-col gap-1">
              <Pips level={level} at={500 + i * 450} />
              <span className="text-[11.5px] text-ink2">Level {level}</span>
            </div>
            <span className="text-[13.5px]">{summary}</span>
          </div>
        </div>
        </div>
      ))}
    </div>
  );
}

function PeopleScene() {
  return (
    <div className="flex w-[660px] flex-col items-center">
      <div className="relative grid w-full grid-cols-2 gap-10">
        <div className="flex animate-rise flex-col gap-1.5 rounded border-2 border-[var(--amber-fill)] bg-surface px-3.5 py-3" style={delay(200)}>
          <span className="text-[14.5px] font-semibold">Dana Q. Mockford</span>
          <span className="text-xs text-ink3">Purchasing manager</span>
          <span className="self-start">
            <StateChip state="READY_FOR_REVIEW" />
          </span>
          <span className="text-[13px]">approver of 11 entries · interested party</span>
        </div>
        <div className="flex animate-rise flex-col gap-1.5 rounded border border-line bg-surface2 px-3.5 py-3 text-ink3" style={delay(450)}>
          <span className="text-[14.5px] font-semibold">Robin X. Sampleton</span>
          <span className="text-xs">Accounts payable specialist</span>
          <span className="self-start">
            <StateChip state="UNFLAGGED" />
          </span>
          <span className="text-[13px]">preparer of 11 entries · preparer only</span>
        </div>
        <svg width="660" height="60" viewBox="0 0 660 60" className="absolute top-full left-0" aria-hidden>
        <path
          d="M150 0 L290 60"
          pathLength={1}
          className="animate-draw"
          style={{ ...delay(1000), strokeDasharray: 1 }}
          fill="none"
          stroke="var(--amber-fill)"
          strokeWidth="4"
        />
        <path
          d="M510 0 L370 60"
          pathLength={1}
          className="animate-draw"
          style={{ ...delay(1000), strokeDasharray: 1 }}
          fill="none"
          stroke="var(--line2)"
          strokeWidth="1.5"
        />
        </svg>
      </div>
      <div className="mt-[60px] flex animate-pop flex-col items-center gap-1 rounded-[3px] border-[1.5px] border-[var(--amber-fill)] bg-[var(--amber-fill)] px-4 py-2 text-[var(--on-amber)]" style={delay(1700)}>
        <span className="text-[13.5px] font-semibold">Mockvale Supply Co</span>
        <span className="text-[11.5px]">⚑ hidden link: supplier bank account matches employee</span>
      </div>
    </div>
  );
}

function BudgetScene() {
  const ticks = ["+3", "+3", "control", "+3", "✕ rejected", "+1", "+2"];
  return (
    <div className="flex flex-col items-center gap-7">
      <div className="flex animate-rise items-center gap-4 rounded-md border-[1.5px] border-ink px-5 py-3" style={delay(150)}>
        <span className="font-mono text-6xl leading-none font-semibold tracking-[-.02em]">12</span>
        <div className="flex flex-col gap-1.5">
          <span className="text-xl font-medium">spent · floor 6 · cap 300</span>
          <div className="relative h-2 w-[300px] bg-line">
            <div className="absolute inset-y-0 left-0 w-[4%] origin-left animate-grow bg-ink" style={delay(700)} />
            <div className="absolute -inset-y-1 left-[2%] w-0.5 animate-fade-in bg-ink2" style={delay(1300)} />
          </div>
          <span className="text-[12.5px] text-ink2">budget in entries · control requests 1 of 30</span>
        </div>
      </div>
      <div className="flex items-center gap-1.5">
        {ticks.map((label, i) => (
          <span
            key={i}
            className={`flex animate-pop items-center gap-1.5 rounded border-[1.5px] border-line2 px-2.5 py-1 ${
              label.startsWith("+") ? "" : "text-ink3"
            }`}
            style={delay(1500 + i * 160)}
          >
            <span className="font-mono text-[12.5px] font-semibold">{i + 1}</span>
            <span className="text-[11.5px]">{label}</span>
          </span>
        ))}
      </div>
      <span className="animate-fade-in text-[13px] text-ink3" style={delay(2800)}>
        Seven requests. A rejected request and a control request cost nothing here.
      </span>
    </div>
  );
}

function ReviewScene() {
  return (
    <div className="flex w-[560px] flex-col rounded border-[1.5px] border-ink bg-surface">
      <div className="flex animate-fade-in items-center justify-between border-b border-line px-3 py-2">
        <span className="text-sm font-semibold">
          <span className="font-mono">F-004</span> · against Dana Q. Mockford
        </span>
        <span className="rounded-[3px] border border-green px-2 py-px text-xs font-semibold text-green">
          Verification: passed
        </span>
      </div>
      <div className="flex flex-col gap-2.5 px-3 py-2.5">
        <div className="animate-rise border border-ink bg-surface2" style={delay(350)}>
          <div className="bg-ink px-2.5 py-1 text-[11px] font-semibold uppercase tracking-[.07em] text-surface">
            Exactly what will be sent
          </div>
          <dl className="grid grid-cols-[96px_1fr] gap-x-2.5 gap-y-1 px-2.5 py-2 text-[12.5px]">
            {[
              ["Name", "Dana Q. Mockford"],
              ["Entry IDs", "GJ-2025-0021840, GJ-2025-0021877, GJ-2025-0021902"],
              ["Document IDs", "DOC-88213"],
              ["Reasoning", "Approved 3 payments to a supplier absent from the supplier list…"],
            ].map(([k, v], i) => (
              <div key={k} className="contents">
                <dt className="animate-fade-in text-ink3" style={delay(600 + i * 160)}>
                  {k}
                </dt>
                <dd className="animate-fade-in" style={delay(600 + i * 160)}>
                  {v}
                </dd>
              </div>
            ))}
          </dl>
        </div>
        <div className="relative h-[42px]">
          <div className="absolute inset-0 flex animate-fade-out items-center gap-2.5" style={delay(2700)}>
            <span
              className="animate-ring rounded-[5px] border-[1.5px] border-ink bg-ink px-4 py-2 text-sm font-semibold text-surface"
              style={delay(1500)}
            >
              Approve…
            </span>
            <span className="rounded-[5px] border-[1.5px] border-ink px-4 py-2 text-sm font-semibold">Reject…</span>
          </div>
          <div
            className="absolute inset-0 flex animate-rise items-center rounded border-[1.5px] border-orange bg-orange-bg px-3 text-[13.5px] font-semibold text-orange"
            style={delay(3000)}
          >
            ▲ Approved for submission · in the tray, not sent
          </div>
        </div>
      </div>
    </div>
  );
}

function AccuseScene() {
  const stages: [string, string, string, string][] = [
    ["Tray", "1 finding approved", "Read the batch once more", "var(--orange)"],
    ["Code", "······", "Final only: one code per batch", "var(--ink)"],
    ["Result", "✓ Correct", "Practice: at once. Final: after the event", "var(--green)"],
  ];
  return (
    <div className="flex items-stretch gap-3">
      {stages.map(([name, body, note, color], i) => (
        <div key={name} className="flex items-center gap-3">
          <div
            className="flex h-[150px] w-[200px] animate-rise flex-col gap-2 rounded border-[1.5px] bg-surface px-3.5 py-3"
            style={{ borderColor: color, ...delay(250 + i * 650) }}
          >
            <Caps>{name}</Caps>
            <span className="font-mono text-lg font-semibold" style={{ color }}>
              {body}
            </span>
            <span className="mt-auto text-[12.5px] text-pretty text-ink2">{note}</span>
          </div>
          {i < stages.length - 1 && <Arrow at={650 + i * 650} />}
        </div>
      ))}
    </div>
  );
}

function ReplayScene() {
  const ticks = ["+3", "+3", "control", "+3", "✕", "+1", "+2"];
  return (
    <div className="flex w-[640px] flex-col gap-5">
      <div className="flex items-center gap-1.5">
        <span className="mr-2 text-[13.5px] font-semibold">Run feed</span>
        {ticks.map((label, i) => {
          const current = i === ticks.length - 1;
          return (
            <span
              key={i}
              className={`flex animate-pop items-center gap-1.5 rounded border-[1.5px] px-2.5 py-1 ${
                current ? "border-ink bg-ink text-surface" : "border-line2"
              }`}
              style={delay(200 + i * 200)}
            >
              <span className="font-mono text-[12.5px] font-semibold">{i + 1}</span>
              <span className="text-[11.5px]">{label}</span>
            </span>
          );
        })}
      </div>
      <div className="grid animate-rise grid-cols-[1.5fr_1fr_1fr] rounded border border-line2" style={delay(1800)}>
        <div className="flex flex-col gap-1 px-3.5 py-3">
          <Caps>Step 7 · request · H-021</Caps>
          <span className="font-mono text-[12.5px] font-semibold">GJ-2025-0021877 · GJ-2025-0021902</span>
          <span className="text-[13px] text-ink2">Top hypothesis; the entry serves 2 open hypotheses</span>
          <span className="text-[13px] font-semibold">2 units charged</span>
        </div>
        <div className="flex flex-col gap-1 border-l border-line px-3.5 py-3">
          <Caps>Field comparison</Caps>
          <span className="text-[13px] font-semibold">supplier bank account</span>
          <span className="animate-fade-in self-start bg-red-bg px-1 font-mono text-[12.5px] font-semibold text-red" style={delay(2500)}>
            •••• 4471 = •••• 4471
          </span>
        </div>
        <div className="flex flex-col gap-1 border-l border-line px-3.5 py-3">
          <Caps>Evidence points</Caps>
          <span className="font-mono text-2xl leading-[1.1] font-semibold">
            <span className="text-[15px] font-normal text-ink3">12 → </span>
            <span className="inline-block animate-pop" style={delay(3000)}>
              39
            </span>
          </span>
          <span className="animate-fade-in self-start" style={delay(3300)}>
            <StateChip state="READY_FOR_REVIEW" />
          </span>
        </div>
      </div>
    </div>
  );
}
